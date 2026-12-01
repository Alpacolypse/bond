import json

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    Format,
    JsonLocator,
    PdfLocator,
    SourceChainStatus,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    WriteError,
    inspection,
)
from bond import (
    IssueCode as E,
)
from bond.ids import citation_id
from case_001 import SUMMARY, build_citations, claim_locator
from conftest import ingest, local, planned_issues


async def write_summary(bond, case, content=SUMMARY, citations=None, base=None):
    citations = citations if citations is not None else await build_citations(bond, case)
    return await bond.write_version(content.encode(), citations, format=Format.MARKDOWN, base_version_id=base, document_name="summary_case_001")


async def supported(bond, phrase, **kwargs):
    """Search hits whose support reaches declared sources: an OCR parse also holds unsourced copies of its text."""
    return [h for h in await bond.search_text(phrase, **kwargs) if (await bond.check_source_chains(h.content_ref)).status is SourceChainStatus.COMPLETE]


def whole(version):
    return ContentRef(version, WholeVersionLocator())


async def gaps(bond, version):
    return list((await bond.get_citation_coverage(whole(version))).uncovered)


async def quote(bond, subject, version, phrase):
    [hit] = await supported(bond, phrase, within=whole(version))
    return Citation(CitationKind.QUOTE, subject, [hit.content_ref])


# --- the fixture summary -----------------------------------------------------


async def test_fixture_summary_is_written_and_read_back(bond, case):
    citations = await build_citations(bond, case)
    result = await write_summary(bond, case, citations=citations)

    assert await bond.read_text(whole(result)) == SUMMARY
    stored = {c.id: c for c in await bond.list_citations(result)}
    ids = [citation_id(c) for c in citations]
    assert sorted(stored) == sorted(ids)
    # Supports are a set too: they are stored in a canonical order.
    assert [(stored[i].kind, stored[i].subject, set(stored[i].evidence_refs)) for i in ids] == [
        (c.kind, c.subject, set(c.evidence_refs)) for c in citations
    ]
    assert await gaps(bond, result) == []
    assert [c.kind for c in await bond.list_citations(case["policy"])] == [CitationKind.SOURCE]


async def test_identical_rewrite_returns_existing_version(bond, case):
    first = await write_summary(bond, case)
    again = await write_summary(bond, case)
    assert again == first
    assert [d.name for d in await bond.list_documents()].count("summary_case_001") == 1


# --- broken copies fail with every error at once ------------------------------


async def test_broken_summary_reports_every_error_at_once(bond, case):
    content = SUMMARY.replace(
        "No significant damage to other rooms.",
        "No significant damage to other rooms.\n- Tenant reports no earlier repairs.",  # new, uncited claim
    )
    good = await build_citations(bond, case, content)
    broken = list(good)
    # 0: misquote -> QUOTE_MISMATCH
    i = next(i for i, c in enumerate(good) if c.subject == claim_locator(content, "Active drip from the bathroom ceiling light fixture."))
    [hit] = await supported(bond, "Black mold over 4 square feet of the wall", within=whole(case["fax"]))
    broken[i] = Citation(CitationKind.QUOTE, good[i].subject, [hit.content_ref])
    # 1: claim outside the document -> BAD_LOCATOR
    broken.append(Citation(CitationKind.PARAPHRASE, TextLocator(0, len(content) + 10), good[0].evidence_refs))
    # 2: support in a version that doesn't exist -> UNKNOWN_VERSION
    broken.append(Citation(CitationKind.PARAPHRASE, good[0].subject, [ContentRef(VersionId("f" * 64), TextLocator(0, 3))]))
    # 3: quote citing a PDF directly -> INVALID_CITATION
    broken.append(Citation(CitationKind.QUOTE, good[0].subject, [ContentRef(case["pdf"], PdfLocator(0, (0, 0, 1, 1)))]))
    # 4: support locator outside its version -> BAD_LOCATOR
    broken.append(Citation(CitationKind.PARAPHRASE, good[0].subject, [ContentRef(case["fax"], JsonLocator((99,)))]))

    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), broken, format=Format.MARKDOWN, document_name="summary_case_001")

    errors = exc.value.issues
    assert sorted(e.code.value for e in errors) == sorted(c.value for c in [
        E.QUOTE_MISMATCH, E.BAD_LOCATOR, E.UNKNOWN_VERSION, E.INVALID_CITATION, E.BAD_LOCATOR, E.UNCOVERED_CONTENT,
    ])
    by_code = {e.code: e for e in errors}
    assert by_code[E.QUOTE_MISMATCH].citation_index == i
    assert by_code[E.UNKNOWN_VERSION].citation_index == len(good) + 1
    assert by_code[E.INVALID_CITATION].citation_index == len(good) + 2
    assert "earlier repairs" in by_code[E.UNCOVERED_CONTENT].message
    assert by_code[E.UNCOVERED_CONTENT].locator == claim_locator(content, "Tenant reports no earlier repairs.")
    # Nothing was written.
    assert "summary_case_001" not in [d.name for d in await bond.list_documents()]


