"""A folder as a host: the files are the documents, and Bond keeps only provenance beside them.

The folder is the customer's: people put files in it and read what agents wrote there with whatever tools they
like (an editor, a synced drive, git). Bond adds a .bond directory and nothing else:

    <root>/<path>                     the documents, named by their paths ("policies/ip112.md")
    <root>/.bond/workspace.json       the workspace's id, made once
    <root>/.bond/documents/<h>.json   per document Bond filed or saw cited: its name, title and the content it held
    <root>/.bond/manifests/<v>.json   per version Bond wrote: its manifest (docs/hosts.md)

Bond keeps no copy of any document: the folder's files are the only bytes there are. Removing a file takes it out of
what agents can read. A file people put there is a source if Bond reads its suffix (.md, .json, .csv, .tsv, .srg, .pdf):
it is known by the sha256 of its bytes, and Bond keeps nothing for it until a write cites it. A folder keeps no old
versions, so content whose file was changed or removed can no longer be read: what cites it is reported
unverifiable, never quietly trusted. A source a person edits gets new content, and its record in .bond says which
content it held, so Bond can say that cited evidence was superseded.

A document Bond wrote (an output, a transcription) is never taken for a source: if a person edits its file, the
version Bond wrote can't be read any more, and drift() names it, until the next write to it.

Writers coordinate through a lock file in .bond, which makes keep's compare-and-set on a document's head safe across
processes on one machine.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .api import Bond, Links
from .formats import from_suffix
from .host import Document, filing_problem
from .ids import hash_bytes
from .manifest import now
from .models import BondError, Content, Format, Issue, IssueCode, Ref, VersionId, Workspace, WriteError
from .plans import WritePlan

META = ".bond"
LOCK_TIMEOUT = 10.0  # seconds keep waits for another writer's lock before giving up


@dataclass(frozen=True)
class _Entry:
    """What .bond keeps for a document: its title, and the content it held as Bond last saw it, oldest first."""

    name: str
    title: str | None
    held: list[Content]


class Folder:
    """A folder of files as one workspace, read and written in place: a Resolver, and keep."""

    def __init__(self, root: str | os.PathLike[str], name: str | None = None):
        """The folder at root (it must exist), as the workspace called name (by default, the folder's name)."""
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise BondError(f"{self.root} is not a folder")
        self.meta = self.root / META
        for part in ("documents", "manifests"):
            (self.meta / part).mkdir(parents=True, exist_ok=True)
        self.workspace = self._workspace(name or self.root.name)
        self._hashes: dict[Path, tuple[tuple[int, int], str]] = {}  # file -> (mtime and size, its bytes' sha256)

    def bond(self, links: Links = ()) -> Bond:
        """The engine on this folder: it reads the folder's files and keeps its writes here."""
        return Bond(self, self.workspace, keep=self.keep, links=links)

    def _workspace(self, name: str) -> Workspace:
        path = self.meta / "workspace.json"
        try:
            with open(path, "x", encoding="utf-8") as f:  # made once; another process making it first wins
                json.dump({"id": "ws_" + uuid.uuid4().hex, "created_at": now()}, f)
        except FileExistsError:
            pass
        obj = json.loads(path.read_text(encoding="utf-8"))
        return Workspace(obj["id"], name, obj["created_at"])

    # --- the Resolver ---

    async def names(self) -> list[str]:
        return [d.name for d in self._documents()]

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        wanted = set(names)
        return {d.name: d for d in self._documents() if d.name in wanted}

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        wanted = set(ids)
        found: dict[str, Content] = {}
        for d in self._documents():
            for c in (*(d.earlier or ()), d.head):
                if c.id in wanted:
                    found.setdefault(c.id, c)  # the same bytes held in two formats: the first document's
        return found

    def _documents(self) -> list[Document]:
        """Every file that is a document: one Bond wrote, its head the content Bond last filed (whatever the file
        holds now); any other, a source, its head the file's bytes now."""
        entries = self._entries()
        docs = []
        for path in self._files():
            name = self._name(path)
            entry = entries.get(name)
            last = entry.held[-1] if entry else None
            if entry is not None and last is not None and last.version is not None:  # Bond wrote it: never a source
                docs.append(Document(name, last, entry.title, tuple(entry.held[:-1])))
                continue
            fmt = last.format if last is not None else from_suffix(path.suffix)
            sha = self._hash(path)
            if fmt is None or sha is None:
                continue
            head = Content(sha, fmt)
            earlier = None if entry is None else tuple(c for c in entry.held if c != head)
            docs.append(Document(name, head, entry.title if entry else None, earlier))
        return docs

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        wanted = {h for h in sha256s if _is_hash(h)}
        found: dict[str, bytes] = {}
        for path in self._files():
            if wanted and (sha := self._hash(path)) in wanted and (data := _read(path)) is not None \
                    and hash_bytes(data) == sha:
                found[sha] = data
                wanted.discard(sha)
        return found

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        paths = {v: self.meta / "manifests" / f"{v}.json" for v in versions if _is_hash(v)}
        return {v: path.read_bytes() for v, path in paths.items() if path.is_file()}

    # --- keep ---

    async def keep(self, plan: WritePlan) -> bool:
        """Keep a plan in the folder: note the sources it cites, then its manifest, then file it (its record in
        .bond), then write its file. Raises WriteError for a name that isn't a path in the folder, or with
        filing_problem's conflict if the document moved since the plan was made."""
        f = plan.filing
        path = self._path(f.document)
        with self._lock():
            docs = {d.name: d for d in self._documents()}
            doc = docs.get(f.document)
            if conflict := filing_problem(doc.head.id if doc else None, f.document, f.base, f.version):
                raise WriteError([conflict.issue()])
            if plan.new is not None:
                data = plan.new.data
                self._note_cited({s.version for c in plan.new.citations for s in c.supports if isinstance(s, Ref)},
                                 docs.values())
                if (body := plan.new.manifest) is not None:
                    _create(self.meta / "manifests" / f"{f.version}.json", body)
            else:
                found = (await self.read([f.content.sha256])).get(f.content.sha256)
                if found is None:
                    raise BondError(f"the folder holds no content {f.content.sha256[:12]}… to file")
                data = found
            advanced = doc is None or doc.head.id != f.version
            entry = self._entries().get(f.document)
            held = [] if doc is None else [*(doc.earlier or ()), doc.head]
            if advanced:
                held.append(f.content)
            title = entry.title if entry else None
            if f.title is not None and (advanced or f.base == f.version or title is None):
                title = f.title  # a plan kept again doesn't undo a title given since; one made to retitle does
            self._save(_Entry(f.document, title, held))
            if _read(path) != data:
                _write(path, data)
            return advanced

    def drift(self) -> list[str]:
        """Documents Bond wrote whose file a person changed since, by name. The version Bond wrote can't be read any
        more, so what rests on it is unverifiable until the next write to the document."""
        changed = []
        for name, entry in self._entries().items():
            last = entry.held[-1]
            sha = self._hash(self._file(name))
            if last.version is not None and sha is not None and sha != last.sha256:
                changed.append(name)
        return sorted(changed)

    # --- the folder ---

    def _note_cited(self, versions: set[VersionId], docs: Iterable[Document]) -> None:
        """Note cited sources in the record of the document holding each, so an edit to it later shows the cited
        content superseded. Content Bond wrote is in its document's record already."""
        for doc in docs:
            if doc.head.version is not None or doc.head.id not in versions:
                continue
            entry = self._entries().get(doc.name)
            if entry is None or entry.held[-1] != doc.head:
                self._save(_Entry(doc.name, entry.title if entry else None, [*(doc.earlier or ()), doc.head]))

    def _entries(self) -> dict[str, _Entry]:
        entries = {}
        for path in (self.meta / "documents").glob("*.json"):
            obj = json.loads(path.read_text(encoding="utf-8"))
            held = [Content(c["sha256"], Format(c["format"]), c["version"] and VersionId(c["version"]))
                    for c in obj["held"]]
            entries[obj["name"]] = _Entry(obj["name"], obj["title"], held)
        return entries

    def _save(self, entry: _Entry) -> None:
        _write(self.meta / "documents" / f"{hash_bytes(entry.name.encode())}.json", json.dumps({
            "name": entry.name, "title": entry.title,
            "held": [{"sha256": c.sha256, "format": c.format.value, "version": c.version} for c in entry.held],
        }).encode())

    def _files(self) -> list[Path]:
        """Every file in the folder outside dot-directories, whatever its suffix."""
        found = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            found += [Path(dirpath) / f for f in sorted(filenames) if not f.startswith(".")]
        return found

    def _hash(self, path: Path) -> str | None:
        """A file's sha256, recomputed only when the file changes; None if it can't be read."""
        try:
            stat = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        seen = self._hashes.get(path)
        if seen is None or seen[0] != (stat.st_mtime_ns, stat.st_size):
            data = _read(path)
            if data is None:
                return None
            seen = ((stat.st_mtime_ns, stat.st_size), hash_bytes(data))
            self._hashes[path] = seen
        return seen[1]

    def _name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _file(self, name: str) -> Path:
        return self.root.joinpath(*PurePosixPath(name).parts)

    def _path(self, name: str) -> Path:
        """The file a document's name addresses; WriteError(invalid_name) for a name that isn't a plain relative
        path inside the folder (no "..", no part starting with "."), so no write can leave the folder."""
        pure = PurePosixPath(name)
        problem = None
        if "\\" in name or pure.is_absolute() or not pure.parts:
            problem = "a document's name here is a relative path, with / between folders"
        elif any(p in ("", ".", "..") or p.startswith(".") for p in pure.parts):
            problem = "a document's name here can't have '..' or parts starting with '.'"
        path = self._file(name)
        if problem is None and not path.resolve().is_relative_to(self.root):
            problem = "a document's name here must stay inside the folder"
        if problem is None and (path.is_dir() or any(p.is_file() for p in path.parents)):
            problem = "a document's name here can't be a folder, or have a file as one of its folders"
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


def _is_hash(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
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
