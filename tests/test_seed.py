from __future__ import annotations

import json
from collections import Counter

import pytest
import seed
import story

from bond import ALLOW_UNCOVERED_CONTENT, CitationKind, ContentRef, Format, PdfLocator, WholeVersionLocator, inspection
from bond.local import LocalWorkspaceRegistry
from bond.locators import TableLocator


@pytest.fixture(scope="module")
async def root(tmp_path_factory: pytest.TempPathFactory):
    home = tmp_path_factory.mktemp("seed")
    await seed.build(home)
    return home


@pytest.fixture(scope="module")
def seeded(root):
    home = LocalWorkspaceRegistry(root)
    policies = home.open_workspace("policies")
    cases = {name: home.open_workspace(name, readable_workspaces=[policies]) for name in seed.DEMO_WORKSPACES if name != "policies"}
    return {**cases, "policies": policies}


async def case_data(seeded, case="001"):
    bond = seeded[f"case-{case}"]
    docs = {"policy_112": (await seeded["policies"].resolve_version_id("policy_ip112"))}
    for doc in await bond.list_documents():
        if doc.name.endswith(".reducto"):
            docs[f"fax_{case}"] = doc.version_id
        elif doc.name == f"fax_case_{case}":
            docs[f"pdf_{case}"] = doc.version_id
        elif "_case_" in doc.name:
            docs[doc.name.replace("_case_", "_")] = doc.version_id
    return bond, docs


@pytest.mark.parametrize("case, count", [("001", 7), ("003", 6)])
async def test_store_shape(seeded, case, count):
    bond, docs = await case_data(seeded, case)
    versions = {await inspection.get_version(bond, v) for v in docs.values()}
    assert len(versions) == count
    kinds = Counter([c.kind for version in versions for c in await bond.list_citations(version.id)])
    assert set(kinds) == set(CitationKind) - {CitationKind.DESCRIPTION}  # the demo's faxes have no figures
    # One document per version, for a legible demo.
    assert all([len(await inspection.list_document_names(bond, version.id)) == 1 for version in versions])


async def gaps(bond, version):
    """The undeclared spans of a whole version: what a policy that allows gaps left uncovered."""
    return list((await bond.get_citation_coverage(ContentRef(version, WholeVersionLocator()))).uncovered)


async def test_draft_has_a_gap(seeded):
    bond, docs = await case_data(seeded, "003")
    [gap] = await gaps(bond, docs["reconsideration_003"])
    assert await bond.read_text(gap) == "Recommend accepting the case."
    # The rollup is left out here: see test_a_range_over_a_whole_cell_declares_it.
    assert all([await gaps(bond, v) == [] for k, v in docs.items()
               if k not in ("reconsideration_003", "expense_rollup_001") and (await inspection.get_version(bond, v)).format is not Format.PDF])


async def test_self_supports_and_mixed_sources(seeded):
    bond, docs = await case_data(seeded, "003")
    review = await bond.list_citations(docs["review_003"])
    assert any(s.version_id == docs["review_003"] for c in review for s in c.evidence_refs)
    determination = await bond.list_citations(docs["determination_003"])
    assert {CitationKind.SOURCE, CitationKind.UNSOURCED, CitationKind.QUOTE, CitationKind.PARAPHRASE} <= {
        c.kind for c in determination}
    # The reconsideration review records the reviewer's own finding, and quotes the decision it answers.
    [own] = await bond.search_text("follow-up call", within=ContentRef(docs["reconsideration_003"], WholeVersionLocator()))
    [quoted] = await bond.search_text("the city inspection is still pending", within=ContentRef(docs["reconsideration_003"], WholeVersionLocator()))
    assert own.kinds == {CitationKind.SOURCE} and CitationKind.QUOTE in quoted.kinds


async def test_the_reconsideration_traces_through_the_review_to_the_page(seeded):
    bond, docs = await case_data(seeded, "003")
    [hit] = await bond.search_text("is worsening", within=ContentRef(docs["reconsideration_003"], WholeVersionLocator()))
    pages = [n for n in (await bond.trace_provenance(hit.content_ref)).nodes if isinstance(n.locator, PdfLocator)]
    assert pages and {n for p in pages for n in await inspection.list_document_names(bond, p.version_id)} == {"fax_case_003"}


