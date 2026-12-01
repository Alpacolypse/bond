"""A folder as a host: the files are the documents, and Bond keeps only provenance beside them.

The folder is the customer's: people put files in it and read what agents wrote there with whatever tools they
like (an editor, a synced drive, git). Bond adds a .bond directory and nothing else:

    <root>/<path>                     the documents, named by their paths ("policies/ip112.md")
    <root>/.bond/workspace.json       the workspace's id, made once
    <root>/.bond/written/<h>.json     per file Bond wrote: its path, and the ref of the version Bond wrote there
    <root>/.bond/manifests/<ref>.json per version Bond wrote: its manifest (docs/hosts.md)
    <root>/.bond/names.json           by path: a title for people (retitle), and the format of a source added
                                      under a name whose suffix doesn't say it (add)

Refs are content addresses: a source's is the sha256 of its bytes, and a version Bond wrote is the sha256 of its
manifest (Output.digest), which commits to its bytes and everything it cites. So a ref never changes what it names.

Bond keeps no copy of any document: the folder's files are the only bytes there are. Removing a file takes it out of
what agents can read. A file people put there is a source if Bond reads its suffix (.md, .json, .csv, .tsv, .srg,
.pdf). A folder keeps no old versions, so content whose file was changed or removed can no longer be read: what
cites it is reported unverifiable, never quietly trusted.

The folder does its own filing: a write names the file it goes in, and the folder refuses one that would overwrite
a file the writer didn't start from (document_exists, stale_base). A document Bond wrote (an output, a
transcription) is never taken for a source: if a person edits its file, the version Bond wrote can't be read any
more, and drift() names it, until the next write to it.

Writers coordinate through a lock file in .bond, which makes put's check of what a path holds safe across
processes on one machine.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .api import Bond, Links
from .formats import from_suffix
from .host import Blob
from .ids import hash_bytes
from .manifest import Output, from_manifest, now
from .models import BondError, Document, Format, Issue, IssueCode, VersionId, Workspace, WriteError

META = ".bond"
LOCK_TIMEOUT = 10.0  # seconds put waits for another writer's lock before giving up


class Folder:
    """A folder of files as one workspace, read and written in place: a Corpus, to which people add sources."""

    def __init__(self, root: str | os.PathLike[str], name: str | None = None):
        """The folder at root (it must exist), as the workspace called name (by default, the folder's name)."""
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise BondError(f"{self.root} is not a folder")
        self.meta = self.root / META
        for part in ("written", "manifests"):
            (self.meta / part).mkdir(parents=True, exist_ok=True)
        self.workspace = self._workspace(name or self.root.name)
        self._hashes: dict[Path, tuple[tuple[int, int], str]] = {}  # file -> (mtime and size, its bytes' sha256)
        self._records: dict[str, tuple[str, Format]] = {}  # ref -> (content hash, format): manifests never change

    def bond(self, links: Links = ()) -> Bond:
        """The engine on this folder: it reads the folder's files and keeps its writes here."""
        return Bond(self, self.workspace, links=links)

    def _workspace(self, name: str) -> Workspace:
        path = self.meta / "workspace.json"
        try:
            with open(path, "x", encoding="utf-8") as f:  # made once; another process making it first wins
                json.dump({"id": "ws_" + uuid.uuid4().hex, "created_at": now()}, f)
        except FileExistsError:
            pass
        obj = json.loads(path.read_text(encoding="utf-8"))
        return Workspace(obj["id"], name, obj["created_at"])

    # --- the Corpus ---

    async def catalog(self) -> Sequence[Document]:
        return self._documents()

    def _documents(self) -> list[Document]:
        """Every file that is a document: one Bond wrote, as the version Bond wrote there (whatever the file holds
        now); any other, a source, as its bytes now."""
        written, names = self._written(), self._names()
        docs = []
        for path in self._files():
            name = self._name(path)
            title = names.get(name, {}).get("title")
            if (ref := written.get(name)) is not None:  # Bond wrote it: never a source
                if (fmt := self._format(ref)) is not None:
                    docs.append(Document(name, ref, fmt, title))
                continue
            fmt, sha = self._source_format(name, path, names), self._hash(path)
            if fmt is not None and sha is not None:
                docs.append(Document(name, VersionId(sha), fmt, title))
        return docs

    def _source_format(self, name: str, path: Path, names: dict[str, dict[str, str]]) -> Format | None:
        """The format a source file is read in: the one it was added in, else the one its suffix says."""
        added = names.get(name, {}).get("format")
        return Format(added) if added is not None else from_suffix(path.suffix)

    def retitle(self, name: str, title: str | None) -> None:
        """Give the file name a title for people to read it by (None: no title). Changes no version or provenance."""
        if title is not None and not title.strip():
            raise ValueError("a title must be a non-empty string, or None")
        with self._lock():
            self._name_meta(name, "title", title)

    def _names(self) -> dict[str, dict[str, str]]:
        path = self.meta / "names.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def _name_meta(self, name: str, key: str, value: str | None) -> None:
        """Set (or with None, clear) one thing the folder notes of a path. The caller holds the lock."""
        names = self._names()
        entry = names.setdefault(name, {})
        if value is None:
            entry.pop(key, None)
        else:
            entry[key] = value
        if not entry:
            names.pop(name)
        _write(self.meta / "names.json", json.dumps(names, sort_keys=True).encode())

    async def read(self, refs: Sequence[VersionId]) -> Mapping[VersionId, Blob]:
        listed: dict[VersionId, Format] | None = None
        wanted: dict[str, list[tuple[VersionId, Format]]] = {}  # content hash -> the refs that name it
        for ref in refs:
            if (written := self._record(ref)) is not None:
                wanted.setdefault(written[0], []).append((ref, written[1]))
                continue
            if listed is None:  # a source is read in the format it is listed in
                listed = {d.ref: d.format for d in self._documents()}
            if ref in listed:  # a source no file holds now is gone: a folder keeps no old bytes
                wanted.setdefault(ref, []).append((ref, listed[ref]))
        found: dict[VersionId, Blob] = {}
        for path in self._files():
            if not wanted:
                break
            if (sha := self._hash(path)) not in wanted or (data := _read(path)) is None or hash_bytes(data) != sha:
                continue
            for ref, fmt in wanted.pop(sha):
                found[ref] = Blob(data, fmt)
        return found

    async def records(self, refs: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {v: body for v in refs if (body := self._manifest(v)) is not None}

    async def put(self, output: Output) -> VersionId:
        """Keep a version in the folder: its manifest, then which file it is in, then the file. The file is
        output.name; the folder refuses (WriteError) a name that isn't a path in it, and a write that would replace
        a file other than the version it says it replaces (stale_base), or replace one without saying so
        (document_exists)."""
        if output.name is None:
            raise WriteError([Issue(IssueCode.INVALID_NAME, "a folder keeps each document in a file: name it")])
        name, ref = output.name, VersionId(output.digest)
        path = self._path(name)
        with self._lock():
            current = next((d.ref for d in self._documents() if d.name == name), None)
            if current == ref and _read(path) == output.data:  # kept already: a retry
                return ref
            if current is not None and output.replaces is None:
                raise WriteError([Issue(IssueCode.DOCUMENT_EXISTS, f"{name!r} already exists",
                                        hint="pass the version it holds as the one this replaces, or choose a new name")])
            if output.replaces is not None and current != output.replaces:
                now_holds = "no longer exists" if current is None else f"holds {current[:12]}… now"
                raise WriteError([Issue(IssueCode.STALE_BASE, f"{name!r} {now_holds}, not {output.replaces[:12]}…",
                                        hint="read it again, reconcile your changes with it, and write again")])
            _create(self.meta / "manifests" / f"{ref}.json", output.manifest)
            _write(self._entry(name), json.dumps({"name": name, "ref": ref}).encode())
            if _read(path) != output.data:
                _write(path, output.data)
            return ref

    async def add(self, name: str, data: bytes, format: Format, *, replace: bool = False) -> VersionId:
        """Put a file in the folder as a source, under name; raises BondError if a file has that name, unless
        replace, and WriteError for a name that isn't a path in the folder."""
        path = self._path(name)
        with self._lock():
            if path.exists() and not replace:
                raise BondError(f"{name!r} already exists")
            self._entry(name).unlink(missing_ok=True)  # a file a person puts there is a source, whoever wrote it
            self._name_meta(name, "format", None if from_suffix(path.suffix) is format else format.value)
            if _read(path) != data:
                _write(path, data)
        return VersionId(hash_bytes(data))

    def drift(self) -> list[str]:
        """Documents Bond wrote whose file a person changed since, by name. The version Bond wrote can't be read any
        more, so what rests on it is unverifiable until the next write to the document."""
        changed = []
        for name, ref in self._written().items():
            written, sha = self._record(ref), self._hash(self._file(name))
            if written is not None and sha is not None and sha != written[0]:
                changed.append(name)
        return sorted(changed)

    # --- the folder ---

    def _written(self) -> dict[str, VersionId]:
        """Each file Bond wrote, by path: the ref of the version it wrote there."""
        found = {}
        for path in (self.meta / "written").glob("*.json"):
            obj = json.loads(path.read_text(encoding="utf-8"))
            found[obj["name"]] = VersionId(obj["ref"])
        return found

    def _entry(self, name: str) -> Path:
        return self.meta / "written" / f"{hash_bytes(name.encode())}.json"

    def _manifest(self, ref: str) -> bytes | None:
        path = self.meta / "manifests" / f"{ref}.json"
        return path.read_bytes() if _is_hash(ref) and path.is_file() else None

    def _record(self, ref: str) -> tuple[str, Format] | None:
        """The content hash and format of a version Bond wrote here; None for any other ref."""
        if ref not in self._records:
            if (body := self._manifest(ref)) is None:
                return None
            version = from_manifest(body, VersionId(ref)).version
            self._records[ref] = (version.content_hash, version.format)
        return self._records[ref]

    def _format(self, ref: VersionId) -> Format | None:
        written = self._record(ref)
        return None if written is None else written[1]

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
