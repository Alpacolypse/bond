"""SRG policies (symbolic-reasoning's .srg): what needs citing in one, and an agent writing and editing one."""

import pytest

from bond import Bond, ContentRef, Format, WholeVersionLocator, WriteError
from bond.authoring import AuthoringTools, Edit
from bond.formats import from_suffix, parse
from bond.parsers.base import Malformed
from bond.parsers.srg import SrgDoc
from conftest import FIXTURES, ingest, refused, written

POLICY = '''# Repair and deduct intake
policy_context: """
  Decide whether a tenant's repair and deduct case is accepted.
"""

citation ip112: { source_ref: "IP-112", regions: [{ page: 0, box: [[0.1, 0.2], [0.9, 0.2], [0.9, 0.4], [0.1, 0.4]] }] }

predicate emergency: "Is there an emergency condition?"
  label: "Emergency"
  cite: [ip112]
  metadata: { priority: 1, urgent: true }

outcome accepted: "Accepted for full representation"

define qualifies: any(emergency, atleast(1, emergency))
path accept: root => qualifies => accepted
'''


def units(doc: SrgDoc) -> list[str]:
    return [doc.read_text(u) or "" for u in doc.claims()]


def test_each_declaration_is_cited_whole_and_so_is_each_comment_between_them():
    doc = SrgDoc.from_bytes(POLICY.encode())
    assert isinstance(doc, SrgDoc)
    assert units(doc) == [
        "# Repair and deduct intake",
        'policy_context: """\n  Decide whether a tenant\'s repair and deduct case is accepted.\n"""',
        'citation ip112: { source_ref: "IP-112", regions: [{ page: 0, box: [[0.1, 0.2], [0.9, 0.2], [0.9, 0.4], '
        '[0.1, 0.4]] }] }',
        'predicate emergency: "Is there an emergency condition?"\n  label: "Emergency"\n  cite: [ip112]\n'
        '  metadata: { priority: 1, urgent: true }',
        'outcome accepted: "Accepted for full representation"',
        "define qualifies: any(emergency, atleast(1, emergency))",
        "path accept: root => qualifies => accepted",
    ]


def test_declarations_after_text_beyond_the_bmp_are_where_the_parser_says():
    # The parser counts UTF-16 units; Bond counts code points.
    doc = SrgDoc.from_bytes('outcome a: "🏠 home"\noutcome b: "B"\n'.encode())
    assert isinstance(doc, SrgDoc)
    assert units(doc) == ['outcome a: "🏠 home"', 'outcome b: "B"']


def test_a_match_says_which_declaration_it_is_in():
    doc = SrgDoc.from_bytes(POLICY.encode())
    assert isinstance(doc, SrgDoc)
    [match] = doc.search_text("emergency condition")
    assert match.context.to_dict() == {"line": 8, "headings": ["predicate emergency"]}
    assert doc.where(match.locator) == "predicate emergency · line 8"
    # Named as the document names them: a define is a define, though the parser calls it an aggregator.
    [logic] = doc.search_text("atleast(1, emergency)")
    assert doc.where(logic.locator) == "define qualifies · line 15"
    [context] = doc.search_text("tenant's repair")
    assert doc.where(context.locator) == "policy_context · line 3"


def test_srg_that_does_not_parse_is_malformed_with_the_parsers_reason():
    bad = parse(Format.SRG, b'predicate emergency "Is there an emergency?"')
    assert bad == Malformed("invalid SRG: Expected ':' after predicate id at line 1, column 21")
    assert isinstance(parse(Format.SRG, b"predicate p: 'single quotes'"), Malformed)
    # Undeclared names are the compiler's business: a policy being written may not declare them yet.
    assert isinstance(parse(Format.SRG, b"path p: undeclared => nowhere"), SrgDoc)


async def test_srg_is_named_by_its_suffix(bond: Bond, tmp_path):
    assert from_suffix(".srg") is Format.SRG
    source = tmp_path / "loan.srg"
    source.write_text(POLICY)
    result = await ingest(bond, "loan.srg", source)
    assert (await bond._version(result)).format is Format.SRG
    source.write_text("predicate broken")
    with pytest.raises(WriteError, match="invalid SRG"):
        await ingest(bond, "broken.srg", source)


