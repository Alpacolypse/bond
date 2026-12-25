"""The MCP server: the authoring tools over the wire, as an agent's client sees them."""

from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Any

from mcp import Client
from mcp_types import TextContent

from bond import ALLOW_UNCOVERED_CONTENT, Bond, CitationKind, ContentRef, WholeVersionLocator, inspection
from bond.authoring import AuthoringTools
from bond.ids import ref_digest
from bond.mcp.server import create_server
from bond.tools import TOOLS
from bond.workspaces import WorkspaceProvider
from conftest import fixed, folder, ingest, local, written

FINDING = "No significant damage to other rooms."
CASE = "case-001"  # the name the server serves the bond fixture under


async def serve(workspaces: WorkspaceProvider, steps: Callable[[Client], Awaitable[Any]]) -> Any:
    """Run steps against a server over these workspaces through a client connected in-process."""

    async def run() -> Any:
        async with Client(create_server(workspaces)) as client:
            return await steps(client)

    return await run()


async def session(
    bond: Bond, steps: Callable[[Client], Awaitable[Any]], sources: Mapping[str, Bond] = MappingProxyType({}),
) -> Any:
    """Run steps against a server over one workspace, served as CASE, linked to sources."""
    bond.set_readable_workspaces(list(sources.values()))
    return await serve(fixed({CASE: bond}), steps)


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    """A tool's structured result; fails if the call was an error."""
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    content = result.structured_content
    assert content is not None
    return content.get("result", content)  # a list comes back wrapped


async def error(client: Client, tool: str, **arguments: Any) -> str:
    """The message of a call that fails."""
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    [message] = result.content
    assert isinstance(message, TextContent)
    return message.text


async def offered(client: Client) -> tuple[str | None, list[Any]]:
    """The server's instructions and the tools it offers."""
    return client.instructions, (await client.list_tools()).tools


async def test_the_server_offers_the_authoring_tools_and_says_how_to_cite(bond):
    instructions, tools = await session(bond, offered)
    assert instructions is not None
    assert sorted(t.name for t in tools) == ["edit_document", "list_documents", "read_document", "search_text", "trace_provenance", "write_document"]
    assert "<bond:cite" in instructions and "pass it on every call" in instructions
    assert "PDF" in instructions and "transcription" in instructions
    assert instructions.endswith(f"Workspaces you can work in:\n- {CASE!r}\n")
    by_name = {t.name: t for t in tools}
    # Every tool names the workspace it works in, first and required: the server remembers none.
    assert all(next(iter(t.input_schema["properties"])) == "workspace" for t in tools)
    assert all("workspace" in t.input_schema["required"] for t in tools)
    assert set(by_name["search_text"].input_schema["properties"]) == {"workspace", "phrases", "document_name", "within_handle", "max_results_per_phrase_per_workspace",
                                                                 "source_workspace"}
    assert list(by_name["read_document"].input_schema["properties"]) == ["workspace", "document_name", "source_workspace", "include_citation_markup"]
    assert all(by_name[n].annotations.read_only_hint for n in ("list_documents", "read_document", "search_text", "trace_provenance"))
    assert not by_name["write_document"].annotations.read_only_hint and not by_name["write_document"].annotations.destructive_hint


async def test_mcp_uses_the_public_tool_catalog(bond):
    _, offered_tools = await session(bond, offered)
    by_name = {tool.name: tool for tool in offered_tools}
    assert by_name.keys() == {tool.name for tool in TOOLS}
    for tool in TOOLS:
        published = by_name[tool.name]
        assert published.description == tool.description
        for key in ("properties", "required", "$defs"):
            assert published.input_schema.get(key) == tool.input_schema.get(key)
        assert published.annotations.read_only_hint == tool.hints.read_only
        assert published.annotations.destructive_hint == tool.hints.destructive
        assert published.annotations.idempotent_hint == tool.hints.idempotent


