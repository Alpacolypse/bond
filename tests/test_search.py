import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Citation,
    CitationKind,
    ContentRef,
    Format,
    JsonLocator,
    SourceChainStatus,
    TextLocator,
    WholeVersionLocator,
    inspection,
)
from bond.normalize import normalize
from bond.search_types import KeysContext, LineContext


async def test_fixture_phrases_are_found_with_raw_locators(bond, case):
    for phrase in [
        "progressive ceiling leak in the bathroom",  # hyphenated across lines
        "No significant damage to other rooms.",  # ligature in the OCR text
        '"no response."',  # curly quotes in the OCR text
        "no exposed wiring",  # line break in the OCR text
        "6 weeks of written notice",  # in the policy
    ]:
        hits = await bond.search_text(phrase)
        assert hits, phrase
        for h in hits:
            text = await bond.read_text(h.content_ref)
            assert normalize(text).text == normalize(phrase).text


async def test_hit_details(bond, case):
    [hit] = [h for h in await bond.search_text("Habitability defect, water intrusion") if h.kinds == {CitationKind.TRANSCRIPTION}]
    assert hit.content_ref.version_id == case["fax"]
    assert hit.content_ref == await inspection.locate_pointer(bond, case["fax"], "/result/chunks/1/blocks/6/content", (12, 48))
    assert hit.document_names == ["fax_case_001.reducto"]
    assert hit.context == KeysContext(("result", "chunks", "1", "blocks", "6"))
    assert hit.kinds == {CitationKind.TRANSCRIPTION}

    [hit] = await bond.search_text("Worsening conditions or a serious threat to health or safety")
    assert hit.kinds == {CitationKind.SOURCE}
    assert isinstance(hit.context, LineContext) and hit.context.headings == (
        "Northwind Legal Aid: Intake Policy IP-112", "Repair and Deduct Cases", "Criteria",
    )


async def test_ambiguous_phrases_return_every_match(bond, case):
    hits = await bond.search_text("written notice", within=ContentRef(case["policy"], WholeVersionLocator()))
    assert len(hits) == 2
    assert len({h.content_ref.locator for h in hits}) == 2


async def test_hits_carry_the_kinds_covering_them(bond, case):
    # Nothing is hidden: the block's text is transcribed, its chunk-level copies are unsourced.
    hits = await bond.search_text("Water leaking through")
    by_kinds = {h.kinds: h for h in hits}
    assert set(by_kinds) == {frozenset({CitationKind.TRANSCRIPTION}), frozenset({CitationKind.UNSOURCED})}
    assert "/blocks/" in await inspection.pointer(bond, by_kinds[frozenset({CitationKind.TRANSCRIPTION})].content_ref)
    assert all(["/blocks/" not in await inspection.pointer(bond, h.content_ref) for h in hits if h.kinds == {CitationKind.UNSOURCED}])
    [job] = await bond.search_text("synthetic-0001")
    assert job.kinds == {CitationKind.UNSOURCED}
    # Vendor scores are cited by an assessment resting on the transcribed text.
    hits = await bond.search_text("high", within=ContentRef(case["fax"], WholeVersionLocator()))
    assert hits and all([(await inspection.pointer(bond, h.content_ref)).endswith("/confidence") and h.kinds == {CitationKind.ASSESSMENT}
                        for h in hits])


async def test_check_support_separates_supported_hits(bond, case):
    # Search returns every match; check_support says which rest on declared sources.
    hits = await bond.search_text("Water leaking through")
    supported = [h for h in hits if (await bond.check_source_chains(h.content_ref)).status is SourceChainStatus.COMPLETE]
    assert [h.kinds for h in supported] == [{CitationKind.TRANSCRIPTION}]
    [job] = await bond.search_text("synthetic-0001")
    assert (await bond.check_source_chains(job.content_ref)).status is SourceChainStatus.INCOMPLETE  # job metadata: unsourced
    assert len(await bond.search_text("Water leaking through", max_results=1)) == 1


async def test_uncited_text_is_found_and_marked(bond, case):
    first = "Water leaking through the bathroom ceiling for 8 weeks."
    content = f"# Draft heading\n\n{first}\n\nLandlord ignored every notice.\n"
    start = content.index(first)
    [support] = [h.content_ref for h in await bond.search_text(first) if h.kinds == {CitationKind.TRANSCRIPTION}]
    result = await bond.write_version(content.encode(), [
        Citation(CitationKind.QUOTE, TextLocator(start, start + len(first)), [support]),
    ], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="draft")
    [gap] = await bond.search_text("ignored every notice", within=ContentRef(result, WholeVersionLocator()))
    assert gap.kinds == frozenset()
    [heading] = await bond.search_text("Draft heading", within=ContentRef(result, WholeVersionLocator()))
    assert heading.kinds == frozenset()


async def test_within_pins_a_phrase_inside_a_value(bond, case):
    block = await inspection.locate_pointer(bond, case["fax"], "/result/chunks/1/blocks/3/content")
    [hit] = await bond.search_text("written notice", within=block)
    assert isinstance(hit.content_ref.locator, JsonLocator)
    assert await inspection.pointer(bond, hit.content_ref) == "/result/chunks/1/blocks/3/content"
    assert await bond.search_text("written notice", within=await inspection.locate_pointer(bond, case["fax"], "/result/chunks/1/blocks/1/content")) == []

    whole = await bond.search_text("written notice", within=ContentRef(case["policy"], WholeVersionLocator()))
    first = whole[0].content_ref.locator
    assert isinstance(first, TextLocator)
    within = ContentRef(case["policy"], TextLocator(first.start - 5, first.end + 5))
    assert [h.content_ref for h in await bond.search_text("written notice", within=within)] == [whole[0].content_ref]


async def test_limit(bond, case):
    assert len(await bond.search_text("leak", max_results=2)) == 2
    with pytest.raises(ValueError, match="limit must be at least 1"):
        await bond.search_text("leak", max_results=0)


async def test_search_takes_names_or_a_reference_not_both(bond, case):
    with pytest.raises(ValueError, match="names or within, not both"):
        await bond.search_text("pain", document_names=["policy_ip112"], within=ContentRef(case["fax"], WholeVersionLocator()))