async def test_invalid_content(bond, case):
    with pytest.raises(WriteError) as exc:
        await bond.write_version(b'{"a": 1, "a": 2}', [], format=Format.JSON, document_name="dup")
    assert exc.value.codes == [E.INVALID_CONTENT]
    with pytest.raises(WriteError) as exc:
        await bond.write_version(b"not a pdf", [], format=Format.PDF, document_name="pdf")
    assert exc.value.codes == [E.INVALID_CONTENT]


async def test_kind_validators(bond, case):
    content = "Water leaking through the bathroom ceiling for 8 weeks."
    subject = TextLocator(0, len(content))
    [support] = [h.content_ref for h in await supported(bond, content)]
    pdf = ContentRef(case["pdf"], PdfLocator(1, (0.1, 0.1, 0.9, 0.2)))

    async def problems(*citations):
        with pytest.raises(WriteError) as exc:
            await bond.write_version(content.encode(), list(citations), format=Format.MARKDOWN, document_name="k")
        return [(e.code, e.message) for e in exc.value.issues]

    # transcription: one support, a region of a page
    assert any("must be a region of a page (a pdf locator)" in m for _, m in await problems(
        Citation(CitationKind.TRANSCRIPTION, subject, [support])))
    # quote: exactly one support
    assert any("exactly 1 support" in m for _, m in await problems(Citation(CitationKind.QUOTE, subject, [support, support])))
    # paraphrase: at least one support, no PDFs
    assert any("at least 1 support" in m for _, m in await problems(Citation(CitationKind.PARAPHRASE, subject, [])))
    assert any("text, json or csv locator" in m for _, m in await problems(Citation(CitationKind.PARAPHRASE, subject, [pdf])))
    # claims must address text
    assert any("claim must be a text, json or csv locator" in m for _, m in await problems(
        Citation(CitationKind.PARAPHRASE, WholeVersionLocator(), [support])))


async def test_quote_is_case_sensitive_but_forgives_ocr_noise(bond, case):
    ok = "ceiling leak in the bathroom"
    w = await bond.write_version(
        ok.encode(),
        [await quote(bond, TextLocator(0, len(ok)), case["fax"], ok)],
        format=Format.MARKDOWN,
        document_name="q",
    )
    assert await gaps(bond, w) == []

    shouty = "CEILING leak in the bathroom"
    with pytest.raises(WriteError) as exc:
        await bond.write_version(
            shouty.encode(),
            [await quote(bond, TextLocator(0, len(shouty)), case["fax"], shouty)],
            format=Format.MARKDOWN,
            base_version_id=w,
            document_name="q",
        )
    assert exc.value.codes == [E.QUOTE_MISMATCH]


async def test_coverage_is_always_enforced(bond, case):
    with pytest.raises(WriteError) as exc:
        await bond.write_version(b"But this paragraph is a claim.\n", [], format=Format.MARKDOWN, document_name="u")
    assert exc.value.codes == [E.UNCOVERED_CONTENT]


async def uncovered_texts(bond, content: str, citations=()) -> list[str]:
    """The text of every gap a write of content would report."""
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), list(citations), format=Format.MARKDOWN, document_name="m")
    assert set(exc.value.codes) == {E.UNCOVERED_CONTENT}
    gaps = [e.locator for e in exc.value.issues]
    assert all(isinstance(g, TextLocator) for g in gaps)
    return [content[g.start:g.end] for g in gaps if isinstance(g, TextLocator)]