async def test_mcp_binds_the_hosts_policy_to_the_shared_tools(bond):
    async with Client(create_server(fixed({CASE: bond}), policy=ALLOW_UNCOVERED_CONTENT)) as client:
        result = await call(client, "write_document", workspace=CASE, draft="Uncited words.", document_name="note.md")
    assert result["status"] == "written"
    assert await bond.find_document("note.md") is not None


async def test_the_instructions_list_each_workspace_and_its_links_or_that_there_are_none_yet(bond, tmp_path):
    policies = local(tmp_path / "policies")
    instructions, _ = await session(bond, offered, {"policies": policies})
    assert instructions is not None and instructions.endswith(
        f"Workspaces you can work in:\n- {CASE!r}, links to: 'policies'\n")

    async def steps(client: Client):
        return client.instructions, await error(client, "list_documents", workspace=CASE)

    instructions, refused = await serve(fixed({}), steps)
    assert instructions is not None and "No workspaces are available to you yet." in instructions
    assert f"{CASE!r} isn't a workspace you can work in (you can in: none yet)" in refused


async def test_an_agent_finds_evidence_writes_reads_and_edits(bond, case):
    async def steps(client: Client):
        listed = await call(client, "list_documents", workspace=CASE)
        hits = await call(client, "search_text", workspace=CASE, phrases=[FINDING], document_name="fax_case_001.reducto")
        [hit] = [h for h in hits if h["source_chain_status"] == "supported"]  # not the parse's unsourced copies of its text
        quote = f'<bond:cite kind="quote" from="{hit["citation_handle"]}">{FINDING}</bond:cite>'
        refused = await call(client, "write_document", workspace=CASE, document_name="note", draft=f"{quote} Made up.")
        written = await call(client, "write_document", workspace=CASE, document_name="note", draft=quote)
        why = await call(client, "trace_provenance", workspace=CASE, citation_handle=hit["citation_handle"])
        plain = await call(client, "read_document", workspace=CASE, document_name="note")
        reading = await call(client, "read_document", workspace=CASE, document_name="note", include_citation_markup=True)
        edited = await call(client, "edit_document", workspace=CASE, document_name="note", base_version_handle=reading["version_handle"], edits=[
            {"old": "</bond:cite>", "new": '</bond:cite> <bond:cite kind="unsourced">Proceed.</bond:cite>'},
        ])
        return listed, hits, hit, refused, written, why, plain, reading, edited

    listed, hits, hit, refused, written, why, plain, reading, edited = await session(bond, steps)
    assert {"document_name": "fax_case_001.reducto", "format": "json", "title": None, "is_source": False} in listed
    assert {"document_name": "fax_case_001", "format": "pdf", "title": None, "is_source": True} in listed  # a PDF says so, so it's read through its transcription
    assert {h["source_chain_status"] for h in hits} == {"supported", "unsupported"}  # every match comes back, annotated
    assert hit["kinds"] == ["transcription"] and "provenance" not in hit
    assert hit["location_label"].startswith("page 2") and isinstance(hit["passage_handle"], str)
    assert refused["status"] == "refused" and "'Made up.'" in refused["issues"][0]  # nothing written, said in its terms
    assert written["status"] == "written" and written["source_chain_status"] == "supported"
    assert why["status"] == "supported" and why["issues"] == [] and not why["truncated"]
    assert [link["kind"] for s in why["spans"] for link in s["citations"]] == [
        "transcription", "source"]  # the OCR's text, read from a region of a page
    assert plain["version_handle"] == reading["version_handle"] == written["version_handle"] and hit["citation_handle"] in reading["text"]
    assert plain["text"] == FINDING and plain["evidence"] == []  # as it is: no tags, no handles
    assert edited["status"] == "written"
    assert edited["source_chain_status"] == "partially_supported"  # "Proceed." is unsourced
    version = (await bond.resolve_version_id("note"))
    assert await bond.read_text(ContentRef(version, WholeVersionLocator())) == f"{FINDING} Proceed."
    assert [c.kind for c in await bond.list_citations(version)] == [CitationKind.QUOTE, CitationKind.UNSOURCED]
    assert await bond.verify_provenance(version) == []


