"""Staleness: what is newer than the evidence a hit, a trace or a write names, told and never enforced; and
transcriptions, found by what they cite."""

from __future__ import annotations

import pytest

from bond import (
    Citation,
    CitationKind,
    Format,
    IssueCode,
    Ref,
    TextLocator,
    VersionLocator,
)
from bond.authoring import AGENT_POLICY, Tools
from conftest import FIXTURES, Versioned, planned_issues, transcribe, written

NOTE = "Six weeks of written notice."


def span(text: str, phrase: str) -> TextLocator:
    start = text.index(phrase)
    return TextLocator(start, start + len(phrase))


@pytest.fixture
def bond():
    """Freshness is about superseded versions, so these run on a host that keeps them (a folder doesn't)."""
    return Versioned().bond()


async def test_a_version_held_as_a_head_somewhere_isnt_superseded(bond):
    """Newer is relative to a document: a version some document still holds as its head draws no warning."""
    v = (await bond.ingest("a", NOTE.encode(), format=Format.MARKDOWN)).version
    await bond.ingest("b", NOTE.encode(), format=Format.MARKDOWN)
    await bond.ingest("b", b"Moved on.", format=Format.MARKDOWN, base=v)
    [hit] = await bond.search("Six weeks", documents=["a"])
    assert hit.newer == {"b": (await bond.document("b")).head}
    cite = [Citation(CitationKind.QUOTE, TextLocator(0, 9), [hit.ref])]
    assert (await bond.write_document("summary", "Six weeks", cite, format=Format.MARKDOWN)).warnings == ()


async def test_a_linked_version_is_newer_or_not_in_the_workspace_that_holds_it(bond):
    policies = Versioned("policies").bond()
    v1 = (await policies.ingest("policy", NOTE.encode(), format=Format.MARKDOWN)).version
    bond.set_links([policies])
    cite = [Citation(CitationKind.QUOTE, TextLocator(0, 9), [Ref(v1, span(NOTE, "Six weeks"))])]
    v2 = (await policies.ingest("policy", b"Eight weeks of rest.", format=Format.MARKDOWN, base=v1)).version
    [warning] = (await bond.write_document("summary", "Six weeks", cite, format=Format.MARKDOWN)).warnings
    assert warning.code is IssueCode.CITES_SUPERSEDED and f"'policy' has moved past it to {v2[:12]}" in warning.message


async def test_search_within_an_older_version_names_what_is_newer(bond):
    v1 = (await bond.ingest("notes", NOTE.encode(), format=Format.MARKDOWN)).version
    v2 = (await bond.ingest("notes", b"Six weeks of silence.", format=Format.MARKDOWN, base=v1)).version
    [old] = await bond.search("Six weeks", within=Ref(v1, VersionLocator()))
    [new] = await bond.search("Six weeks", documents=["notes"])
    assert old.newer == {"notes": v2} and new.newer == {}


async def test_a_trace_names_what_is_newer_for_each_node(bond):
    v1 = (await bond.ingest("src", NOTE.encode(), format=Format.MARKDOWN)).version
    [hit] = await bond.search("Six weeks", documents=["src"])
    summary = (await bond.write_document("summary", "Six weeks", [Citation(CitationKind.QUOTE, TextLocator(0, 9), [hit.ref])],
                                  format=Format.MARKDOWN)).version
    v2 = (await bond.ingest("src", b"Revised.", format=Format.MARKDOWN, base=v1)).version
    trace = await bond.trace(Ref(summary, VersionLocator()))
    assert trace.newer == {v1: {"src": v2}}


async def test_citing_a_superseded_version_warns_and_is_never_refused(bond):
    v1 = (await bond.ingest("src", NOTE.encode(), format=Format.MARKDOWN)).version
    [hit] = await bond.search("Six weeks", documents=["src"])
    await bond.ingest("src", b"Six weeks of written notice, then a repair.", format=Format.MARKDOWN, base=v1)
    cite = [Citation(CitationKind.QUOTE, TextLocator(0, 9), [hit.ref])]
    result = await bond.write_document("summary", "Six weeks", cite, format=Format.MARKDOWN)
    [warning] = result.warnings
    assert warning.code is IssueCode.CITES_SUPERSEDED and "'src' has moved past it" in warning.message
    assert (warning.citation_index, warning.support_index) == (0, 0)
    assert await planned_issues(bond, "again", "Six weeks", cite, format=Format.MARKDOWN) == []  # a warning, not an issue
    assert await bond.verify(result.version) == []  # the citation is exactly as true as when it was written