async def test_markup_is_no_escape_from_coverage(bond, case):
    content = (
        "---\nstatus: approved\n---\n\n"
        "# Case accepted\n\n"
        "```python\nTenant meets criteria\n```\n\n"
        "<div>Denied for fraud</div>\n\n"
        "| Decision | Reason |\n|---|---|\n| approved | criteria met |\n\n"
        "[policy]: https://example.org/mp-112\n"
    )
    # All text is claim text: front matter, headings, code, HTML, table headers and link definitions.
    assert await uncovered_texts(bond, content) == [
        "status: approved", "Case accepted", "Tenant meets criteria", "<div>Denied for fraud</div>",
        "| Decision | Reason |", "| approved | criteria met |", "[policy]: https://example.org/mp-112",
    ]
    # Syntax is not: the fence's info string, heading markers, rules and delimiter rows need no citation.
    assert (await bond.write_version(b"---\n\n# \n\n```text\n```\n", [], format=Format.MARKDOWN, document_name="syntax"))


async def test_every_word_of_a_claim_must_be_covered(bond, case):
    content = "Water leaking through the bathroom ceiling for 8 weeks."
    thin = await quote(bond, TextLocator(0, 13), case["fax"], "Water leaking")
    # One cited phrase no longer covers the paragraph around it: the rest is reported exactly.
    assert await uncovered_texts(bond, content, [thin]) == ["through the bathroom ceiling for 8 weeks."]


async def test_punctuation_and_list_numbering_need_no_citation(bond, case):
    body = "Water leaking through the bathroom ceiling for 8 weeks"
    content = f'1. "{body}."\n'
    start = content.index(body)
    result = await bond.write_version(content.encode(), [
        await quote(bond, TextLocator(start, start + len(body)), case["fax"], body),
    ], format=Format.MARKDOWN, document_name="p")
    assert await gaps(bond, result) == []


async def test_json_coverage_defaults_to_every_leaf(bond, case):
    [hit] = await supported(bond, "Habitability defect, water intrusion (HC 12.4)")
    content = json.dumps({"id": "det-0001", "finding": "Habitability defect, water intrusion (HC 12.4)"})
    cite = Citation(CitationKind.QUOTE, JsonLocator((1,)), [hit.content_ref])  # /finding, the second key
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), [cite], format=Format.JSON, document_name="det")
    assert exc.value.codes == [E.UNCOVERED_CONTENT]
    assert exc.value.issues[0].locator == JsonLocator((0,))  # /id
    hint = exc.value.issues[0].hint
    assert hint is not None and "mark it unsourced if no supporting evidence is declared" in hint

    made_up = Citation(CitationKind.UNSOURCED, JsonLocator((0,)), [])
    result = await bond.write_version(content.encode(), [cite, made_up], format=Format.JSON, document_name="det")
    assert await gaps(bond, result) == []
    [made_up_hit] = await bond.search_text("det-0001")
    assert made_up_hit.kinds == {CitationKind.UNSOURCED}


async def test_json_strings_need_every_word_covered(bond, case):
    [hit] = await supported(bond, "Habitability defect")
    content = json.dumps({"finding": "Habitability defect, water intrusion (HC 12.4)"})
    thin = Citation(CitationKind.QUOTE, JsonLocator((0,), (0, 19)), [hit.content_ref])
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), [thin], format=Format.JSON, document_name="det")
    [gap] = exc.value.issues
    assert gap.locator == JsonLocator((0,), (19, 46))  # ", water intrusion (HC 12.4)"


async def test_unsourced_marks_made_up_content_in_any_format(bond, case):
    body = "Water leaking through the bathroom ceiling for 8 weeks."
    content = f"Case ref: CR-2026-0042\n\n{body}\n"
    head = content.index("\n\n")
    citations = [
        Citation(CitationKind.UNSOURCED, TextLocator(0, head), []),
        await quote(bond, TextLocator(head + 2, head + 2 + len(body)), case["fax"], body),
    ]
    result = await bond.write_version(content.encode(), citations, format=Format.MARKDOWN, document_name="u")
    assert await gaps(bond, result) == []


