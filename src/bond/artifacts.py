"""An optional host over immutable native artifacts and a journal of Bond records.

The application selects sources, reads/stores native artifacts and publishes records. This host implements
Resolver, reconstructs document history and keeps a call's write overlay. With no publisher, writes are staged:
their bytes are stored, their records are in changes, and results explicitly say pending=True. A publisher must
atomically accept a record against its base (or raise WriteError), and make it durable before returning.
"""

from __future__ import annotations

import threading
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from .api import Bond, Links
from .host import Document, KeepResult, filing_problem
from .ids import dumps, hash_bytes
from .manifest import from_manifest
from .models import BondError, Content, Format, Issue, IssueCode, VersionId, Workspace, WriteError
from .parsers import Malformed, load_json
from .plans import WritePlan


class Artifacts(Protocol):
    """Native references identify immutable bytes, including a revision where necessary.

    read must enforce the caller's access, omit unavailable references, and propagate service failures.
    put is idempotent for the same bytes and format. Neither operation publishes a document head.
    """

    async def read(self, refs: Sequence[str]) -> Mapping[str, bytes]: ...

    async def put(self, data: bytes, format: Format) -> str: ...


class ArtifactIdentities:
    """Optional bounded hash memo shared across sessions of one native store namespace.

    References in that namespace must identify immutable bytes. This retains no bytes and grants no access:
    ArtifactHost consults it only for sources explicitly admitted to the current session.
    """

    def __init__(self, max_entries: int = 200_000):
        if max_entries < 0:
            raise ValueError("max_entries must be nonnegative")
        self.max_entries = max_entries
        self._hashes: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, ref: str) -> str | None:
        with self._lock:
            if (sha := self._hashes.get(ref)) is not None:
                self._hashes.move_to_end(ref)
            return sha

    def remember(self, ref: str, sha256: str) -> None:
        with self._lock:
            if ref in self._hashes and self._hashes[ref] != sha256:
                raise BondError(f"immutable artifact {ref!r} was assigned different hashes")
            self._hashes[ref] = sha256
            self._hashes.move_to_end(ref)
            while len(self._hashes) > self.max_entries:
                self._hashes.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._hashes.clear()


@dataclass(frozen=True)
class Source:
    """One explicitly admitted source. Its optional hash avoids a read just to discover its identity."""

    name: str
    ref: str
    format: Format
    sha256: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class ArtifactRecord:
    """A durable filing record, separate from a process-local checked WritePlan.

    content_ref is native; content and manifest use Bond's identities. source_hashes bind visible native source
    refs to their hashes, never granting access to a source the caller didn't admit. The envelope may contain
    sensitive names/references; the manifest itself still contains no document text.
    """

    document: str
    content_ref: str
    content: Content
    manifest: bytes | None
    base: VersionId | None = None
    title: str | None = None
    source_hashes: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.manifest is None:
            if self.content.version is not None:
                raise BondError("a written version needs its manifest")
        else:
            record = from_manifest(self.manifest, self.content.id)
            if (record.stored_id != self.content.id or record.version.content_hash != self.content.sha256
                    or record.version.format != self.content.format):
                raise BondError("the artifact record and its manifest name different content")

    @property
    def version(self) -> VersionId:
        return self.content.id

    @classmethod
    def from_manifest(
        cls, document: str, content_ref: str, manifest: bytes, *, base: VersionId | None = None,
        title: str | None = None, source_hashes: Mapping[str, str] | None = None,
    ) -> ArtifactRecord:
        """Wrap an existing manifest without asking the application to interpret it."""
        version = from_manifest(manifest).version
        return cls(document, content_ref, Content(version.content_hash, version.format, version.id), manifest,
                   base, title, dict(source_hashes or {}))

    def encode(self) -> bytes:
        """A versioned storage envelope; applications may instead wrap its public fields in native records."""
        return dumps({"bond_artifact_record": 1, "document": self.document, "content_ref": self.content_ref,
                      "sha256": self.content.sha256, "format": self.content.format.value,
                      "version": self.content.version, "manifest": None if self.manifest is None else self.manifest.decode(),
                      "base": self.base, "title": self.title, "source_hashes": dict(self.source_hashes)}).encode()

    @classmethod
    def decode(cls, data: bytes) -> ArtifactRecord:
        value = load_json(data.decode("utf-8"))
        if isinstance(value, Malformed) or not isinstance(value, dict) or value.get("bond_artifact_record") != 1:
            raise BondError("unsupported or malformed Bond artifact record")
        try:
            document, ref, sha, fmt = (value[k] for k in ("document", "content_ref", "sha256", "format"))
            version, manifest, base, title = (value.get(k) for k in ("version", "manifest", "base", "title"))
            hashes = value.get("source_hashes", {})
            if not all(isinstance(v, str) for v in (document, ref, sha, fmt)):
                raise ValueError("document, reference, hash and format must be strings")
            if not all(v is None or isinstance(v, str) for v in (version, manifest, base, title)):
                raise ValueError("invalid optional record field")
            if not isinstance(hashes, dict) or not all(isinstance(v, str) for v in hashes.values()):
                raise ValueError("source hashes must be strings")
            assert isinstance(document, str) and isinstance(ref, str) and isinstance(sha, str) and isinstance(fmt, str)
            assert version is None or isinstance(version, str)
            assert manifest is None or isinstance(manifest, str)
            assert base is None or isinstance(base, str)
            assert title is None or isinstance(title, str)
            return cls(document, ref, Content(sha, Format(fmt), None if version is None else VersionId(version)),
                       None if manifest is None else manifest.encode(), None if base is None else VersionId(base),
                       title, {k: v for k, v in hashes.items() if isinstance(v, str)})
        except (KeyError, ValueError) as e:
            raise BondError(f"malformed Bond artifact record: {e}") from e