async def test_an_agent_is_told_what_is_newer_and_warned_when_it_cites_older(bond):
    tools = Tools(bond, AGENT_POLICY)
    v1 = (await bond.ingest("src", NOTE.encode(), format=Format.MARKDOWN)).version
    [hit] = await tools.search("Six weeks", document="src")
    v2 = (await bond.ingest("src", b"Notes: Six weeks of written notice.", format=Format.MARKDOWN, base=v1)).version
    [old] = await tools.search("Six weeks", within=hit.handle)
    assert list(old.newer) == ["src"] and old.newer["src"] == v2[:12]
    out = written(await tools.write("summary.md", f'<bond:cite kind="quote" from="{hit.handle}">Six weeks</bond:cite>\n'))
    [warning] = out.warnings
    assert warning.startswith(hit.handle) and "'src' is at " in warning and old.newer["src"] in warning
    [chain_node] = [g for g in (await tools.trace(out.base)).spans if g.handle == hit.handle]
    assert list(chain_node.newer) == ["src"]


# --- transcriptions ------------------------------------------------------------------------------


async def test_transcriptions_are_found_by_what_they_cite(bond):
    pdf = (await bond.ingest("fax", (FIXTURES / "fax_case_001.pdf").read_bytes(), format=Format.PDF)).version
    t = (await transcribe(bond, "fax")).version
    [found] = await bond.transcriptions_of(pdf)
    assert (found.version, found.documents) == (t, ["fax.pypdf"])


async def test_reading_a_pdf_whose_transcriptions_are_of_an_earlier_version_says_so(bond):
    from bond.authoring import ToolError

    v1 = (await bond.ingest("fax", (FIXTURES / "fax_case_001.pdf").read_bytes(), format=Format.PDF)).version
    await transcribe(bond, "fax")
    v2 = (await bond.ingest("fax", (FIXTURES / "fax_case_002.pdf").read_bytes(), format=Format.PDF, base=v1)).version
    assert await bond.transcriptions_of(v2) == []
    with pytest.raises(ToolError, match=r"transcribe an earlier version of it.*'fax\.pypdf'"):
        await Tools(bond).read("fax")


async def test_a_transcription_cites_the_version_its_producer_read_though_the_source_moved_meanwhile(bond):
    from bond.importers import text_layer

    v1 = (await bond.ingest("fax", (FIXTURES / "fax_case_001.pdf").read_bytes(), format=Format.PDF)).version
    output, cited = text_layer.transcribe(await bond.blob(v1), v1)  # the producer reads v1
    await bond.ingest("fax", (FIXTURES / "fax_case_002.pdf").read_bytes(), format=Format.PDF, base=v1)  # meanwhile
    t = (await bond.write_document("fax.pypdf", output, cited, format=Format.JSON)).version
    assert {s.version for c in await bond.citations(t) for s in c.supports} == {v1}
    assert [x.version for x in await bond.transcriptions_of(v1)] == [t]


async def test_reading_a_pdf_names_only_documents_whose_head_transcribes_it(bond):
    from bond.authoring import ToolError

    pdf1 = (FIXTURES / "fax_case_001.pdf").read_bytes()
    v1 = (await bond.ingest("fax", pdf1, format=Format.PDF)).version
    await transcribe(bond, "fax")
    v2 = (await bond.ingest("fax", (FIXTURES / "fax_case_002.pdf").read_bytes(), format=Format.PDF, base=v1)).version
    await transcribe(bond, "fax")  # fax.pypdf now transcribes v2
    await bond.ingest("fax", pdf1, format=Format.PDF, base=v2)  # and the fax goes back to v1
    [t] = await bond.transcriptions_of(v1)
    assert t.documents == ["fax.pypdf"] and t.current == []
    with pytest.raises(ToolError, match="no document transcribes its current version"):
        await Tools(bond).read("fax")
