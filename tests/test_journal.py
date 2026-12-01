"""A host whose store is a log, on bond.journal: it replays its filings in log order, and a turn sees its own writes
before the log has them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from bond import Bond, Citation, CitationKind, Format, Ref, TextLocator, VersionId, VersionLocator, WriteError
from bond.authoring import Tools, Written
from bond.host import Document
from bond.ids import hash_bytes
from bond.journal import Filing, Journal
from bond.manifest import now
from bond.models import Content, Workspace
from bond.plans import WritePlan

WORKSPACE = Workspace("ws_" + "0" * 32, "case", now())


class Log:
    """An append-only log of filings and the bytes they name, as an event store keeps them."""

    def __init__(self, sources: Mapping[str, bytes] | None = None) -> None:
        sources = sources or {}
        self.blobs = {hash_bytes(data): data for data in sources.values()}
        self.sources = {name: Content(hash_bytes(data), Format.MARKDOWN) for name, data in sources.items()}
        self.filings: list[Filing] = []

    def turn(self) -> Turn:
        return Turn(self)


class Turn:
    """One turn's host: the log read once, plus what this turn files, which it appends to the log when done."""

    def __init__(self, log: Log) -> None:
        self.log, self.journal, self.filed = log, Journal(log.filings), list[Filing]()

    def bond(self) -> Bond:
        return Bond(self, WORKSPACE, keep=self.keep)

    def end(self) -> None:
        self.log.filings += self.filed

    async def names(self) -> list[str]:
        return [*self.log.sources, *self.journal.names()]

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        found = {n: Document(n, self.log.sources[n]) for n in names if n in self.log.sources}
        return {**found, **self.journal.documents(names)}

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        found = {c.id: c for c in self.log.sources.values() if c.id in ids}
        return {**found, **self.journal.contents(ids)}

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        return {h: self.log.blobs[h] for h in sha256s if h in self.log.blobs}

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return self.journal.manifests(versions)

    async def keep(self, plan: WritePlan) -> bool:
        if not self.journal.check(plan):
            return False
        if plan.new is not None:
            self.log.blobs[plan.new.content_hash] = plan.new.data
        filing = Filing.of(plan)
        self.filed.append(filing)
        return self.journal.file(filing)


def note(text: str) -> tuple[str, list[Citation]]:
    return text, [Citation(CitationKind.UNSOURCED, TextLocator(0, len(text.rstrip("\n"))), [])]


async def test_a_turn_sees_its_own_writes_and_the_next_turn_reads_them_from_the_log():
    log = Log({"policy.md": b"Six weeks of written notice.\n"})
    turn = log.turn()
    tools = Tools(turn.bond())
    [hit] = await tools.search("written notice")
    first = await tools.write("summary.md", f'<bond:cite kind="quote" from="{hit.handle}">{hit.text}</bond:cite>\n')
    assert isinstance(first, Written), first
    edited = await tools.write("summary.md", f'<bond:cite kind="paraphrase" from="{hit.handle}">Notice, in writing'
                                             "</bond:cite>\n", first.base)  # from the head this turn wrote
    assert isinstance(edited, Written), edited
    turn.end()

    again = log.turn().bond()
    doc = await again.document("summary.md")
    assert doc.versions is not None and len(doc.versions) == 1  # its history, replayed
    assert (await again.check_support(Ref(doc.head, VersionLocator()))).status.value == "supported"


async def test_of_two_turns_writing_from_one_head_the_log_keeps_the_first_and_counts_the_other_lost():
    log = Log()
    start = log.turn()
    text, cited = note("Draft.\n")
    base = (await start.bond().write_document("note.md", text, cited)).version
    start.end()

    one, two = log.turn(), log.turn()  # both read the log with note.md at base
    for turn, words in ((one, "One.\n"), (two, "Two.\n")):
        text, cited = note(words)
        await turn.bond().write_document("note.md", text, cited, base=base)  # each sees its base as the head
    one.end()
    two.end()

    replayed = Journal(log.filings)
    [doc] = replayed.documents(["note.md"]).values()
    assert doc.head.id == one.filed[0].content.id and replayed.lost["note.md"] == 1


async def test_a_plan_from_a_moved_base_is_refused_and_filing_the_head_again_changes_nothing():
    turn = Log().turn()
    bond = turn.bond()
    text, cited = note("A.\n")
    first = await bond.write_document("note.md", text, cited)
    text, cited = note("B.\n")
    await bond.write_document("note.md", text, cited, base=first.version)
    try:
        await bond.write_document("note.md", "C.\n", note("C.\n")[1], base=first.version)
    except WriteError as e:
        assert e.codes[0].value == "stale_base"
    else:
        raise AssertionError("a write from a moved base was kept")
    head = (await bond.document("note.md")).head
    assert not (await bond.write_document("note.md", "B.\n", note("B.\n")[1], base=head)).advanced
    assert len(turn.filed) == 2


async def test_a_retitle_keeps_the_head_and_its_history():
    turn = Log().turn()
    bond = turn.bond()
    text, cited = note("A.\n")
    await bond.write_document("note.md", text, cited, title="First")
    await bond.retitle("note.md", "Second")
    replayed = Journal(turn.filed)
    [doc] = replayed.documents(["note.md"]).values()
    assert doc.title == "Second" and doc.earlier == ()