async def test_one_server_serves_several_workspaces_by_name_and_citing_stays_within_one(tmp_path):
    one = local(tmp_path / "case-001")
    two = local(tmp_path / "case-002")
    await ingest(one, "exam", b"Active drip.\n")
    await ingest(two, "exam", b"Floor dry.\n")

    async def steps(client: Client):
        [first] = await call(client, "search_text", workspace="case-001", phrases=["Active drip"])
        [second] = await call(client, "search_text", workspace="case-002", phrases=["Floor dry"])
        quote = f'<bond:cite kind="quote" from="{first["citation_handle"]}">Active drip</bond:cite>'
        here = await call(client, "write_document", workspace="case-001", document_name="note", draft=quote)
        there = await call(client, "write_document", workspace="case-002", document_name="note", draft=quote)
        gait = f'<bond:cite kind="quote" from="{second["citation_handle"]}">Floor dry</bond:cite>'
        other = await call(client, "write_document", workspace="case-002", document_name="note", draft=gait)
        elsewhere = await error(client, "trace_provenance", workspace="case-002", citation_handle=first["citation_handle"])
        unknown = await error(client, "read_document", workspace="case-003", document_name="exam")
        listed = {w: await call(client, "list_documents", workspace=w) for w in ("case-001", "case-002")}
        return client.instructions, here, there, other, elsewhere, unknown, listed

    instructions, here, there, other, elsewhere, unknown, listed = await serve(
        fixed({"case-001": one, "case-002": two}), steps)
    assert instructions is not None and "- 'case-001'\n- 'case-002'\n" in instructions
    assert here["status"] == "written" and here["source_chain_status"] == "supported"
    # A handle from one workspace names nothing in the other, so a write there can't cite it.
    assert there["status"] == "refused" and "names nothing" in there["issues"][0]
    assert other["status"] == "written" and other["source_chain_status"] == "supported"
    assert "names nothing" in elsewhere
    assert "'case-003' isn't a workspace you can work in (you can in: 'case-001', 'case-002')" in unknown
    assert all([d["document_name"] for d in list_documents] == ["exam", "note"] for list_documents in listed.values())
    assert await one.read_text(ContentRef((await one.resolve_version_id("note")), WholeVersionLocator())) == "Active drip"
    assert await two.read_text(ContentRef((await two.resolve_version_id("note")), WholeVersionLocator())) == "Floor dry"


async def test_workspaces_are_looked_up_on_each_call_so_one_granted_later_is_served(bond, case):
    workspaces: dict[str, Bond] = {}

    async def steps(client: Client):
        before = await error(client, "list_documents", workspace=CASE)
        workspaces[CASE] = bond  # granted while the server runs
        after = await call(client, "list_documents", workspace=CASE)
        return before, after

    before, after = await serve(fixed(workspaces), steps)
    assert "isn't a workspace you can work in" in before
    assert {"document_name": "fax_case_001.reducto", "format": "json", "title": None, "is_source": False} in after


async def test_a_call_that_cant_be_carried_out_is_an_error_the_agent_can_read(bond, case):
    async def steps(client: Client):
        return (
            await error(client, "read_document", workspace=CASE, document_name="nope"),
            await error(client, "read_document", workspace=CASE, document_name="fax_case_001"),
            await error(client, "search_text", workspace=CASE, phrases=[FINDING], within_handle="nothing@1-2"),
        )

    missing, pdf, bad_handle = await session(bond, steps)
    assert "no document is named 'nope'" in missing
    assert "'fax_case_001.reducto'" in pdf  # a PDF points to the documents that transcribe it
    assert "search_text()" in bad_handle


async def test_a_document_changed_outside_bond_is_explained_without_its_internals(bond, case):
    # A person edits a file Bond wrote: the version Bond checked is gone, and the agent is told so in its terms.
    content_hash = (await inspection.get_version(bond, case["fax"])).content_hash
    (folder(bond).root / "fax_case_001.reducto").write_text("{}")

    async def steps(client: Client):
        return await error(client, "read_document", workspace=CASE, document_name="fax_case_001.reducto")

    message = await session(bond, steps)
    assert "changed or removed" in message
    assert content_hash not in message and case["fax"] not in message and "blob" not in message


