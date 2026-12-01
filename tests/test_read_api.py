import pytest

from bond import (
    CitationKind,
    ContentRef,
    Format,
    JsonLocator,
    PdfLocator,
    TextLocator,
    WholeVersionLocator,
    engine,
    inspection,
)
from case_001 import SUMMARY, build_citations, claim_locator
from conftest import folder


@pytest.fixture
async def summary(bond, case) -> str:
    return (await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    ))


async def test_all_versions_and_blob(bond, case, summary):
    assert [v.id for v in await inspection.versions(bond)] == [case["pdf"], case["fax"], case["policy"], summary]
    assert await bond.read_bytes(summary) == SUMMARY.encode()
    assert (await bond.read_bytes(case["pdf"])).startswith(b"%PDF-")


async def test_claim_units(bond, case, summary):
    units = await inspection.claim_units(bond, summary)
    assert len(units) == 13 and all(u.version_id == summary for u in units)  # headings are claims too
    assert await bond.read_text(units[0]) == "Intake summary: Jordan Avery"
    assert await bond.read_text(units[1]) == (
        "Request: repair and deduct for a bathroom ceiling leak (HC 12.4), referred by Riverside Tenants Union.")
    assert await inspection.claim_units(bond, case["pdf"]) == []
    assert ContentRef(case["fax"], (await bond.list_citations(case["fax"]))[0].subject) in await inspection.claim_units(bond, case["fax"])


async def test_citations_are_listed_in_reading_order(bond, case, summary):
    starts = [c.subject.start for c in await bond.list_citations(summary)]
    assert starts == sorted(starts)
    # A JSON document's, in the order its values appear.
    pointers = [await inspection.pointer(bond, ContentRef(case["fax"], c.subject)) for c in await bond.list_citations(case["fax"])]
    blocks = [p for p in pointers if "/blocks/" in p and p.endswith("/content")]
    assert blocks[:3] == [f"/result/chunks/0/blocks/{i}/content" for i in range(3)]


async def test_cited_by_is_the_reverse_of_a_hop(bond, case, summary):
    item = claim_locator(SUMMARY, "No significant damage to other rooms.")
    trace = await bond.trace_provenance(ContentRef(summary, item))
    [edge] = trace.edges_at(trace.root)
    [hop] = edge.citation.evidence_refs
    # Who cites the fax value the summary quotes? The summary's quote, and the fax's own confidence in it.
    cited = await bond.find_citations_to(hop)
    assert [c.id for c in cited if c.version_id == summary] == [edge.citation.id]
    assert [c.kind for c in cited if c.version_id == case["fax"]] == [CitationKind.ASSESSMENT]

    everything = await bond.find_citations_to(ContentRef(case["fax"], WholeVersionLocator()))
    assert {c.version_id for c in everything} == {summary, case["fax"]}  # the fax's assessments cite itself
    pdf = await bond.find_citations_to(ContentRef(case["pdf"], WholeVersionLocator()))
    assert pdf and all(c.version_id == case["fax"] for c in pdf)
    # A region picks up only the citations of regions overlapping it.
    page2 = await bond.find_citations_to(ContentRef(case["pdf"], PdfLocator(1, (0, 0, 1, 1))))
    assert 0 < len(page2) < len(pdf)
    assert all(s.locator.page == 1 for c in page2 for s in c.evidence_refs)


async def test_cited_by_transcribed_text_finds_its_assessment(bond, case):
    citations = await bond.list_citations(case["fax"])
    transcription = next(c for c in citations if c.kind is CitationKind.TRANSCRIPTION)
    [assessment] = [c for c in await bond.find_citations_to(ContentRef(case["fax"], transcription.subject)) if c.version_id == case["fax"]]
    assert assessment.kind is CitationKind.ASSESSMENT
    with pytest.raises(ValueError, match=r"json path \[99\] does not exist in the document"):
        await bond.find_citations_to(ContentRef(case["fax"], JsonLocator((99,))))
    with pytest.raises(ValueError, match="text locator is not valid in a json document"):
        await bond.find_citations_to(ContentRef(case["fax"], TextLocator(0, 1)))


async def test_a_second_engine_on_the_same_folder_reads_every_version(bond, case, summary):
    reader = engine.Bond(folder(bond), bond.workspace)
    for v in (case["pdf"], case["fax"], summary, case["fax"]):
        assert await inspection.claim_units(reader, v) == await inspection.claim_units(bond, v)
