"""Adding files to a workspace as sources: what `bond add`, the app view and `bond view` share.

Adding is a person's act, never an agent's: no authoring tool calls this. Each file is copied into the
workspace's host, which must take sources (bond.host.AddsSources: a folder does), so the original can change or go
without changing Bond; where it was on disk isn't kept (a path can name a person). Every file is checked before any
is added (Bond reads its format, names don't collide, a taken name is only reused when asked), so a refusal adds none
of them.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath

from .api import Bond
from .formats import FORMATS, Format, from_suffix, parse, sniff
from .host import AddsSources
from .models import BondError, Issue, IssueCode, VersionId, WriteError
from .parsers import Malformed


def no_text_note(formats: Sequence[Format]) -> str | None:
    """What to know about adding sources in these formats: one with no text of its own (a PDF) can't be searched or
    cited until a document transcribes it."""
    unread = sorted({f.value for f in formats if not FORMATS[f].has_text})
    if not unread:
        return None
    return f"{' and '.join(unread).upper()} has no text of its own: it can't be searched or cited until a document " \
           "transcribes it."


@dataclass(frozen=True)
class NewSource:
    """A file to add: the document name it goes under, and its bytes."""

    name: str
    data: bytes


@dataclass(frozen=True)
class Added:
    """A file added, or not, because the document already held exactly those bytes."""

    document: str
    added: bool


@dataclass(frozen=True)
class AddResult:
    added: list[Added]
    note: str | None  # something the person should know about what they added (a PDF has no text yet)


def readable(name: str) -> Format:
    """The format a file name's suffix says Bond reads it as; raises BondError naming the suffixes Bond reads."""
    fmt = from_suffix(PurePath(name).suffix)
    if fmt is None:
        suffixes = ", ".join(sorted(x for spec in FORMATS.values() for x in spec.suffixes))
        raise BondError(f"Bond can't read {PurePath(name).name} (it reads {suffixes} files)")
    return fmt


async def add_sources(bond: Bond, files: Sequence[NewSource], update: bool = False) -> AddResult:
    """Add files to bond as sources, each under its name; all or none pass the checks first.

    A name already taken is refused unless update, which replaces what the host lists under it. A file the same
    as what the name holds now adds nothing (Added.added is False).
    """
    if not files:
        raise BondError("no files to add")
    corpus = bond.corpus
    if not isinstance(corpus, AddsSources):
        raise BondError(f"{bond.workspace.name!r} takes no sources through Bond: its host adds them its own way")
    names = [f.name for f in files]
    formats = [readable(n) for n in names]
    if len(set(names)) < len(names):
        raise BondError("two of these files would have the same name; add one under another name")
    if not update and (taken := [n for n in names if await bond.find(n)]):
        raise BondError(f"{bond.workspace.name!r} already has a document named {', '.join(map(repr, taken))}; add "
                        "it under another name, or as that document's next version")
    added = []
    for f, fmt in zip(files, formats, strict=True):
        _readable(f.data, fmt)
    for f, fmt in zip(files, formats, strict=True):
        existing = await bond.find(f.name)
        ref = await corpus.add(f.name, f.data, fmt, replace=existing is not None)
        added.append(Added(f.name, existing is None or existing.ref != ref))
    return AddResult(added, no_text_note(formats))


async def add(bond: Bond, name: str, source: bytes | str | os.PathLike[str], *, format: Format | None = None,
              replace: bool = False) -> VersionId:
    """Add one file to bond's host as a source named name, and return its ref: source is its bytes, or a path to read
    them from. The format comes from a path's suffix, or is sniffed from the bytes, if not given. For programs and
    scripts that set a workspace up; a person adds files with bond add or the app view (add_sources)."""
    corpus = bond.corpus
    if not isinstance(corpus, AddsSources):
        raise BondError(f"{bond.workspace.name!r} takes no sources through Bond: its host adds them its own way")
    if isinstance(source, bytes):
        data, fmt = source, format or sniff(source)
    else:
        path = Path(source)
        data = path.read_bytes()
        fmt = format or from_suffix(path.suffix) or sniff(data)
    _readable(data, fmt)
    ref = await corpus.add(name, data, fmt, replace=replace)
    bond._source.changed()
    return ref


def _readable(data: bytes, fmt: Format) -> None:
    """Refuse (WriteError: invalid_content) bytes Bond can't read in their format: a source must be read to be cited."""
    if isinstance(parsed := parse(fmt, data), Malformed):
        raise WriteError([Issue(IssueCode.INVALID_CONTENT, parsed.reason)])