async def test_unsourced_validator(bond, case):
    content = "Case ref: CR-2026-0042"
    subject = TextLocator(0, len(content))
    [support] = [h.content_ref for h in await supported(bond, "Water leaking through the bathroom ceiling for 8 weeks.")]

    async def problems(c):
        with pytest.raises(WriteError) as exc:
            await bond.write_version(content.encode(), [c], format=Format.MARKDOWN, document_name="u")
        return [e.message for e in exc.value.issues]

    assert (await bond.write_version(
        content.encode(),
        [Citation(CitationKind.UNSOURCED, subject, [])],
        format=Format.MARKDOWN,
        document_name="u",
    ))
    assert any("takes no supports" in m for m in await problems(Citation(CitationKind.UNSOURCED, subject, [support])))
    assert any("cannot be the whole version" in m for m in await problems(
        Citation(CitationKind.UNSOURCED, WholeVersionLocator(), [])))


async def test_allow_gaps_stores_gaps(bond, case):
    first = "Water leaking through the bathroom ceiling for 8 weeks."
    content = f"{first}\n\nLandlord ignored every notice.\n"
    cite = await quote(bond, TextLocator(0, len(first)), case["fax"], first)
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), [cite], format=Format.MARKDOWN, document_name="draft")
    assert exc.value.codes == [E.UNCOVERED_CONTENT]

    result = await bond.write_version(content.encode(), [cite], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="draft")
    [gap] = await gaps(bond, result)
    assert await bond.read_text(gap) == "Landlord ignored every notice."
    # A gap is not an unsourced citation: it has no provenance at all.
    assert [c.kind for c in await bond.list_citations(result)] == [CitationKind.QUOTE]
    assert (await bond.trace_provenance(gap)).edges == []
    # Sources are not checked for coverage.
    assert await gaps(bond, case["policy"]) == []
    # Other errors still fail the write.
    with pytest.raises(WriteError) as exc:
        await bond.write_version(
            content.encode(),
            [Citation(CitationKind.QUOTE, TextLocator(0, 999), cite.evidence_refs)],
            format=Format.MARKDOWN,
            policy=ALLOW_UNCOVERED_CONTENT,
            document_name="draft",
        )
    assert E.BAD_LOCATOR in exc.value.codes


# --- identity -----------------------------------------------------------------


async def test_same_bytes_with_different_citations_is_another_version(bond, case):
    first = await write_summary(bond, case)
    citations = await build_citations(bond, case)
    citations[1] = Citation(CitationKind.PARAPHRASE, citations[1].subject, citations[1].evidence_refs)
    second = await write_summary(bond, case, citations=citations, base=first)
    assert second != first
    assert await bond.read_bytes(second) == await bond.read_bytes(first)
    async def kinds(v):
        return [c.kind for c in await bond.list_citations(v) if c.subject == citations[1].subject]

    assert await kinds(first) == [CitationKind.QUOTE] and await kinds(second) == [CitationKind.PARAPHRASE]
    assert (await bond.resolve_version_id("summary_case_001")) == second
    # Writing the first version again is a revert: the same version, with the same citations, back in the file.
    again = await write_summary(bond, case, base=second)
    assert again == first and (await bond.resolve_version_id("summary_case_001")) == first


async def test_a_versions_citations_are_a_set(bond, case):
    citations = await build_citations(bond, case)
    first = await write_summary(bond, case, citations=citations)
    # Another order, supports reordered, and a citation listed twice: the same citations, so the same version.
    shuffled = [Citation(c.kind, c.subject, list(reversed(c.evidence_refs))) for c in reversed(citations)]
    again = await write_summary(bond, case, citations=shuffled + [citations[0]], base=first)
    assert again == first
    assert len(await bond.list_citations(first)) == len(citations)


async def test_ids_are_reproducible_and_names_are_not_part_of_them(bond, case, tmp_path):

    other = local(tmp_path / "other")
    assert (await ingest(other, "renamed", await bond.read_bytes(case["policy"]), format=Format.MARKDOWN)) == \
        case["policy"]
    also = await ingest(bond, "also filed", await bond.read_bytes(case["policy"]), format=Format.MARKDOWN)
    assert also == case["policy"]
    assert await inspection.list_document_names(bond, case["policy"]) == ["also filed", "policy_ip112"]


