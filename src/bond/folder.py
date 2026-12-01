"""A folder as a host: the files are the documents, and Bond keeps only provenance beside them.

The folder is the customer's: people put files in it and read what agents wrote there with whatever tools they
like (an editor, a synced drive, git). Bond adds a .bond directory and nothing else:

    <root>/<path>                     the documents, named by their paths ("policies/ip112.md")
    <root>/.bond/workspace.json       the workspace's id, made once
    <root>/.bond/manifests/<ref>.json per version Bond wrote: its manifest (docs/hosts.md)
    <root>/.bond/names.json           by path: the ref of the version Bond wrote there, a title for people
                                      (retitle), and the format of a source whose suffix doesn't say it

Refs are content addresses: a source's is the sha256 of its bytes, and a version Bond wrote is the sha256 of its
manifest (PreparedVersion.digest), which commits to its bytes and everything it cites. So a ref never changes what it names.

Bond keeps no copy of any document: the folder's files are the only bytes there are. Removing a file takes it out of
what agents can read. A file people put there is a source if Bond reads its suffix (.md, .json, .csv, .tsv, .srg,
.pdf). A folder keeps no old versions, so content whose file was changed or removed can no longer be read: what
cites it is reported unverifiable, never quietly trusted.

The folder does its own filing: a write names the file it goes in, and the folder refuses one that would replace a
file other than the version the writer started from (stale_base), or replace one without saying so (name_taken). A
file Bond wrote is never taken for a source: if a person edits it, the version Bond wrote can't be read any more,
and drift() names it, until the next write to it. Writers coordinate through a lock file in .bond, so put's check of
what a path holds is safe across processes on one machine.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .backend import VersionContent
from .engine import Bond, ReadableWorkspaces
from .formats import from_suffix
from .ids import hash_bytes
from .manifest import from_manifest
from .models import (
    BondError,
    DocumentEntry,
    Format,
    Issue,
    IssueCode,
    PreparedVersion,
    VersionId,
    WorkspaceInfo,
    WriteError,
)
from .timestamps import now

META = ".bond"
LOCK_TIMEOUT = 10.0  # seconds a write waits for another writer's lock before giving up

_Names = dict[str, dict[str, str]]  # path -> what the folder notes of it: "ref", "title", "format"


class FolderBackend:
    """A folder of files as one workspace, read and written in place: a WorkspaceBackend, to which people add sources."""

    def __init__(self, root: str | os.PathLike[str], name: str | None = None):
        """The folder at root (it must exist), as the workspace called name (by default, the folder's name)."""
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise BondError(f"{self.root} is not a folder")
        self.meta = self.root / META
        (self.meta / "manifests").mkdir(parents=True, exist_ok=True)
        self.workspace = self._workspace(name or self.root.name)
        self._hashes: dict[Path, tuple[tuple[int, int], str]] = {}  # file -> (mtime and size, its bytes' sha256)
        self._records: dict[str, tuple[str, Format]] = {}  # ref -> (content hash, format): manifests never change

    def open_workspace(self, readable_workspaces: ReadableWorkspaces = ()) -> Bond:
        """The engine on this folder: it reads the folder's files and keeps its writes here."""
        return Bond(self, self.workspace, readable_workspaces=readable_workspaces)

    def _workspace(self, name: str) -> WorkspaceInfo:
        path = self.meta / "workspace.json"
        try:
            with open(path, "x", encoding="utf-8") as f:  # made once; another process making it first wins
                json.dump({"id": "ws_" + uuid.uuid4().hex, "created_at": now()}, f)
        except FileExistsError:
            pass
        obj = json.loads(path.read_text(encoding="utf-8"))
        return WorkspaceInfo(obj["id"], name, obj["created_at"])

    # --- the Corpus ---

    async def list_documents(self) -> Sequence[DocumentEntry]:
        return self._listing()

    def _listing(self) -> list[DocumentEntry]:
        """Every file that is a document: one Bond wrote, as the version Bond wrote there (whatever the file holds
        now); any other, a source, as its bytes now, in the format it was added in or its suffix says."""
        names, found = self._names(), []
        for path in self._files():
            name = self._name(path)
            noted = names.get(name, {})
            if "ref" in noted:  # Bond wrote it: never a source
                ref, written = VersionId(noted["ref"]), self._record(noted["ref"])
                fmt = None if written is None else written[1]
            else:
                sha = self._hash(path)
                ref = VersionId(sha) if sha is not None else None
                fmt = Format(noted["format"]) if "format" in noted else from_suffix(path.suffix)
            if ref is not None and fmt is not None:
                found.append(DocumentEntry(name, ref, fmt, noted.get("title")))
        return found

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        listed: dict[VersionId, Format] | None = None
        wanted: dict[str, list[tuple[VersionId, Format]]] = {}  # content hash -> the refs that name it
        for ref in version_ids:
            if (written := self._record(ref)) is not None:
                wanted.setdefault(written[0], []).append((ref, written[1]))
                continue
            if listed is None:  # a source is read in the format it is listed in
                listed = {d.version_id: d.format for d in self._listing()}
            if ref in listed:  # a source no file holds now is gone: a folder keeps no old bytes
                wanted.setdefault(ref, []).append((ref, listed[ref]))
        found: dict[VersionId, VersionContent] = {}
        for path in self._files():
            if not wanted:
                break
            if (sha := self._hash(path)) not in wanted or (data := _read(path)) is None or hash_bytes(data) != sha:
                continue
            for ref, fmt in wanted.pop(sha):
                found[ref] = VersionContent(data, fmt)
        return found

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {v: body for v in version_ids if (body := self._manifest(v)) is not None}

    async def validate_write(self, prepared_version: PreparedVersion) -> Sequence[Issue]:
        """Why the folder wouldn't put output where it asks to go (bond.backend.WriteValidator): a name that isn't a path in the
        folder, or one that would replace a file other than the version it says it replaces (stale_base), or replace
        one without saying so (name_taken)."""
        return self._placement(prepared_version)

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        """Keep a version in the file output.document_name: its manifest, then the note of what the file holds, then the file.
        Refuses (WriteError) whatever check would find, checked again under the lock."""
        with self._lock():
            if issues := self._placement(prepared_version):
                raise WriteError(issues)
            name, ref = prepared_version.document_name, VersionId(prepared_version.manifest_hash)
            assert name is not None  # placement refuses a nameless output
            path = self._file(name)
            if (next((d.version_id for d in self._listing() if d.name == name), None) == ref
                    and _read(path) == prepared_version.data):  # kept already: a retry
                return ref
            _create(self.meta / "manifests" / f"{ref}.json", prepared_version.manifest)
            self._note(name, ref=ref, format=None)
            if _read(path) != prepared_version.data:
                _write(path, prepared_version.data)
            return ref

    async def add_source(self, name: str, data: bytes, format: Format, *, replace: bool = False) -> VersionId:
        """Put a file in the folder as a source, under name; raises BondError if a file has that name, unless
        replace, and WriteError for a name that isn't a path in the folder."""
        path = self._path(name)
        with self._lock():
            if path.exists() and not replace:
                raise BondError(f"{name!r} already exists")
            # A file a person puts there is a source, whoever wrote it before.
            self._note(name, ref=None, format=None if from_suffix(path.suffix) is format else format.value)
            if _read(path) != data:
                _write(path, data)
        return VersionId(hash_bytes(data))

    def retitle(self, name: str, title: str | None) -> None:
        """Give the file name a title for people to read it by (None: no title). Changes no version or provenance."""
        if title is not None and not title.strip():
            raise ValueError("a title must be a non-empty string, or None")
        with self._lock():
            self._note(name, title=title)

    def drift(self) -> list[str]:
        """Files Bond wrote that a person changed since, by name. The version Bond wrote can't be read any more, so
        what rests on it is unverifiable until the next write to the file."""
        changed = []
        for name, noted in self._names().items():
            if "ref" not in noted:
                continue
            written, sha = self._record(noted["ref"]), self._hash(self._file(name))
            if written is not None and sha is not None and sha != written[0]:
                changed.append(name)
        return sorted(changed)

    # --- the folder ---

    def _placement(self, output: PreparedVersion) -> list[Issue]:
        """Why output can't go in the file it names, as the folder stands now."""
        if output.document_name is None:
            return [Issue(IssueCode.INVALID_NAME, "a folder keeps each document in a file: name it")]
        try:
            self._path(output.document_name)
        except WriteError as e:
            return list(e.issues)
        name, ref = output.document_name, VersionId(output.manifest_hash)
        current = next((d.version_id for d in self._listing() if d.name == name), None)
        if current == ref:  # kept already, or the same again: a retry
            return []
        if current is not None and output.base_version_id is None:
            return [Issue(IssueCode.NAME_TAKEN, f"{name!r} already exists",
                          hint="pass the version it holds as the one this replaces, or choose a new name")]
        if output.base_version_id is not None and current != output.base_version_id:
            now_holds = "no longer exists" if current is None else f"holds {current[:12]}… now"
            return [Issue(IssueCode.STALE_BASE, f"{name!r} {now_holds}, not {output.base_version_id[:12]}…",
                          hint="read it again, reconcile your changes with it, and write again")]
        return []

    def _names(self) -> _Names:
        path = self.meta / "names.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def _note(self, name: str, **values: str | None) -> None:
        """Set (or with None, clear) what the folder notes of a path. The caller holds the lock."""
        names = self._names()
        noted = names.setdefault(name, {})
        for key, value in values.items():
            if value is None:
                noted.pop(key, None)
            else:
                noted[key] = value
        if not noted:
            names.pop(name)
        _write(self.meta / "names.json", json.dumps(names, sort_keys=True).encode())

    def _manifest(self, ref: str) -> bytes | None:
        path = self.meta / "manifests" / f"{ref}.json"
        return path.read_bytes() if _is_hash(ref) and path.is_file() else None

    def _record(self, ref: str) -> tuple[str, Format] | None:
        """The content hash and format of a version Bond wrote here; None for any other ref."""
        if ref not in self._records:
            if (body := self._manifest(ref)) is None:
                return None
            version = from_manifest(body, VersionId(ref)).version_info
            self._records[ref] = (version.content_hash, version.format)
        return self._records[ref]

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
            except PermissionError:
                # Windows can deny creation while the previous lock is still pending deletion.
                # Retry within the same deadline; persistent permission failures retain their error.
                if sys.platform != "win32" or time.monotonic() > deadline:
                    raise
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