async def test_an_agent_cites_a_policy_in_a_linked_workspace_where_it_is(bond, tmp_path):
    policies = local(tmp_path / "policies")
    await ingest(policies, "policy/IP-112", b"# IP-112\n\nSix weeks of written notice.\n")

    async def steps(client: Client):
        listed = await call(client, "list_documents", workspace=CASE, source_workspace="policies")
        read = await call(client, "read_document", workspace=CASE, document_name="policy/IP-112", source_workspace="policies")
        [hit] = await call(client, "search_text", workspace=CASE, phrases=["Six weeks"])
        draft = f'<bond:cite kind="quote" from="{hit["citation_handle"]}">Six weeks</bond:cite>'
        written = await call(client, "write_document", workspace=CASE, document_name="note", draft=draft)
        return listed, read, hit, written

    listed, read, hit, written = await session(bond, steps, {"policies": policies})
    assert await bond.verify_provenance(await bond.resolve_version_id("note")) == []
    assert listed == [{"document_name": "policy/IP-112", "format": "markdown", "title": None, "is_source": True}]
    assert read["workspace"] == "policies" and "Six weeks" in read["text"]
    assert hit["workspace"] == "policies" and hit["document_names"] == ["policy/IP-112"]
    assert hit["source_chain_status"] == "supported" and hit["kinds"] == ["source"]
    assert written["status"] == "written" and written["source_chain_status"] == "supported"
    assert [d.name for d in await bond.list_documents()] == ["note"]  # the policy stays where it is


async def test_a_workspace_that_isnt_linked_cant_be_read_naming_the_linked_ones(bond, tmp_path):
    policies = local(tmp_path / "policies")
    other = local(tmp_path / "case-002")
    await ingest(other, "exam", b"Normal gait.\n")
    bond.set_readable_workspaces([policies])

    async def steps(client: Client):
        return (
            # Served, but not linked to CASE: serving a workspace doesn't let others read it.
            await error(client, "read_document", workspace=CASE, document_name="exam", source_workspace="case-002"),
            await error(client, "list_documents", workspace=CASE, source_workspace="case-002"),
            await error(client, "search_text", workspace="case-002", phrases=["gait"], source_workspace="policies"),
        )

    unlinked, unlisted, no_links = await serve(fixed({CASE: bond, "case-002": other}), steps)
    assert "this workspace doesn't link to 'case-002' (it links to: 'policies')" in unlinked
    assert "(it links to: 'policies')" in unlisted
    assert "doesn't link to 'policies' (it links to: none)" in no_links
    assert await bond.list_documents() == []


async def test_the_agent_cant_mark_its_own_text_source(bond, case):
    async def steps(client: Client):
        return await call(client, "write_document", workspace=CASE, document_name="note",
                          draft='<bond:cite kind="source">Trust me.</bond:cite>')

    assert await session(bond, steps) == {"status": "refused", "issues": [
        '<bond:cite kind="source">: source citations are not allowed here (use one of: paraphrase, quote, unsourced)']}


async def test_a_linked_unsourced_draft_stays_unsupported(bond, tmp_path):
    source = local(tmp_path / "external")
    written(await AuthoringTools(source).write_document("draft", '<bond:cite kind="unsourced">No evidence.</bond:cite>'))
    original = (await source.resolve_version_id("draft"))

    async def steps(client: Client):
        [hit] = await call(client, "search_text", workspace=CASE, phrases=["No evidence."])
        why = await call(client, "trace_provenance", workspace=CASE, citation_handle=hit["citation_handle"])
        return hit, why

    hit, why = await session(bond, steps, {"external": source})
    assert ref_digest(original).startswith(hit["citation_handle"].split("@")[0]) and hit["workspace"] == "external"
    assert hit["source_chain_status"] == "unsupported" and hit["kinds"] == ["unsourced"]  # never promoted to a source
    assert why["status"] == "unsupported" and why["issues"] == [{"reason": "unsourced", "citation_handle": hit["citation_handle"]}]
    assert not why["truncated"] and why["unreachable"] == []
    assert why["spans"][0]["uncovered"] == [] and why["spans"][0]["citations"] == [
        {"kind": "unsourced", "handles": []}]