async def test_written_bytes_can_also_be_ingested_as_a_source(bond, case):
    result = await write_summary(bond, case)
    ref = await ingest(bond, "summary as received", SUMMARY.encode(), format=Format.MARKDOWN)
    assert ref != result and await bond.read_bytes(ref) == await bond.read_bytes(result)
    [source] = await bond.list_citations(ref)
    assert source.kind is CitationKind.SOURCE and isinstance(source.subject, WholeVersionLocator)
    # Copying a source's text verbatim is a new version too, resting on the source.
    policy = await bond.read_text(whole(case["policy"]))
    copy = await bond.write_version(policy.encode(), [
        Citation(CitationKind.QUOTE, u, [ContentRef(case["policy"], u)]) for u in _units(policy)
    ], format=Format.MARKDOWN, document_name="policy copy")
    assert copy != case["policy"]


async def test_a_document_cannot_cite_itself_by_id(bond, case):
    # Its id hashes its citations, so no citation can contain it; the content hash is not a version.
    from bond.ids import hash_bytes

    content = "Self-supporting claim."
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), [
            Citation(CitationKind.QUOTE, TextLocator(0, len(content)),
                     [ContentRef(VersionId(hash_bytes(content.encode())), TextLocator(0, len(content)))])
        ], format=Format.MARKDOWN, document_name="self")
    assert E.UNKNOWN_VERSION in exc.value.codes


async def test_self_supports_are_hashed_relative_and_stored_absolute(bond, case):
    import json

    from conftest import manifest_path

    content, p1, p2 = _two_paragraphs()
    result = await bond.write_version(content.encode(), [
        await quote(bond, p1, case["fax"], content[p1.start:p1.end]),
        Citation(CitationKind.PARAPHRASE, p2, [DraftRef(p1)]),
    ], format=Format.MARKDOWN, document_name="self")
    stored = await bond.list_citations(result)
    assert stored[1].evidence_refs == [ContentRef(result, p1)]
    hashed = [c.as_written() for c in stored]
    assert hashed[1].evidence_refs == [DraftRef(p1)] and hashed[0].evidence_refs[0].version_id == case["fax"]
    # The manifest names the version's own spans as "self": its ref is its host's, given only once it was kept.
    stored_supports = [s[0] for c in json.loads(manifest_path(bond, result).read_bytes())["citations"]
                       for s in c["supports"]]
    assert sorted(stored_supports) == sorted([case["fax"], "self"])


def _units(markdown):
    from bond.parsers.markdown import MarkdownDoc

    return MarkdownDoc(markdown).claims()


# --- citations within a document ----------------------------------------------


def _two_paragraphs():
    first = "Water leaking through the bathroom ceiling for 8 weeks."
    second = "Leg pain for two months."
    content = f"{first}\n\n{second}\n"
    return content, TextLocator(0, len(first)), TextLocator(len(first) + 2, len(first) + 2 + len(second))


async def test_a_document_cites_its_own_parts(bond, case):
    content, p1, p2 = _two_paragraphs()
    citations = [
        await quote(bond, p1, case["fax"], content[p1.start:p1.end]),
        Citation(CitationKind.PARAPHRASE, p2, [DraftRef(p1)]),  # a support in this document
    ]
    result = await bond.write_version(content.encode(), citations, format=Format.MARKDOWN, document_name="self")
    stored = (await bond.list_citations(result))[1]
    assert stored.evidence_refs == [ContentRef(result, p1)]
    # Provenance composes inside the document: p2 -> p1 -> the fax's OCR output.
    trace = await bond.trace_provenance(ContentRef(result, p2))
    [edge] = trace.edges_at(trace.root)
    [p1_node] = edge.citation.evidence_refs
    assert p1_node == ContentRef(result, p1)
    assert [e.citation.kind for e in trace.edges_at(p1_node)] == [CitationKind.QUOTE]


async def test_circular_support_is_rejected(bond, case):
    content, p1, p2 = _two_paragraphs()
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), [
            Citation(CitationKind.PARAPHRASE, p1, [DraftRef(p2)]),
            Citation(CitationKind.PARAPHRASE, p2, [DraftRef(p1)]),
        ], format=Format.MARKDOWN, document_name="loop")
    [loop] = exc.value.issues
    assert loop.code is E.CIRCULAR_SUPPORT and loop.cycle == (0, 1) and "0 -> 1 -> 0" in loop.message

    with pytest.raises(WriteError) as exc:
        await bond.write_version(content.encode(), [
            Citation(CitationKind.PARAPHRASE, TextLocator(0, len(content) - 1), [DraftRef(p1)]),
        ], format=Format.MARKDOWN, document_name="loop")
    assert exc.value.codes == [E.CIRCULAR_SUPPORT]