@dataclass(frozen=True)
class ArtifactChange:
    """A newly accepted filing. A staged change is pending until its record is published by the application."""

    record: ArtifactRecord
    advanced: bool
    new_content: bool


Validate = Callable[[WritePlan], Awaitable[None]]
Publish = Callable[[ArtifactChange], Awaitable[None]]


class ArtifactHost:
    """A caller-scoped artifact host. Use a new instance for each authorized snapshot/session.

    records are in authoritative journal order. First base wins; rejected records are counted in lost and their
    content is never promoted to a source. A deferred application's finalizer uses this same replay rule.
    This implementation replays a bounded journal in memory; it is not an indexed large-corpus backend.
    """

    def __init__(
        self, workspace: Workspace, artifacts: Artifacts, sources: Sequence[Source] = (),
        records: Sequence[ArtifactRecord] = (), *, validate_output: Validate | None = None,
        publish: Publish | None = None, identities: ArtifactIdentities | None = None,
    ):
        self.workspace, self.artifacts = workspace, artifacts
        self._validate_output, self._publish = validate_output, publish
        self._identities = identities if identities is not None else ArtifactIdentities()
        self.changes: list[ArtifactChange] = []
        self.lost: Counter[str] = Counter()
        written_refs = {r.content_ref for r in records}
        admitted = [s for s in sources if s.ref not in written_refs]
        self._sources = {s.name: s for s in admitted}
        if any(self._sources[s.name] != s for s in admitted):
            raise ValueError("source names must be unique")
        self._source_refs = {s.ref for s in admitted}
        self._hashes: dict[str, str] = {}
        self._documents: dict[str, Document] = {}
        self._contents: dict[VersionId, Content] = {}
        self._manifests: dict[VersionId, bytes] = {}
        self._refs: dict[str, str] = {}
        self._bytes: dict[str, bytes] = {}
        self._native_refs = self._source_refs | written_refs
        self._records: list[ArtifactRecord] = []
        for record in records:
            for ref, sha in record.source_hashes.items():
                if ref in self._source_refs:
                    self._bind(ref, sha)
        for source in admitted:
            sha = source.sha256 if source.sha256 is not None else self._identities.get(source.ref)
            if sha is not None:
                self._bind(source.ref, sha)
        for record in records:
            if record.document in self._sources or self._conflict(record):
                self.lost[record.document] += 1
            else:
                self._apply(record)

    def bond(self, links: Links = ()) -> Bond:
        return Bond(self, self.workspace, keep=self.keep, links=links)

    @property
    def records(self) -> tuple[ArtifactRecord, ...]:
        """Accepted records, including this session's changes, in filing order."""
        return tuple(self._records)

    @property
    def sources(self) -> tuple[Source, ...]:
        """The admitted sources, with recorded outputs removed."""
        return tuple(self._sources.values())

    def hold(self, data: bytes, ref: str) -> None:
        """Register bytes already stored under a native reference, before filing a producer's output."""
        sha = hash_bytes(data)
        self._bytes[sha] = data
        self._refs.setdefault(sha, ref)

    def _bind(self, ref: str, sha: str) -> None:
        if ref in self._hashes and self._hashes[ref] != sha:
            raise BondError(f"immutable artifact {ref!r} was assigned different hashes")
        self._hashes[ref] = sha
        self._identities.remember(ref, sha)
        self._refs.setdefault(sha, ref)

    async def _hash(self, sources: Sequence[Source]) -> None:
        missing = list(dict.fromkeys(s.ref for s in sources if s.ref not in self._hashes))
        if not missing:
            return
        found = await self.artifacts.read(missing)
        for ref in missing:
            if (data := found.get(ref)) is not None:
                sha = hash_bytes(data)
                self._bind(ref, sha)
                self._bytes[sha] = data

    async def names(self) -> list[str]:
        return [*self._sources, *self._documents]

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        await self._hash([self._sources[n] for n in names if n in self._sources])
        found = {}
        for name in names:
            if (source := self._sources.get(name)) is not None:
                if (sha := self._hashes.get(source.ref)) is not None:
                    found[name] = Document(name, Content(sha, source.format), source.title)
            elif name in self._documents:
                found[name] = self._documents[name]
        return found

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        found = {v: c for v in ids if (c := self._contents.get(VersionId(v))) is not None}

        def sources() -> None:
            for s in self._sources.values():
                if (sha := self._hashes.get(s.ref)) is not None and sha in ids:
                    found.setdefault(sha, Content(sha, s.format))

        sources()
        if any(v not in found for v in ids):
            await self._hash(list(self._sources.values()))
            sources()
        return found

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        missing = [h for h in dict.fromkeys(sha256s) if h not in self._bytes and h in self._refs]
        if missing:
            fetched = await self.artifacts.read(list(dict.fromkeys(self._refs[h] for h in missing)))
            for sha in missing:
                if (data := fetched.get(self._refs[sha])) is not None:
                    self._bytes[sha] = data
        return {h: self._bytes[h] for h in sha256s if h in self._bytes}

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {v: self._manifests[v] for v in versions if v in self._manifests}

    def _conflict(self, record: ArtifactRecord) -> Issue | None:
        current = self._documents.get(record.document)
        problem = filing_problem(None if current is None else current.head.id,
                                 record.document, record.base, record.version)
        return None if problem is None else problem.issue()

    def _apply(self, record: ArtifactRecord) -> bool:
        self._contents[record.version] = record.content
        self._refs.setdefault(record.content.sha256, record.content_ref)
        if record.manifest is not None:
            self._manifests[record.version] = record.manifest
        previous = self._documents.get(record.document)
        advanced = previous is None or previous.head != record.content
        if previous is None:
            earlier = ()
        elif advanced:
            earlier = (*(previous.earlier or ()), previous.head)
        else:
            earlier = previous.earlier
        title = record.title if record.title is not None else (None if previous is None else previous.title)
        self._documents[record.document] = Document(record.document, record.content, title, earlier)
        self._records.append(record)
        return advanced

    async def keep(self, plan: WritePlan) -> KeepResult:
        f = plan.filing
        if f.document in self._sources:
            raise WriteError([Issue(IssueCode.INVALID_NAME, f"{f.document!r} is a read-only source",
                                    hint="write a new document under a name of your own")])
        current = self._documents.get(f.document)
        if problem := filing_problem(None if current is None else current.head.id, f.document, f.base, f.version):
            raise WriteError([problem.issue()])
        advanced = current is None or current.head.id != f.version
        if current is not None and not advanced and (f.title is None or f.title == current.title):
            pending = self._publish is None and any(c.record.document == f.document and c.record.version == f.version
                                                    for c in self.changes)
            return KeepResult(False, pending=pending)
        if self._validate_output is not None:
            await self._validate_output(plan)
        if plan.new is not None:
            data, manifest = plan.new.data, plan.new.manifest
        else:
            data = (await self.read([f.content.sha256])).get(f.content.sha256)
            manifest = self._manifests.get(f.version)
        ref = self._refs.get(f.content.sha256)
        if ref is None:
            if data is None:
                raise BondError("the content being filed is unavailable")
            ref = await self.artifacts.put(data, f.content.format)
        supports = set() if manifest is None else {
            s.version for c in from_manifest(manifest).citations for s in c.supports
        }
        source_hashes = {r: h for r, h in self._hashes.items() if h in supports}
        record = ArtifactRecord(f.document, ref, f.content, manifest, f.base, f.title, source_hashes)
        change = ArtifactChange(record, advanced, ref not in self._native_refs)
        if self._publish is not None:
            await self._publish(change)  # durable acceptance/CAS belongs to the application; no overlay on failure
        if data is not None:
            self._bytes[f.content.sha256] = data
        self._native_refs.add(ref)
        self._apply(record)
        self.changes.append(change)
        return KeepResult(advanced, pending=self._publish is None)

    def is_source(self, document: str) -> bool:
        return document in self._sources

    async def artifact(self, version: VersionId) -> tuple[str, bytes] | None:
        """The native reference and bytes for a visible version, for application citation renderers."""
        content = (await self.contents([version])).get(version)
        if content is None:
            return None
        data = (await self.read([content.sha256])).get(content.sha256)
        ref = self._refs.get(content.sha256)
        return None if data is None or ref is None else (ref, data)
