"""The public agent tool catalog, used directly without an MCP server."""

import inspect
import json
import subprocess
import sys

import pytest
from pydantic import ValidationError

from bond import ALLOW_UNCOVERED_CONTENT, Bond
from bond.authoring import AuthoringTools, WriteRejected, WriteSuccess
from bond.tools import INSTRUCTIONS, TOOLS, ToolError, instructions
from bond.workspaces import FixedWorkspaces
from conftest import Log, folder, ingest, local

DEFINITIONS = {tool.name: tool for tool in TOOLS}


def test_typed_agent_methods_match_the_tool_catalog():
    methods = {
        name for name, _ in inspect.getmembers(AuthoringTools, inspect.iscoroutinefunction)
        if not name.startswith("_")
    }
    assert methods == set(DEFINITIONS)


def test_catalog_describes_only_agent_arguments_and_json_results():
    assert set(DEFINITIONS) == {
        "list_documents", "read_document", "search_text", "trace_provenance", "write_document", "edit_document",
    }
    for tool in TOOLS:
        schema = tool.input_schema
        assert next(iter(schema["properties"])) == "workspace"
        assert "workspace" in schema["required"]
        assert not {"context", "workspaces", "policy"} & schema["properties"].keys()
        assert schema["additionalProperties"] is False
        assert tool.description
        assert tool.hints.read_only == (tool.name not in {"write_document", "edit_document"})
        json.dumps([schema, tool.output_schema])
        bound = tool.bind(FixedWorkspaces({}))
        assert inspect.isfunction(bound)
        assert set(inspect.signature(bound).parameters) == set(schema["properties"])
        assert bound.__name__ == tool.name and inspect.getdoc(bound) == tool.description
    assert DEFINITIONS["list_documents"].output_schema["type"] == "array"
    assert len(DEFINITIONS["write_document"].output_schema["anyOf"]) == 3
    formats = DEFINITIONS["write_document"].input_schema["properties"]["format"]["anyOf"][0]["enum"]
    assert set(formats) == {"markdown", "json", "csv", "tsv", "srg"}


def test_host_selected_workspace_is_absent_from_the_schema_and_handler(bond):
    for tool in TOOLS:
        schema = tool.workspace_input_schema
        generic = tool.input_schema
        assert schema["properties"] == {
            key: value for key, value in generic["properties"].items() if key != "workspace"
        }
        assert schema.get("required", []) == [key for key in generic["required"] if key != "workspace"]
        assert schema["additionalProperties"] is False
        run = tool.bind_workspace(bond)
        assert set(inspect.signature(run).parameters) == set(schema["properties"])
        assert "workspace" not in run.__annotations__ and "context" not in run.__annotations__


async def test_workspace_arguments_cannot_override_host_selection_or_policy(bond, tmp_path):
    other = local(tmp_path / "other")
    await ingest(other, "other.md", b"Other.")
    listing = DEFINITIONS["list_documents"]
    run = listing.bind_workspace(bond)
    assert await run() == []
    assert [d.document_name for d in await listing.bind_workspace(other)()] == ["other.md"]
    for key in ["workspace", "workspaces", "context", "policy"]:
        with pytest.raises(ToolError, match=f"{key}: Unexpected keyword argument"):
            await run(**{key: "other"})
    with pytest.raises(ToolError, match="doesn't link"):
        await run(source_workspace="other")
    bond.set_readable_workspaces([other])
    assert [d.document_name for d in await run(source_workspace="other")] == ["other.md"]
    bond.set_readable_workspaces([])
    with pytest.raises(ToolError, match="doesn't link"):
        await run(source_workspace="other")

    write = DEFINITIONS["write_document"].bind_workspace(bond, policy=ALLOW_UNCOVERED_CONTENT)
    with pytest.raises(ToolError, match="workspace: Unexpected keyword argument"):
        await write(workspace="other", document_name="note.md", draft="Note")
    assert await bond.list_documents() == []
    assert isinstance(await write(document_name="note.md", draft="Note"), WriteSuccess)
    assert await other.find_document("note.md") is None