async def test_classification_and_assessment_validators(bond, case):
    content = json.dumps({"label": "Title", "text": "FAX COVER SHEET", "score": "high"})
    pdf = ContentRef(case["pdf"], PdfLocator(0, (0.1, 0.1, 0.4, 0.2)))
    label, text, score = JsonLocator((0,)), JsonLocator((1,)), JsonLocator((2,))
    good = [
        Citation(CitationKind.TRANSCRIPTION, text, [pdf]),
        Citation(CitationKind.CLASSIFICATION, label, [pdf]),
    ]
    good.append(Citation(CitationKind.ASSESSMENT, score, [DraftRef(text)]))
    assert await gaps(bond, (await bond.write_version(content.encode(), good, format=Format.JSON, document_name="v"))) == []

    async def problems(i, c):
        citations = list(good)
        citations[i] = c
        with pytest.raises(WriteError) as exc:
            await bond.write_version(content.encode(), citations, format=Format.JSON, document_name="v2")
        return [(e.code, e.message) for e in exc.value.issues]

    assert any("must be a region of a page (a pdf locator)" in m for _, m in await problems(
        1, Citation(CitationKind.CLASSIFICATION, label, [DraftRef(text)])))
    assert any("assessment support 0 must be a text, json or csv locator, got pdf" in m for _, m in await problems(
        2, Citation(CitationKind.ASSESSMENT, score, [pdf])))
    assert any(c is E.CIRCULAR_SUPPORT for c, _ in await problems(
        2, Citation(CitationKind.ASSESSMENT, score, [DraftRef(score)])))


async def test_whoever_wrote_a_citation_isnt_part_of_it(bond, case):
    content = json.dumps({"text": "FAX COVER SHEET"})
    read = [Citation(CitationKind.TRANSCRIPTION, JsonLocator((0,)), [ContentRef(case["pdf"], PdfLocator(0, (0.1, 0.1, 0.4, 0.2)))])]
    written = await bond.write_version(content, read, format=Format.JSON, document_name="ocr")  # an importer of any vendor's output
    assert await bond.verify_provenance(written) == []
    again = await bond.write_version(content, read, format=Format.JSON, document_name="ocr-elsewhere")
    assert again == written  # the same claims are the same version, whoever wrote them


# --- source regions -------------------------------------------------------------


async def test_part_of_a_document_can_be_a_source_while_the_rest_is_cited(bond, case):
    fact = "Water leaking through the bathroom ceiling for 8 weeks."
    rationale = "In my judgment, repair and deduct is warranted now."
    content = f"{fact}\n\n{rationale}\n"
    r = content.index(rationale)
    own = TextLocator(r, r + len(rationale))
    result = await bond.write_version(content.encode(), [
        await quote(bond, TextLocator(0, len(fact)), case["fax"], fact),
        Citation(CitationKind.SOURCE, own, []),
    ], format=Format.MARKDOWN, document_name="determination")
    assert await gaps(bond, result) == []

    # Search treats the region like any source: citable primary evidence.
    [hit] = await supported(bond, "repair and deduct is warranted")
    assert hit.kinds == {CitationKind.SOURCE}
    [hit] = await bond.search_text("Water leaking through", within=whole(result))
    assert hit.kinds == {CitationKind.QUOTE}

    # Another document can cite it, and the trace ends there, at a root.
    summary = "Repair and deduct is warranted now."
    later = await bond.write_version(summary.encode(), [
        Citation(CitationKind.PARAPHRASE, TextLocator(0, len(summary)), [ContentRef(result, own)]),
    ], format=Format.MARKDOWN, document_name="letter")
    trace = await bond.trace_provenance(ContentRef(later, TextLocator(0, len(summary))))
    [edge] = trace.edges_at(trace.root)
    [node] = edge.citation.evidence_refs
    [root] = trace.edges_at(node)
    assert root.citation.kind is CitationKind.SOURCE and root.citation.evidence_refs == []