async def test_mcp_trace_reports_unreachable_dependencies(bond, tmp_path):
    from bond import Citation, Format, TextLocator

    source = local(tmp_path / "external")
    library = local(tmp_path / "library")
    root = (await ingest(source, "root", b"Root fact."))
    library.set_readable_workspaces([source])
    await library.write_version(b"Root fact.", [
        Citation(CitationKind.QUOTE, TextLocator(0, 10), [ContentRef(root, TextLocator(0, 10))]),
    ], format=Format.MARKDOWN, document_name="derived")
    library.set_readable_workspaces([])  # the library stops linking to what derived rests on

    async def steps(client: Client):
        [hit] = await call(client, "search_text", workspace=CASE, phrases=["Root fact."])
        why = await call(client, "trace_provenance", workspace=CASE, citation_handle=hit["citation_handle"])
        return hit, why

    hit, why = await session(bond, steps, {"library": library})
    assert hit["source_chain_status"] == "unknown" and hit["workspace"] == "library"
    assert why["status"] == "unknown" and not why["truncated"] and why["unreachable"] == [root]
    assert why["spans"][-1]["citation_handle"] == root and why["spans"][-1]["uncovered"] == []


async def test_search_and_trace_report_support_over_mcp(bond):
    from bond import Format

    await ingest(bond, "source", b'{"x":"known"}', format=Format.JSON)
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("known")
    out = written(await tools.write_document("mixed", f'<bond:cite kind="quote" from="{hit.citation_handle}">known</bond:cite> '
                              '<bond:cite kind="unsourced">guess</bond:cite>'))
    assert out.source_chain_status == "partially_supported"

    async def steps(client: Client):
        [mixed] = await call(client, "search_text", workspace=CASE, phrases=["known guess"])
        why = await call(client, "trace_provenance", workspace=CASE, citation_handle=mixed["citation_handle"])
        bad_limit = await error(client, "trace_provenance", workspace=CASE, citation_handle=mixed["citation_handle"], max_display_spans=0)
        return mixed, why, bad_limit

    mixed, why, bad_limit = await session(bond, steps)
    assert mixed["source_chain_status"] == "partially_supported" and mixed["kinds"] == ["quote", "unsourced"]
    assert why["status"] == "partially_supported"
    assert [i["reason"] for i in why["issues"]] == ["unsourced"]
    assert "max_display_spans" in bad_limit
    # What a draft's handles point at says how well supported it is too.
    [evidence] = (await tools.read_document("mixed", include_citation_markup=True)).evidence
    assert evidence.kinds == [CitationKind.SOURCE] and evidence.source_chain_status == "supported"


async def test_a_missing_json_support_is_named_by_its_version_without_a_made_up_handle(bond, tmp_path):
    from bond import Citation, Format, JsonLocator, TextLocator

    source = local(tmp_path / "json-source")
    library = local(tmp_path / "library")
    original = (await ingest(source, "source", b'{"evidence":"fact"}', format=Format.JSON))
    library.set_readable_workspaces([source])
    await library.write_version(b"fact", [
        Citation(CitationKind.QUOTE, TextLocator(0, 4), [ContentRef(original, JsonLocator((0,)))]),
    ], format=Format.MARKDOWN, document_name="derived")
    library.set_readable_workspaces([])

    async def steps(client: Client):
        [hit] = await call(client, "search_text", workspace=CASE, phrases=["fact"])
        why = await call(client, "trace_provenance", workspace=CASE, citation_handle=hit["citation_handle"])
        return hit, why

    hit, why = await session(bond, steps, {"library": library})
    assert hit["source_chain_status"] == "unknown"
    assert why["status"] == "unknown" and {"reason": "unreachable", "citation_handle": original} in why["issues"]
    assert why["spans"][0]["citations"][0]["handles"] == [original] and why["unreachable"] == [original]