@pytest.mark.parametrize("host_selected", [False, True])
async def test_json_tool_calls_search_write_read_trace_and_edit(bond, host_selected):
    await ingest(bond, "policy.md", b"Six weeks.")
    workspaces = FixedWorkspaces({"case": bond})
    handlers = {
        tool.name: tool.bind_workspace(bond) if host_selected else tool.bind(workspaces)
        for tool in TOOLS
    }

    async def call(name, **arguments):
        if not host_selected:
            arguments["workspace"] = "case"
        result = await handlers[name](**arguments)
        serialized = DEFINITIONS[name].serialize_result(result)
        assert json.loads(json.dumps(serialized)) == serialized
        return serialized

    assert await call("list_documents") == [
        {"document_name": "policy.md", "format": "markdown", "title": None, "is_source": True},
    ]
    [hit] = await call("search_text", phrases=["Six weeks."])
    draft = f'<bond:cite kind="quote" from="{hit["citation_handle"]}">Six weeks.</bond:cite>'
    refused = await call("write_document", document_name="refused.md", draft="Uncited words.")
    assert refused["status"] == "refused" and refused["issues"]
    assert await call("write_document", document_name="preview.md", draft=draft, dry_run=True) == {"status": "checked"}
    assert await bond.find_document("preview.md") is None
    written = await call("write_document", document_name="notes.md", draft=draft)
    assert written["status"] == "written" and written["source_chain_status"] == "supported"
    reading = await call("read_document", document_name="notes.md", include_citation_markup=True)
    assert reading["version_handle"] == written["version_handle"]
    trace = await call("trace_provenance", citation_handle=reading["version_handle"])
    assert trace["status"] == "supported" and not trace["truncated"]
    edited = await call("edit_document", base_version_handle=reading["version_handle"], document_name="notes.md", edits=[
        {"old": "</bond:cite>", "new": '</bond:cite> <bond:cite kind="unsourced">Review.</bond:cite>'},
    ])
    assert edited["status"] == "written" and edited["version_handle"] != written["version_handle"]
    assert (await call("read_document", document_name="notes.md"))["text"] == "Six weeks. Review."


async def test_listing_gives_titles_and_tells_sources_from_writes_without_reading_bytes():
    host = Log()
    bond = host.open_workspace()
    policy = await ingest(bond, "policy.md", b"Six weeks.")
    handlers = {tool.name: tool.bind(FixedWorkspaces({"case": bond})) for tool in TOOLS}
    [hit] = await handlers["search_text"](workspace="case", phrases=["Six weeks."])
    written = await handlers["write_document"](
        workspace="case", draft=f'<bond:cite kind="quote" from="{hit.citation_handle}">Six weeks.</bond:cite>',
    )
    assert isinstance(written, WriteSuccess)
    reads: list[object] = []
    read_contents = host.read_contents

    async def counted(version_ids):
        reads.append(version_ids)
        return await read_contents(version_ids)

    host.read_contents = counted  # ty: ignore[invalid-assignment]
    listed = await handlers["list_documents"](workspace="case")
    assert [(d.document_name, d.is_source) for d in listed] == [(policy[-12:], True), (written.document_names[0], False)]
    assert reads == []


async def test_listing_gives_the_hosts_title(bond):
    await ingest(bond, "policy.md", b"Six weeks.")
    folder(bond).retitle("policy.md", "Notice policy")
    [listed] = await DEFINITIONS["list_documents"].bind(FixedWorkspaces({"case": bond}))(workspace="case")
    assert listed.title == "Notice policy"


async def test_a_json_draft_can_be_the_json_itself(bond):
    write = DEFINITIONS["write_document"].bind(FixedWorkspaces({"case": bond}))
    draft = {"$bond": {"cite": {"kind": "unsourced"}}, "value": {"outcome": "approved", "rows": [1, 2]}}
    written = await write(workspace="case", document_name="summary", draft=draft)
    assert isinstance(written, WriteSuccess)
    reading = await DEFINITIONS["read_document"].bind(FixedWorkspaces({"case": bond}))(
        workspace="case", document_name="summary",
    )
    assert reading.format.value == "json" and json.loads(reading.text) == {"outcome": "approved", "rows": [1, 2]}
    with pytest.raises(ToolError, match="is JSON, not markdown"):
        await write(workspace="case", document_name="other.md", draft=draft, format="markdown")