async def test_source_validator(bond, case):
    content = "In my judgment, repair and deduct is warranted now."
    subject = TextLocator(0, len(content))
    [support] = [h.content_ref for h in await supported(bond, "Water leaking through the bathroom ceiling for 8 weeks.")]

    async def problems(c):
        with pytest.raises(WriteError) as exc:
            await bond.write_version(content.encode(), [c], format=Format.MARKDOWN, document_name="s")
        return [e.message for e in exc.value.issues]

    assert (await bond.write_version(
        content.encode(),
        [Citation(CitationKind.SOURCE, subject, [])],
        format=Format.MARKDOWN,
        document_name="s",
    ))
    assert any("takes no supports" in m for m in await problems(Citation(CitationKind.SOURCE, subject, [support])))
    # A whole-version source written through Bond declares what a source a host has is: Bond's record of it is the same,
    # though the two are different versions (one Bond wrote, with a manifest; one its host had).
    whole = await bond.write_version(
        b"A note.",
        [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])],
        format=Format.MARKDOWN,
        document_name="n",
    )
    added = await ingest(bond, "m", b"A note.")
    assert added != whole
    assert [(c.kind, c.subject) for c in await bond.list_citations(added)] == [
        (c.kind, c.subject) for c in await bond.list_citations(whole)]


async def test_a_source_can_cite_the_parts_it_got_from_elsewhere(bond, case):
    # A record that is primary throughout, except a forwarded line it quotes.
    forwarded = "Water leaking through the bathroom ceiling for 8 weeks."
    content = f"Intake note: tenant seen today.\n\n{forwarded}\n"
    f0 = content.index(forwarded)
    result = await bond.write_version(content.encode(), [
        Citation(CitationKind.SOURCE, WholeVersionLocator(), []),
        await quote(bond, TextLocator(f0, f0 + len(forwarded)), case["fax"], forwarded),
    ], format=Format.MARKDOWN, document_name="record")
    [own] = await bond.search_text("tenant seen today", within=whole(result))
    [quoted] = await bond.search_text("through the bathroom ceiling", within=whole(result))
    assert own.kinds == {CitationKind.SOURCE} and quoted.kinds == {CitationKind.SOURCE, CitationKind.QUOTE}
    trace = await bond.trace_provenance(quoted.content_ref)
    assert sorted(e.citation.kind.value for e in trace.edges_at(trace.root)) == ["quote", "source"]


# --- checked writes, formats and titles ------------------------------------------------


async def test_a_checked_write_stores_nothing(bond, case):
    citations = await build_citations(bond, case)
    before = await inspection.versions(bond)
    assert await planned_issues(bond, "summary_case_001", SUMMARY, citations) == []  # nothing would stop it
    assert await bond.list_documents() == [d for d in await bond.list_documents() if d.name != "summary_case_001"]
    assert await inspection.versions(bond) == before
    assert await write_summary(bond, case, citations=citations)


async def test_a_checked_write_reports_the_folders_refusals_too(bond, case):
    first = await write_summary(bond, case)
    edited = SUMMARY.replace("No significant damage to other rooms.", "No damage to other rooms.")
    codes = {i.code for i in await planned_issues(bond, "summary_case_001", edited, [])}  # no base: the name is taken
    assert codes == {E.UNCOVERED_CONTENT, E.NAME_TAKEN}
    note = await bond.write_version("A note.", [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])], document_name="note")
    newer = await bond.write_version(
        "A newer note.",
        [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])],
        base_version_id=note,
        document_name="note",
    )
    [stale] = await planned_issues(bond, "note", "Another.", [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])],
                                   base_version_id=note)  # a base the file has moved past
    assert stale.code is E.STALE_BASE
    assert (await bond.resolve_version_id("note")) == newer
    assert (await bond.resolve_version_id("summary_case_001")) == first


async def test_the_format_is_sniffed_and_text_may_be_a_str(bond, case):
    source = [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])]
    md = await bond.write_version("Plain text, not JSON.", source, document_name="md")
    js = await bond.write_version('{"a": "b"}', source, document_name="js")
    assert (await inspection.get_version(bond, md)).format is Format.MARKDOWN
    assert (await inspection.get_version(bond, js)).format is Format.JSON
    # A str is stored as its UTF-8 bytes: the same version as the bytes.
    assert (await bond.write_version(b"Plain text, not JSON.", source, document_name="md2")) == md
