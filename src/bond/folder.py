"""A folder as a host: the files are the documents, and Bond keeps only provenance beside them.

The folder is the customer's: people put files in it and read what agents wrote there with whatever tools they
like (an editor, a synced drive, git). Bond adds a .bond directory and nothing else:

    <root>/<path>                     the documents, named by their paths ("policies/ip112.md")
    <root>/.bond/workspace.json       the workspace's id, made once
    <root>/.bond/documents/<h>.json   per document Bond filed or saw cited: its name, title and history
    <root>/.bond/manifests/<v>.json   per version Bond filed or saw cited: its manifest (docs/hosts.md)

Bond keeps no copy of any document: the folder's files are the only bytes there are. Removing a file takes it out of
what agents can read. A file people put there is a source if Bond reads its suffix (.md, .json, .csv, .tsv, .pdf),
and Bond keeps nothing for it until a write cites it. A folder keeps no old versions, so a version whose file was
changed or removed can no longer be read: what cites it is reported unverifiable, never quietly trusted. A source a
person edits gets a new version, and its history in .bond says which versions it held, so Bond can say that cited
evidence was superseded.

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
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from .api import Bond, Links
from .formats import from_suffix
from .host import filing_problem
from .ids import hash_bytes
from .manifest import Record, from_manifest, is_source, manifest, now, source_record, source_version
from .models import (
    BondError,
    DocumentId,
    DocumentRef,
    Format,
    HistoryEntry,
    Issue,
    IssueCode,
    Ref,
    Version,
    VersionId,
    Workspace,
    WriteError,
)
from .plans import WritePlan

META = ".bond"
LOCK_TIMEOUT = 10.0  # seconds keep waits for another writer's lock before giving up


@dataclass(frozen=True)
class _Entry:
    """What .bond keeps for a document: its title, and the versions it held, oldest first."""

    name: str
    created_at: str
    title: str | None
    history: list[HistoryEntry]


class Folder:
    """A folder of files as one workspace, read and written in place: a Resolver with History, and keep."""

    def __init__(self, root: str | os.PathLike[str], name: str | None = None):
        """The folder at root (it must exist), as the workspace called name (by default, the folder's name)."""
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise BondError(f"{self.root} is not a folder")
        self.meta = self.root / META
        for part in ("documents", "manifests"):
            (self.meta / part).mkdir(parents=True, exist_ok=True)
        self.workspace = self._workspace(name or self.root.name)
        self._hashed: dict[Path, tuple[tuple[int, int], Record]] = {}  # file -> (mtime and size, its source record)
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

    def record(self, version: VersionId) -> Record | None:
        if not _is_id(version):
            return None
        path = self.meta / "manifests" / f"{version}.json"
        if path.is_file():
            return from_manifest(path.read_bytes(), _mtime(path), version)
        return next((r for _, r in self._sources() if r.version.id == version), None)

    def blob(self, content_hash: str) -> bytes | None:
        if not _is_id(content_hash):
            return None
        for path in self._files():
            if self._hash(path) == content_hash and (data := _read(path)) is not None \
                    and hash_bytes(data) == content_hash:
                return data
        return None

    def versions(self) -> list[Version]:
        found: dict[VersionId, Version] = {}
        for path in (self.meta / "manifests").glob("*.json"):
            found[VersionId(path.stem)] = from_manifest(path.read_bytes(), _mtime(path), VersionId(path.stem)).version
        for _, record in self._sources():
            found.setdefault(record.version.id, record.version)
        return sorted(found.values(), key=lambda v: (v.created_at, v.id))

    def documents(self) -> list[DocumentRef]:
        return sorted(self._documents().values(), key=lambda d: (d.created_at, d.name))

    def document(self, name: str) -> DocumentRef | None:
        return self._documents().get(name)

    # --- History ---

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        doc = next((d for d in self.documents() if d.id == document), None)
        return [] if doc is None else self._history(doc)

    def holding(self, version: VersionId) -> list[DocumentRef]:
        return [d for d in self.documents() if any(e.version == version for e in self._history(d))]

    def _history(self, doc: DocumentRef) -> list[HistoryEntry]:
        entry = self._entries().get(doc.name)
        history = [] if entry is None else list(entry.history)
        if not history or history[-1].version != doc.head:  # a person changed the file since Bond last saw it
            base = history[-1].version if history else None
            history.append(HistoryEntry(len(history) + 1, doc.head, base, doc.created_at))
        return history

    # --- keep ---

    def keep(self, plan: WritePlan) -> bool:
        """Keep a plan in the folder: note what it cites, then its version's manifest, then file it (its history in
        .bond), then write its file. Raises WriteError for a name that isn't a path in the folder, or
        with filing_problem's conflict if the document moved since the plan was made."""
        f = plan.filing
        path = self._path(f.document)
        with self._lock():
            doc = self.document(f.document)
            if conflict := filing_problem(doc, f.document, f.base, f.version):
                raise WriteError([conflict.issue()])
            if plan.new is not None:
                data, body = plan.new.data, manifest(plan.new)
                cited = [s.version for c in plan.new.citations for s in c.supports if isinstance(s, Ref)]
            else:
                record = self.record(f.version)
                stored = None if record is None else self.blob(record.version.content_hash)
                if record is None or stored is None:
                    raise BondError(f"the folder holds no version {f.version[:12]}… to file")
                data, body = stored, None
                cited = [s.version for c in record.citations for s in c.supports if s.version != f.version]
            for version in cited:
                self._note_cited(version)
            if body is not None:
                _create(self.meta / "manifests" / f"{f.version}.json", body)
            advanced = doc is None or doc.head != f.version
            entry = self._entries().get(f.document)
            history = [] if doc is None else self._history(doc)
            if advanced:
                history.append(HistoryEntry(len(history) + 1, f.version, f.base, now()))
            title = entry.title if entry else None
            if f.title is not None and (advanced or f.base == f.version or title is None):
                title = f.title  # a plan kept again doesn't undo a title given since; one made to retitle does
            self._save(_Entry(f.document, entry.created_at if entry else now(), title, history))
            if _read(path) != data:
                _write(path, data)
            return advanced

    def drift(self) -> list[str]:
        """Documents Bond wrote whose file a person changed since, by name. The version Bond wrote can't be read any
        more, so what rests on it is unverifiable until the next write to the document."""
        changed = []
        for name, entry in self._entries().items():
            head = self.record(entry.history[-1].version)
            data = _read(self._file(name))
            if head is not None and self._is_written(head) and data is not None \
                    and hash_bytes(data) != head.version.content_hash:
                changed.append(name)
        return sorted(changed)

    # --- the folder ---

    def _documents(self) -> dict[str, DocumentRef]:
        """Every file that is a document, by name: one Bond wrote, its head the version Bond last filed; any other,
        a source, its head its current bytes."""
        entries = self._entries()
        docs: dict[str, DocumentRef] = {}
        for name, entry in entries.items():
            path = self._file(name)
            if not path.is_file():
                continue  # a person removed it
            head = entry.history[-1].version
            record = self.record(head)
            if record is None or not self._is_written(record):  # a source: its file is its head
                current = self._source(path, None if record is None else record.version.format)
                if current is None:
                    continue
                head = current.version.id
            docs[name] = DocumentRef(_doc_id(name), name, head, entry.created_at, entry.title)
        for path, record in self._sources():
            name = self._name(path)
            if name not in entries:
                docs[name] = DocumentRef(_doc_id(name), name, record.version.id, record.version.created_at)
        return docs

    def _is_written(self, record: Record) -> bool:
        """Whether a version is one Bond wrote with citations of its own, not a source."""
        return not is_source([c.as_written() for c in record.citations])

    def _entries(self) -> dict[str, _Entry]:
        entries = {}
        for path in (self.meta / "documents").glob("*.json"):
            obj = json.loads(path.read_text(encoding="utf-8"))
            history = [HistoryEntry(e["seq"], VersionId(e["version"]), e["base"] and VersionId(e["base"]), e["at"])
                       for e in obj["history"]]
            entries[obj["name"]] = _Entry(obj["name"], obj["created_at"], obj["title"], history)
        return entries

    def _save(self, entry: _Entry) -> None:
        _write(self.meta / "documents" / f"{hash_bytes(entry.name.encode())}.json", json.dumps({
            "name": entry.name, "created_at": entry.created_at, "title": entry.title,
            "history": [{"seq": e.seq, "version": e.version, "base": e.base, "at": e.at}
                        for e in entry.history],
        }).encode())

    def _sources(self) -> list[tuple[Path, Record]]:
        """Each file that is a source as it is now: one Bond filed as a source (in the format it was filed in), or
        any other file whose suffix Bond reads that Bond didn't write."""
        filed: dict[str, Format | None] = {}
        for name, entry in self._entries().items():
            r = self.record(entry.history[-1].version)
            filed[name] = None if r is not None and self._is_written(r) else (r.version.format if r else None)
        found = []
        for path in self._files():
            name = self._name(path)
            if name in filed and filed[name] is None:
                continue
            if (record := self._source(path, filed.get(name))) is not None:
                found.append((path, record))
        return found

    def _source(self, path: Path, fmt: Format | None = None) -> Record | None:
        """A file as a source, in fmt or the format its suffix names: its record, recomputed only when the file
        changes; None if Bond can't read it."""
        fmt = fmt or from_suffix(path.suffix)
        if fmt is None:
            return None
        try:
            stat = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        seen = self._hashed.get(path)
        if seen is None or seen[0] != (stat.st_mtime_ns, stat.st_size):
            data = _read(path)
            if data is None:
                return None
            seen = ((stat.st_mtime_ns, stat.st_size), source_record(data, fmt, _mtime(path)))
            self._hashed[path] = seen
        return seen[1]

    def _note_cited(self, version: VersionId) -> None:
        """Note a cited version: its manifest, if it is a source (its manifest follows from its bytes and format), and
        its place in the history of the document holding it, so an edit to that document later shows it superseded.
        A version in a linked workspace is that workspace's own."""
        record = self.record(version)
        if record is None:
            return
        path = self.meta / "manifests" / f"{version}.json"
        if not path.is_file() and (data := self.blob(record.version.content_hash)) is not None:
            _create(path, manifest(source_version(data, record.version.format)))
        entries = self._entries()
        for doc in self.documents():
            entry = entries.get(doc.name)
            if doc.head == version and (entry is None or entry.history[-1].version != version):
                self._save(_Entry(doc.name, entry.created_at if entry else doc.created_at,
                                  entry.title if entry else None, self._history(doc)))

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


def _mtime(path: Path) -> str:
    """When a file was last written, as Bond records times: when the folder kept what it holds."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="microseconds")


def _is_id(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _doc_id(name: str) -> DocumentId:
    return DocumentId("doc_" + hash_bytes(name.encode())[:32])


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