@pytest.mark.parametrize("case", ["001", "003"])
async def test_each_case_is_a_connected_graph(seeded, case):
    """Connected through what it cites in the policies it links to, too."""
    bond, _ = await case_data(seeded, case)
    graph: dict[str, set[str]] = {v.id: set() for v in await inspection.versions(bond)}
    graph |= {v.id: set() for v in await inspection.versions(seeded["policies"])}
    for v in graph:
        for c in await bond.list_citations(v):
            for s in c.evidence_refs:
                if s.version_id != v:
                    graph[v].add(s.version_id)
                    graph[s.version_id].add(v)
    start = next(iter(graph))
    seen, stack = {start}, [start]
    while stack:
        for n in graph[stack.pop()] - seen:
            seen.add(n)
            stack.append(n)
    assert seen == set(graph)


async def test_the_expense_history_cites_a_csv_by_cell_row_and_column(seeded):
    bond, docs = await case_data(seeded)
    assert (await inspection.get_version(bond, docs["expenses_001"])).format is Format.CSV
    trace = await bond.trace_provenance(ContentRef(docs["expense_history_001"], WholeVersionLocator()))
    reached = [n.locator for n in trace.nodes if n.version_id == docs["expenses_001"]]
    assert all(isinstance(loc, TableLocator) for loc in reached)
    assert {"cell", "range", "row", "column"} == {
        "range" if loc.span else "cell" if loc.is_cell else "row" if loc.row is not None else "column"
        for loc in reached if isinstance(loc, TableLocator)}
    assert await gaps(bond, docs["expense_history_001"]) == []


async def test_the_claims_rollup_is_a_table_cited_at_every_granularity(seeded):
    bond, docs = await case_data(seeded)
    rollup = docs["expense_rollup_001"]
    claims = [c.subject for c in await bond.list_citations(rollup) if isinstance(c.subject, TableLocator)]
    assert TableLocator(row=0) in claims and TableLocator(column=0) in claims
    assert any(c.is_cell and c.span is None for c in claims) and any(c.span for c in claims)
    # The total rests on cells of the same table.
    [total] = [c for c in await bond.list_citations(rollup) if c.subject == TableLocator(4, 3)]
    assert {s.version_id for s in total.evidence_refs} == {rollup}


async def test_a_range_over_a_whole_cell_declares_it(seeded):
    bond, docs = await case_data(seeded)
    assert await gaps(bond, docs["expense_rollup_001"]) == []


async def test_cli_refuses_to_clobber(tmp_path, capsys):
    other = tmp_path / "other"
    other.mkdir()
    (other / "notes.txt").write_text("keep me")
    with pytest.raises(SystemExit, match="is not a demo Bond home"):
        await seed.main(["--home", str(other), "--force"])
    assert (other / "notes.txt").exists()

    store = tmp_path / "store"
    assert await seed.main(["--home", str(store)]) == 0
    with pytest.raises(SystemExit, match="is not empty; pass --force to replace it"):
        await seed.main(["--home", str(store)])
    assert await seed.main(["--home", str(store), "--force"]) == 0
    assert "7 versions" in capsys.readouterr().out


async def test_clients_are_isolated_and_only_the_policy_is_shared(seeded, root):
    a, b, policies = (seeded[name] for name in ("case-001", "case-003", "policies"))
    assert await a.search_text("Jordan Avery") and not await a.search_text("Samuel Okafor")
    assert await b.search_text("Samuel Okafor") and not await b.search_text("Jordan Avery")
    assert [LocalWorkspaceRegistry(root).list_linked_workspace_names(c) for c in ("case-001", "case-003")] == [["policies"], ["policies"]]
    assert not {v.id for v in await inspection.versions(a)} & {v.id for v in await inspection.versions(b)}  # nothing copied
    policy = await policies.resolve_version_id("policy_ip112")
    assert len(await policies.list_documents()) == 1
    for bond in (a, b):
        assert await bond.find_document("policy_ip112") is None and await inspection.owner(bond, policy) is policies
        assert any([policy in {s.version_id for c in await bond.list_citations(d.version_id) for s in c.evidence_refs} for d in await bond.list_documents()])
        assert all([not await bond.verify_provenance(doc.version_id, policy=ALLOW_UNCOVERED_CONTENT) for doc in await bond.list_documents()])