# --- an agent writing a policy ---------------------------------------------------------------


@pytest.fixture
async def tools(bond: Bond) -> AuthoringTools:
    await ingest(bond, "policy_ip112.md", FIXTURES / "policy_ip112.md")
    return AuthoringTools(bond)


async def handle(tools: AuthoringTools, phrase: str) -> str:
    [hit] = await tools.search_text(phrase, document_name="policy_ip112.md")
    return hit.citation_handle


async def draft(tools: AuthoringTools) -> str:
    notice = await handle(tools, "A needed repair still not made after at least 6 weeks of written notice to the landlord.")
    emergency = await handle(tools, "Emergency conditions, such as a gas leak, sewage backup, exposed wiring, or no heat")
    accept = await handle(tools, "We accept a tenant's repair and deduct case for full representation")
    criteria = await handle(tools, "when any of the following criteria are met")
    def cited(handle: str, declaration: str) -> str:  # a tag around a whole declaration: how an SRG is cited
        return f'<bond:cite kind="paraphrase" from="{handle}">{declaration}</bond:cite>\n'

    return (
        cited(emergency, 'predicate emergency: "Is there an emergency condition, such as a gas leak, sewage backup, '
                         'exposed wiring, or no heat in freezing weather?"')
        + cited(notice, 'predicate unrepaired: "Is a needed repair still not made after at least 6 weeks of written '
                        'notice to the landlord?"\n  label: "Six weeks of notice"')
        + cited(accept, 'outcome accepted: "Accepted for full representation"')
        + cited(criteria, "path accept: any(emergency, unrepaired) => accepted")
    )


async def test_an_agent_writes_a_policy_citing_where_each_rule_came_from(bond: Bond, tools: AuthoringTools):
    out = written(await tools.write_document("intake.srg", await draft(tools)))  # the suffix names the format
    version = (await bond.resolve_version_id("intake.srg"))
    assert (await bond._version(version)).format is Format.SRG
    stored = await bond.read_text(ContentRef(version, WholeVersionLocator()))
    assert stored is not None and "<bond:" not in stored
    assert isinstance(SrgDoc.from_bytes(stored.encode()), SrgDoc)  # what is stored is a policy symbolic-reasoning reads
    assert await bond.verify_provenance(version) == []
    assert out.source_chain_status.value == "supported"


async def test_an_uncited_rule_is_refused_by_what_it_says(tools: AuthoringTools):
    uncited = await draft(tools) + "path deny: not(emergency) => accepted\n"
    [issue] = refused(await tools.write_document("intake.srg", uncited))
    assert "path deny: not(emergency) => accepted" in issue


async def test_a_draft_that_is_not_valid_srg_is_refused_with_the_parsers_error(tools: AuthoringTools):
    issues = refused(await tools.write_document(
        "intake.srg",
        (await draft(tools)).replace("outcome accepted:", "outcome accepted"),
    ))
    assert any("invalid SRG: Expected ':' after outcome id" in i for i in issues)


async def test_an_agent_edits_a_policy_and_untouched_rules_keep_their_citations(bond: Bond, tools: AuthoringTools):
    written(await tools.write_document("intake.srg", await draft(tools)))
    first = (await bond.resolve_version_id("intake.srg"))
    reading = await tools.read_document("intake.srg", include_citation_markup=True)
    assert reading.format is Format.SRG
    written(await tools.edit_document("intake.srg", [Edit('label: "Six weeks of notice"', 'label: "Notice ignored for 6 weeks"')],
                       reading.version_handle))
    edited = (await bond.resolve_version_id("intake.srg"))
    assert edited != first and await bond.verify_provenance(edited) == []
    before, after = await bond.list_citations(first), await bond.list_citations(edited)
    assert [c.evidence_refs for c in after] == [c.evidence_refs for c in before]
