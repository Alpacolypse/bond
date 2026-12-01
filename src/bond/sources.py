"""Adding files to a workspace as sources: what `bond add-sources`, the app view and `bond view` share.

Adding is a person's act, never an agent's: no authoring tool calls this. Each file is copied into the
workspace's host, which must take sources (bond.backend.SourceWriter: a folder does), so the original can change or go
without changing Bond; where it was on disk isn't kept (a path can name a person). Every file is checked before any
is added (Bond reads its format, names don't collide, a taken name is only reused when asked), so a refusal adds none
of them.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath

from .backend import SourceWriter
from .engine import Bond
from .formats import FORMATS, Format, from_suffix, parse, sniff
from .models import BondError, Issue, IssueCode, VersionId, WriteError
from .parsers.base import Malformed


def no_text_note(formats: Sequence[Format]) -> str | None:
    """What to know about adding sources in these formats: one with no text of its own (a PDF) can't be searched or
    cited until a document transcribes it."""
    unread = sorted({f.value for f in formats if not FORMATS[f].supports_text_queries})
    if not unread:
        return None
    return f"Bond reads {' and '.join(unread).upper()} text through a transcription: add one before searching " \
           "or citing its text."


@dataclass(frozen=True)
class SourceFile:
    """A file to add: the name it goes under, and its bytes."""

    name: str
    data: bytes


@dataclass(frozen=True)
class SourceAddOutcome:
    """A file added, or not, because its name already held exactly those bytes."""

    name: str
    added: bool


@dataclass(frozen=True)
class AddSourcesResult:
    added: list[SourceAddOutcome]
    note: str | None  # something the person should know about what they added (a PDF has no text yet)


def readable(name: str) -> Format:
    """The format a file name's suffix says Bond reads it as; raises BondError naming the suffixes Bond reads."""
    fmt = from_suffix(PurePath(name).suffix)
    if fmt is None:
        suffixes = ", ".join(sorted(x for spec in FORMATS.values() for x in spec.suffixes))
        raise BondError(f"Bond can't read {PurePath(name).name} (it reads {suffixes} files)")
    return fmt


async def add_sources(bond: Bond, files: Sequence[SourceFile], update: bool = False) -> AddSourcesResult:
    """Add files to bond as sources, each under its name; all or none pass the checks first.

    A name already taken is refused unless update, which replaces what the host lists under it. A file the same
    as what the name holds now adds nothing (SourceAddOutcome.added is False).
    """
    if not files:
        raise BondError("no files to add")
    backend = bond.backend
    if not isinstance(backend, SourceWriter):
        raise BondError(f"{bond.workspace.name!r} takes no sources through Bond: its host adds them its own way")
    names = [f.name for f in files]
    formats = [readable(n) for n in names]
    if len(set(names)) < len(names):
        raise BondError("two of these files would have the same name; add one under another name")
    if not update and (taken := [n for n in names if await bond.find_document(n)]):
        raise BondError(f"{bond.workspace.name!r} already has a document named {', '.join(map(repr, taken))}; add "
                        "it under another name, or as that document's next version")
    added = []
    for f, fmt in zip(files, formats, strict=True):
        _readable(f.data, fmt)
    for f, fmt in zip(files, formats, strict=True):
        existing = await bond.find_document(f.name)
        ref = await backend.add_source(f.name, f.data, fmt, replace=existing is not None)
        added.append(SourceAddOutcome(f.name, existing is None or existing.version_id != ref))
    return AddSourcesResult(added, no_text_note(formats))


async def add_source(bond: Bond, name: str, source: bytes | str | os.PathLike[str], *, format: Format | None = None,
              replace: bool = False) -> VersionId:
    """Add one file to bond's host as a source named name, and return its ref: source is its bytes, or a path to read
    them from. The format comes from a path's suffix, or is sniffed from the bytes, if not given. For programs and
    scripts that set a workspace up; a person adds files with bond add-sources or the app view (add_sources)."""
    backend = bond.backend
    if not isinstance(backend, SourceWriter):
        raise BondError(f"{bond.workspace.name!r} takes no sources through Bond: its host adds them its own way")
    if isinstance(source, bytes):
        data, fmt = source, format or sniff(source)
    else:
        path = Path(source)
        data = path.read_bytes()
        fmt = format or from_suffix(path.suffix) or sniff(data)
    _readable(data, fmt)
    ref = await backend.add_source(name, data, fmt, replace=replace)
    bond._source.changed()
    return ref


def _readable(data: bytes, fmt: Format) -> None:
    """Refuse (WriteError: invalid_content) bytes Bond can't read in their format: a source must be read to be cited."""
    if isinstance(parsed := parse(fmt, data), Malformed):
        raise WriteError([Issue(IssueCode.INVALID_CONTENT, parsed.reason)])