@pytest.fixture(scope="module")
def replay(root):
    return json.loads((root / seed.REPLAYS / "case-002.json").read_text(encoding="utf-8"))


def test_agent_session_is_recorded_for_the_viewer(replay):
    steps = replay["steps"]
    assert replay["format"] == "bond.replay/1" and replay["workspace"] == "case-002"
    assert [s["tool"] for s in steps] == ["list_documents", "search_text", "write_document", "write_document",
                                          "search_text", "edit_document", "search_text", "write_document",
                                          "trace_provenance"]
    # The first write is refused for its uncited recommendation, and nothing is saved; the second goes through.
    assert steps[2]["result"]["status"] == "refused" and not steps[2]["created"] and steps[2]["graph"] is None
    assert "Recommend accepting the case." in steps[2]["result"]["issues"][0]
    assert all(s["result"]["status"] == "written" and len(s["created"]) == 1 for s in (steps[3], steps[5], steps[7]))
    # The trace walks the decision back through the review to a region of the fax's page.
    trace = steps[-1]
    assert trace["result"]["status"] == "supported"
    assert trace["refs"][trace["focus"]]["locator"]["type"] == "pdf"
    for s in steps:
        assert s["focus"] is None or s["focus"] in s["refs"]
        assert s["tokens"]["sent"] > 0 and s["tokens"]["received"] > 0


def test_searching_a_long_source_costs_far_less_than_reading_it(replay):
    search = replay["steps"][1]
    assert "maintenance_portal_case_002" in search["naive"]["what"]
    assert 5 * (search["tokens"]["sent"] + search["tokens"]["received"]) < search["naive"]["tokens"]


def test_an_edit_sends_less_than_the_document_and_keeps_its_citations(replay):
    edit = replay["steps"][5]
    [change] = edit["arguments"]["edits"]
    assert edit["tokens"]["sent"] < edit["naive"]["tokens"]
    assert "<bond:cite" in change["new"] and "Fresh droppings in 3 rooms." in change["new"]


async def test_replay_keeps_what_the_edit_replaced(seeded, replay):
    """The folder keeps no old versions: the review before the edit lives on in the replay's graph and snapshots."""
    [before] = replay["steps"][3]["created"]
    [after] = replay["steps"][5]["created"]
    now = {v.id for v in await inspection.versions(seeded["case-002"])}
    assert before not in now and after in now
    assert before in {n["version"] for n in replay["steps"][3]["graph"]["nodes"]}
    detail = replay["snapshots"][f"/api/versions/{before}"]
    assert "Recommend accepting the case." in detail["content"] and "Fresh droppings" not in detail["content"]
    assert replay["snapshots"][f"/api/versions/{before}/citations"]


async def test_story_page_is_built_from_the_recorded_session(root, replay, tmp_path):
    out = tmp_path / "story.html"
    await story.build(root, out)
    page = out.read_text(encoding="utf-8")
    assert story.DATA_MARK not in page
    home = LocalWorkspaceRegistry(root)
    data = await story.story(home.open_workspace("case-002", readable_workspaces=[home.open_workspace("policies")]), replay)
    assert set(data["sources"]) == {"fax", "ledger", "inspection", "log", "policy"}
    fax = data["sources"]["fax"]
    assert fax["lines"][0]["text"] == "Housing Clinic Visit - 09/30/2026" and fax["lines"][0]["bold"]
    bitten = next(b for b in fax["blocks"] if "bitten once" in b["text"])
    line, column = bitten["where"][bitten["text"].index("bitten once")]
    assert fax["lines"][line]["text"][column:].startswith("bitten once")
    review = data["review"]
    assert review["refused"]["text"] in review["before"]["content"] and review["refused"]["issue"]
    assert {t["source"] for c in review["after"]["claims"] for t in c["targets"]} >= set(data["sources"])
    assert "Fresh droppings" in review["after"]["content"] and "Fresh droppings" not in review["before"]["content"]
    assert data["tokens"]["search"]["bond"] * 3 < data["tokens"]["search"]["naive"]
    assert data["tokens"]["edit"]["bond"] < data["tokens"]["edit"]["naive"]