@pytest.mark.parametrize(("name", "arguments", "reason"), [
    ("search_text", {"phrases": "sensitive-value"}, "phrases: Input should be a valid list"),
    ("search_text", {"phrases": ["sensitive-value"], "max_results_per_phrase_per_workspace": 0},
     "max_results_per_phrase_per_workspace: Input should be greater than or equal to 1"),
    ("edit_document", {"edits": [{"old": "sensitive-value"}], "base_version_handle": "base"}, "edits.0.new: Field required"),
    ("edit_document", {"edits": [{"old": "sensitive-value", "new": "", "replace_al": True}], "base_version_handle": "base"},
     "edits.0.replace_al: Unexpected keyword argument"),
    ("write_document", {"draft": {"rows": [object()]}}, "draft"),
    ("write_document", {"draft": "sensitive-value", "format": "sensitive-value"},
     "format: Input should be 'markdown', 'json', 'csv', 'tsv' or 'srg'"),
    ("write_document", {"draft": "sensitive-value", "policy": {"allow_uncovered_content": True}},
     "policy: Unexpected keyword argument"),
])
async def test_bad_json_arguments_fail_before_accessing_a_workspace(name, arguments, reason):
    class UnusedProvider:
        def list_workspace_names(self) -> list[str]:
            pytest.fail("invalid arguments must be rejected before workspace access")

        def open_workspace(self, name: str) -> Bond:
            pytest.fail("invalid arguments must be rejected before workspace access")

    with pytest.raises(ToolError) as error:
        await DEFINITIONS[name].bind(UnusedProvider())(workspace="case", **arguments)
    assert reason in str(error.value) and "sensitive-value" not in str(error.value)


async def test_workspace_access_is_resolved_again_after_binding(bond, tmp_path):
    await ingest(bond, "first.md", b"First.")
    offered = {"case": bond}
    bound = DEFINITIONS["list_documents"].bind(FixedWorkspaces(offered))
    assert [d.document_name for d in await bound(workspace="case")] == ["first.md"]
    offered.clear()
    with pytest.raises(ToolError, match="none yet"):
        await bound(workspace="case")
    replacement = local(tmp_path / "replacement")
    await ingest(replacement, "second.md", b"Second.")
    offered["case"] = replacement
    assert [d.document_name for d in await bound(workspace="case")] == ["second.md"]


async def test_the_host_binds_the_write_policy(bond):
    workspaces = FixedWorkspaces({"case": bond})
    write = DEFINITIONS["write_document"]
    default = await write.bind(workspaces)(workspace="case", draft="Uncited words.", document_name="default.md")
    assert isinstance(default, WriteRejected)
    relaxed = await write.bind(workspaces, policy=ALLOW_UNCOVERED_CONTENT)(
        workspace="case", draft="Uncited words.", document_name="relaxed.md",
    )
    assert isinstance(relaxed, WriteSuccess)
    assert [d.name for d in await bond.list_documents()] == ["relaxed.md"]


async def test_backend_validation_errors_are_not_reported_as_bad_arguments():
    failure = ValidationError.from_exception_data("Backend", [{"type": "int_parsing", "loc": ("row",), "input": "corrupt"}])

    class BrokenProvider:
        def list_workspace_names(self) -> list[str]:
            return ["case"]

        def open_workspace(self, name: str) -> Bond:
            raise failure

    with pytest.raises(ValidationError) as error:
        await DEFINITIONS["list_documents"].bind(BrokenProvider())(workspace="case")
    assert error.value is failure


def test_instructions_can_include_the_hosts_current_workspaces(bond, tmp_path):
    assert "<bond:cite" in INSTRUCTIONS and "source_workspace" in INSTRUCTIONS
    assert "No workspaces are available" in instructions(FixedWorkspaces({}))
    policies = local(tmp_path / "policies")
    bond.set_readable_workspaces([policies])
    assert instructions(FixedWorkspaces({"case": bond})).endswith("- 'case', links to: 'policies'\n")


def test_tool_catalog_import_and_schemas_need_no_optional_servers():
    script = '''
import importlib.abc
import sys

class NoServers(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"mcp", "mcp_types", "fastapi", "uvicorn"}:
            raise ImportError(f"optional server imported: {fullname}")

sys.meta_path.insert(0, NoServers())
from bond.tools import TOOLS, INSTRUCTIONS, workspace_tools
from bond.workspaces import FixedWorkspaces
assert INSTRUCTIONS
for tool in TOOLS:
    assert tool.input_schema and tool.output_schema
    tool.bind(FixedWorkspaces({}))
for tool in workspace_tools():
    assert tool.input_schema
'''
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True)
