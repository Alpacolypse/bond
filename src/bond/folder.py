"""A folder as a host: the files are the documents, and Bond keeps only provenance beside them.

A reference host for running Bond on a system of record it doesn't own. The folder is the customer's: people
put files in it and read what agents wrote there with whatever tools they like (an editor, a synced drive, git).
Bond adds a .bond directory and nothing else:

    <root>/<path>                     every file with a known suffix outside dot-directories: a document named by
                                      its path ("policies/ip112.md")
    <root>/.bond/workspace.json       the workspace's id and name, made once
    <root>/.bond/documents/<h>.json   one per document Bond wrote: its name, id, head, title and creation time
    <root>/.bond/manifests/<v>.json   one per version Bond wrote, and per source version cited (docs/manifest.md)
    <root>/.bond/pins/<sha256>        the bytes of every version Bond wrote or cited

A file Bond didn't write is a source: Bond names and cites it by its bytes, and stores nothing for it until it is
cited. A folder keeps no old versions, so citing a version pins it: its bytes and manifest are copied into .bond
when a write that cites it is kept, and a source edited or removed afterwards still verifies. A platform with
versions of its own (S3 versioning, a document store's revisions, git) needs no pins.

Bond-written documents are filed in .bond/documents, so an output never passes for a source, whatever happens to
its file. A file changed outside Bond after Bond wrote it is drift(): Bond still reads the version it wrote,
pinned, until the next write to it.

Writers coordinate through a lock file in .bond (keep takes it for the compare-and-set on a document's head), so
any number of processes on one machine, or on a filesystem with exclusive create, can share a folder.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from .api import Bond, Links
from .formats import from_suffix
from .host import Derived, Record, Searcher, from_manifest, manifest, source_record, source_version
from .ids import hash_bytes
from .locators import VersionLocator
from .models import (
    BondError,
    Citation,
    CitationKind,
    DocumentId,
    DocumentRef,
    Issue,
    IssueCode,
    Ref,
    Version,
    VersionId,
    Workspace,
    WriteError,
)
from .plans import WritePlan
from .storage import filing_problem
from .storage.store import now

META = ".bond"
LOCK_TIMEOUT = 10.0  # seconds keep waits for another writer's lock before giving up


class Folder(Derived):
    """A folder of files as one workspace, read and written in place. See the module's docstring."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise BondError(f"{self.root} is not a folder")
        self.meta = self.root / META
        for part in ("documents", "manifests", "pins"):
            (self.meta / part).mkdir(parents=True, exist_ok=True)
        self.workspace = self._workspace()
        self._sources: dict[Path, tuple[tuple[int, int], Record]] = {}  # file -> (its mtime and size, its record)

    @classmethod
    def open(
        cls, root: str | os.PathLike[str], *, searcher: Searcher | None = None, links: Links = (),
    ) -> Bond:
        """The engine on a folder: it reads the folder's files and keeps its writes there."""
        folder = cls(root)
        return Bond(folder, folder.workspace, keep=folder.keep, searcher=searcher, links=links)

    def _workspace(self) -> Workspace:
        path = self.meta / "workspace.json"
        made = {"id": "ws_" + uuid.uuid4().hex, "name": self.root.name, "created_at": now()}
        try:
            with open(path, "x", encoding="utf-8") as f:  # made once; another process making it first wins
                json.dump(made, f)
        except FileExistsError:
            pass
        obj = json.loads(path.read_text(encoding="utf-8"))
        return Workspace(obj["id"], obj["name"], obj["created_at"])

    # --- the Resolver: versions by id ---

    def record(self, version: VersionId) -> Record | None:
        path = self.meta / "manifests" / f"{version}.json"
        if _is_id(version) and path.is_file():
            return from_manifest(path.read_bytes(), version)
        return next((r for r in self._source_records().values() if r.version.id == version), None)

    def blob(self, content_hash: str) -> bytes | None:
        if not _is_id(content_hash):
            return None
        pinned = self.meta / "pins" / content_hash
        if pinned.is_file():
            return pinned.read_bytes()
        for path, record in self._source_records().items():
            if record.version.content_hash == content_hash:
                data = _read(path)
                if data is not None and hash_bytes(data) == content_hash:
                    return data
        return None

    # --- the Resolver: what is in play ---

    def versions(self) -> list[Version]:
        found: dict[VersionId, Version] = {}
        for path in sorted((self.meta / "manifests").glob("*.json")):
            v = VersionId(path.stem)
            record = from_manifest(path.read_bytes(), v)
            found[v] = record.version
        for record in self._source_records().values():
            found.setdefault(record.version.id, record.version)
        return sorted(found.values(), key=lambda v: (v.created_at, v.id))

    def documents(self) -> list[DocumentRef]:
        written = self._written()
        docs = list(written.values())
        for path, record in self._source_records().items():
            name = self._name(path)
            if name not in written:
                docs.append(DocumentRef(_doc_id(name), name, record.version.id, record.version.created_at))
        return sorted(docs, key=lambda d: (d.created_at, d.name))

    def document(self, name: str) -> DocumentRef | None:
        return next((d for d in self.documents() if d.name == name), None)

    # --- keeping ---

    def keep(self, plan: WritePlan) -> bool:
        """Keep a plan in the folder: pin what it cites, then its version's bytes and manifest, then file it (its
        entry in .bond/documents, the commit point), then write its file. A source (a version whose only citation
        declares it a source throughout) is filed as a plain file. Raises WriteError for a name that isn't a path
        in the folder, or stale_base if the document moved since the plan was made."""
        f = plan.filing
        path = self._path(f.document)
        with self._lock():
            doc = self.document(f.document)
            if conflict := filing_problem(doc, f.document, f.base, f.version):
                raise WriteError([Issue(conflict.code, conflict.message, hint=conflict.hint)])
            if plan.new is not None:
                data, created = plan.new.data, now()
                citations = list(plan.new.citations)
                is_source = _is_source(plan.new.citations)
                body = manifest(plan.new, created)
            else:
                record = self.record(f.version)
                stored = None if record is None else self.blob(record.version.content_hash)
                if record is None or stored is None:
                    raise BondError(f"the folder holds no version {f.version[:12]}… to file")
                data, created, body = stored, record.version.created_at, None
                citations = [c.as_written() for c in record.citations]
                is_source = _is_source(citations)
            for c in citations:
                for s in c.supports:
                    if isinstance(s, Ref):
                        self._pin(s.version)
            advanced = doc is None or doc.head != f.version
            entry = self.meta / "documents" / f"{hash_bytes(f.document.encode())}.json"
            if is_source:
                if advanced or not path.is_file():
                    _write(path, data)
                entry.unlink(missing_ok=True)  # a file Bond didn't write provenance for is a source
                return advanced
            _write(self.meta / "pins" / hash_bytes(data), data)
            if body is not None:
                _create(self.meta / "manifests" / f"{f.version}.json", body)
            title = f.title if f.title is not None else (doc.title if doc is not None else None)
            written = self._written().get(f.document)
            _write(entry, json.dumps({
                "name": f.document, "id": written.id if written else "doc_" + uuid.uuid4().hex,
                "head": f.version, "title": title, "created_at": written.created_at if written else created,
            }).encode())
            if advanced or hash_bytes(_read(path) or b"") != hash_bytes(data):
                _write(path, data)
            return advanced

    def drift(self) -> list[str]:
        """Documents Bond wrote whose file no longer holds what Bond wrote (edited, replaced or removed outside
        Bond), by name. Bond keeps reading the version it wrote, pinned, until the next write to the document."""
        changed = []
        for doc in self._written().values():
            record = self.record(doc.head)
            data = _read(self._path(doc.name))
            if record is None or data is None or hash_bytes(data) != record.version.content_hash:
                changed.append(doc.name)
        return changed

    # --- the folder ---

    def _written(self) -> dict[str, DocumentRef]:
        docs = {}
        for path in sorted((self.meta / "documents").glob("*.json")):
            obj = json.loads(path.read_text(encoding="utf-8"))
            docs[obj["name"]] = DocumentRef(DocumentId(obj["id"]), obj["name"], VersionId(obj["head"]),
                                            obj["created_at"], obj["title"])
        return docs

    def _files(self) -> list[Path]:
        found = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                if not name.startswith(".") and from_suffix(Path(name).suffix) is not None:
                    found.append(Path(dirpath) / name)
        return found

    def _source_records(self) -> dict[Path, Record]:
        """Each file Bond didn't write, as a source: its record, recomputed only when its file changes."""
        written = set(self._written())
        records: dict[Path, Record] = {}
        for path in self._files():
            if self._name(path) in written:
                continue
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            seen = self._sources.get(path)
            if seen is None or seen[0] != (stat.st_mtime_ns, stat.st_size):
                data = _read(path)
                fmt = from_suffix(path.suffix)
                if data is None or fmt is None:
                    continue
                at = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="microseconds")
                seen = ((stat.st_mtime_ns, stat.st_size), source_record(data, fmt, at))
                self._sources[path] = seen
            records[path] = seen[1]
        return records

    def _pin(self, version: VersionId) -> None:
        """Copy a cited version's bytes and manifest into .bond, if they aren't there yet (a version in a linked
        workspace is that workspace's to keep)."""
        record = self.record(version)
        if record is None:
            return
        pinned = self.meta / "pins" / record.version.content_hash
        if not pinned.is_file():
            data = self.blob(record.version.content_hash)
            if data is None:
                raise BondError(f"version {version[:12]}… is cited, but its bytes are gone from the folder")
            _write(pinned, data)
        path = self.meta / "manifests" / f"{version}.json"
        if not path.is_file():  # a source: its manifest follows from its bytes and format
            data = pinned.read_bytes()
            _create(path, manifest(source_version(data, record.version.format), record.version.created_at))

    def _name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _path(self, name: str) -> Path:
        """The file a document's name addresses; WriteError(invalid_name) for a name that isn't a plain relative
        path inside the folder (no "..", no dot-directories, a known suffix), so no write can leave the folder."""
        pure = PurePosixPath(name)
        problem = None
        if "\\" in name or pure.is_absolute() or not pure.parts:
            problem = "a document's name here is a relative path, with / between folders"
        elif any(p in ("", ".", "..") or p.startswith(".") for p in pure.parts):
            problem = "a document's name here can't have '..' or parts starting with '.'"
        elif from_suffix(pure.suffix) is None and not _transcription_like(pure):
            problem = "a document's name here ends in a suffix its format is known by (.md, .json, .csv, ...)"
        path = self.root.joinpath(*pure.parts)
        if problem is None and not path.resolve().is_relative_to(self.root):
            problem = "a document's name here must stay inside the folder"
        if problem is not None:
            raise WriteError([Issue(IssueCode.INVALID_NAME, f"{name!r}: {problem}")])
        return path

    @contextmanager
    def _lock(self) -> Generator[None]:
        lock = self.meta / "lock"
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if time.monotonic() > deadline:
                    raise BondError(f"another writer has held {lock} for {LOCK_TIMEOUT:.0f}s; if none is running, "
                                    "remove it") from None
                time.sleep(0.01)
        try:
            yield
        finally:
            os.close(fd)
            lock.unlink(missing_ok=True)


def _is_source(citations: Sequence[Citation]) -> bool:
    """Whether a version's citations declare it a source throughout, and nothing else."""
    return (len(citations) == 1 and citations[0].kind is CitationKind.SOURCE
            and isinstance(citations[0].claim, VersionLocator) and not citations[0].supports)


def _transcription_like(pure: PurePosixPath) -> bool:
    """A transcription's name (bond.transcription.transcription_name): a document's name and a producer's id."""
    return from_suffix(PurePosixPath(pure.stem).suffix) is not None


def _is_id(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _doc_id(name: str) -> DocumentId:
    return DocumentId("doc_" + hash_bytes(name.encode())[:32])


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        return None


def _write(path: Path, data: bytes) -> None:
    """Replace a file's bytes atomically: readers see the old file or the new one, never part of either."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _create(path: Path, data: bytes) -> None:
    """Write a content-addressed file once: one already there holds the same bytes."""
    if not path.is_file():
        _write(path, data)


__all__ = ["Folder"]
