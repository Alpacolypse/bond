"""The host decides whether and when an agent's checked draft becomes a version."""

import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import Field, ValidationError

from bond import ALLOW_UNCOVERED_CONTENT, Format, VersionId, WriteError
from bond.authoring import DocumentReadResult, DocumentSummary, ProvenanceTrace, SearchMatch, WriteRejected
from bond.tools import TOOLS, EditDocumentArgs, PreparedWrite, ToolError, WriteDocumentArgs, workspace_tools
from conftest import Log, ingest, local


def test_standard_write_models_match_the_direct_tools():
    for tool, original in zip(workspace_tools(), TOOLS, strict=True):
        if tool.hints.read_only:
            continue
        # The argument models also serve as the base schemas for custom tools.
        schema = tool.input_schema
        schema.pop("title", None)
        schema.pop("description", None)
        assert schema == original.workspace_input_schema


def test_shared_catalog_exposes_only_the_configured_inputs():
    tools = workspace_tools(formats={"markdown", "json"})
    for tool, original in zip(tools, TOOLS, strict=True):
        assert (tool.name, tool.hints) == (original.name, original.hints)
        schema = tool.input_schema
        Draft202012Validator.check_schema(schema)
        assert not {"workspace", "policy", "context", "formats"} & schema["properties"].keys()
        if tool.hints.read_only:
            assert schema == original.workspace_input_schema
        else:
            assert set(schema["properties"]) == set(original.workspace_input_schema["properties"])
    write = next(t for t in tools if t.name == "write_document")
    validator = Draft202012Validator(write.input_schema)
    valid = {"draft": "Hello", "format": "markdown"}
    assert validator.is_valid(valid)
    assert not validator.is_valid({**valid, "title": "Plan"})
    csv = {**valid, "format": "csv"}
    assert not validator.is_valid(csv)
    # Configuring one host must leave the default catalog untouched.
    default = next(t for t in workspace_tools() if t.name == write.name)
    assert Draft202012Validator(default.input_schema).is_valid(csv)
    with pytest.raises(ValueError):
        workspace_tools(formats=set())


async def test_hosts_invoke_the_same_tools_with_raw_or_extended_arguments(bond, monkeypatch):
    class NamedWrite(WriteDocumentArgs):
        title: str = Field(min_length=1)

    class ExplainedEdit(EditDocumentArgs):
        reason: str

    draft = {"document_name": "note.md", "draft": "Amber", "title": "Review"}
    validator = Draft202012Validator(NamedWrite.model_json_schema())
    assert validator.is_valid(draft)
    assert not validator.is_valid({**draft, "title": ""})
    with pytest.raises(ValidationError, match="title"):
        NamedWrite.model_validate({**draft, "title": ""})

    default = {t.name: t for t in workspace_tools()}
    tools = {t.name: t for t in workspace_tools(policy=ALLOW_UNCOVERED_CONTENT, formats={"markdown"})}
    write = tools["write_document"]
    request = NamedWrite.model_validate(draft)
    assert isinstance(await default["write_document"].invoke(bond, request), WriteRejected)
    with pytest.raises(ToolError, match="Invalid arguments"):
        await tools["edit_document"].invoke(bond, request)
    with pytest.raises(ToolError, match="Invalid arguments"):
        await tools["list_documents"].invoke(bond, request)
    with pytest.raises(ToolError, match="Invalid arguments: format"):
        await write.invoke(bond, NamedWrite.model_validate({**draft, "format": "json"}))

    def unexpected_validation(*args, **kwargs):
        pytest.fail("the host already validated this request")

    with monkeypatch.context() as patch:
        patch.setattr(WriteDocumentArgs, "model_validate", unexpected_validation)
        pending = await write.invoke(bond, request)
    assert isinstance(pending, PreparedWrite) and not pending.dry_run
    assert request.title == "Review"
    # A host field has no effect on the document or its provenance.
    assert pending == await write.invoke(bond, {"document_name": "note.md", "draft": "Amber"})
    assert await bond.find_document("note.md") is None
    original = await bond.save_version(pending.version)

    doc = await tools["read_document"].invoke(bond, {"document_name": "note.md"})
    assert isinstance(doc, DocumentReadResult)
    change = ExplainedEdit.model_validate({
        "base_version_handle": doc.version_handle, "edits": [{"old": "Amber", "new": "Gold"}],
        "dry_run": True, "reason": "Correction",
    })
    json_only = {t.name: t for t in workspace_tools(policy=ALLOW_UNCOVERED_CONTENT, formats={"json"})}
    with pytest.raises(ToolError, match="Cannot write markdown"):
        await json_only["edit_document"].invoke(bond, change)
    with pytest.raises(ToolError, match="Invalid arguments"):
        await write.invoke(bond, change)
    with monkeypatch.context() as patch:
        patch.setattr(EditDocumentArgs, "model_validate", unexpected_validation)
        updated = await tools["edit_document"].invoke(bond, change)
    assert isinstance(updated, PreparedWrite) and updated.dry_run
    assert change.reason == "Correction"
    assert updated.version.data == b"Gold" and updated.version.base_version_id == original
    assert await bond.resolve_version_id("note.md") == original


async def test_one_call_prepares_a_cited_write_and_an_edit_without_publishing(bond):
    tools = {t.name: t for t in workspace_tools()}
    await ingest(bond, "book.md", b"Amber")
    search = tools["search_text"]
    hits = await search.invoke(bond, {"phrases": ["Amber"]})
    assert isinstance(hits, list)
    [hit] = hits
    assert isinstance(hit, SearchMatch)
    tag = f'<bond:cite kind="quote" from="{hit.citation_handle}">Amber</bond:cite>'
    args = {"document_name": "note.md", "draft": tag}
    write = tools["write_document"]
    pending = await write.invoke(bond, args)
    assert isinstance(pending, PreparedWrite) and not pending.dry_run
    assert pending.version.data == b"Amber"
    assert await bond.find_document("note.md") is None
    with pytest.raises(TypeError, match="host"):
        write.serialize_result(pending)

    original = await bond.save_version(pending.version)
    read = tools["read_document"]
    doc = await read.invoke(bond, {"document_name": "note.md", "include_citation_markup": True})
    assert isinstance(doc, DocumentReadResult)
    serialized = read.serialize_result(doc)
    assert isinstance(serialized, dict) and serialized["version_handle"] == doc.version_handle
    trace = await tools["trace_provenance"].invoke(bond, {"citation_handle": doc.version_handle})
    assert isinstance(trace, ProvenanceTrace) and trace.status == "supported"
    edit = tools["edit_document"]
    changes = {"edits": [{"old": "Amber", "new": "Gold"}], "base_version_handle": doc.version_handle}
    refused = await edit.invoke(bond, changes)
    assert isinstance(refused, WriteRejected)
    assert edit.serialize_result(refused) == {"status": "refused", "issues": refused.issues}
    changes["edits"] = [{"old": "quote", "new": "paraphrase"}, {"old": "Amber", "new": "Gold"}]
    revised = await edit.invoke(bond, changes)
    assert isinstance(revised, PreparedWrite)
    assert revised.version.data == b"Gold" and revised.version.base_version_id == original
    assert await bond.resolve_version_id("note.md") == original

    # Another writer advances before the host commits this edit.
    newer = await write.invoke(bond, {**args, "draft": tag + "!", "base_version_handle": doc.version_handle})
    assert isinstance(newer, PreparedWrite)
    head = await bond.save_version(newer.version)
    with pytest.raises(WriteError):
        await bond.save_version(revised.version)
    assert await bond.resolve_version_id("note.md") == head


async def test_checked_json_and_dry_runs_reach_the_host_without_saving(log):
    tools = {t.name: t for t in workspace_tools(policy=ALLOW_UNCOVERED_CONTENT, formats={"json"})}
    write = tools["write_document"]
    args = {"draft": {"title": "Café"}}
    result = await write.invoke(log, {**args, "dry_run": True})
    assert isinstance(result, PreparedWrite) and result.dry_run
    assert result.version.format is Format.JSON and json.loads(result.version.data) == args["draft"]
    actual = await write.invoke(log, args)
    assert isinstance(actual, PreparedWrite) and actual.version == result.version and not actual.dry_run
    assert not await log.list_documents()
    # The preview is read-only. An edit can be checked there too.
    preview = await log.preview(result.version, VersionId("temp"))
    read = await tools["read_document"].invoke(preview, {"document_name": "temp"})
    assert isinstance(read, DocumentReadResult)
    edit = await tools["edit_document"].invoke(preview, {
        "edits": [{"old": "Café", "new": "Library"}], "base_version_handle": read.version_handle, "dry_run": True,
    })
    assert isinstance(edit, PreparedWrite) and edit.dry_run and edit.version.base_version_id == "temp"
    assert json.loads(edit.version.data) == {"title": "Library"}


async def test_native_json_array_preserves_nested_values(log):
    write = next(t for t in workspace_tools(policy=ALLOW_UNCOVERED_CONTENT) if t.name == "write_document")
    draft = [{"items": [None, True, 2, 1.5, "3"]}]
    pending = await write.invoke(log, {"draft": draft})
    assert isinstance(pending, PreparedWrite)
    assert pending.version.format is Format.JSON
    assert json.loads(pending.version.data) == draft


async def test_policy_and_format_limits_apply_even_when_inferred(bond):
    default = {t.name: t for t in workspace_tools()}
    assert isinstance(await default["write_document"].invoke(bond, {
        "document_name": "draft.md", "draft": "untagged",
    }), WriteRejected)
    tools = {t.name: t for t in workspace_tools(policy=ALLOW_UNCOVERED_CONTENT, formats={"markdown"})}
    book = await bond.write_version(
        '{"note":"Amber"}', [], format=Format.JSON, document_name="book.json", policy=ALLOW_UNCOVERED_CONTENT,
    )
    base = await tools["read_document"].invoke(bond, {"document_name": "book.json"})
    assert isinstance(base, DocumentReadResult)
    for args in [
        {"draft": {}, "document_name": "draft"},
        {"draft": "{}", "document_name": "draft.json"},
        {"draft": "{}", "base_version_handle": base.version_handle},
    ]:
        with pytest.raises(ToolError, match="Cannot write json"):
            await tools["write_document"].invoke(bond, args)
    with pytest.raises(ToolError, match="Cannot write json"):
        await tools["edit_document"].invoke(bond, {
            "base_version_handle": base.version_handle, "edits": [{"old": "Amber", "new": "Gold"}],
        })
    assert await bond.resolve_version_id("book.json") == book


async def test_arguments_are_validated_before_backend_access():
    class Unused(Log):
        async def read_manifests(self, version_ids):
            pytest.fail("invalid calls must be rejected before lookup")

    bond = Unused().open_workspace()
    tools = {t.name: t for t in workspace_tools(formats={"markdown"})}
    args = {"draft": "private", "base_version_handle": "1234"}
    for invalid in [
        {"metadata": {"title": "private"}}, {"title": "private"},
        {"draft": [{"value": object()}]},
        {"workspace": "private"}, {"policy": {}}, {"format": "json"}, {"publish": True},
    ]:
        with pytest.raises(ToolError, match="Invalid arguments") as exc:
            await tools["write_document"].invoke(bond, {**args, **invalid})
        assert "private" not in str(exc.value)
    with pytest.raises(ToolError, match="edits.0.new"):
        await tools["edit_document"].invoke(bond, {"edits": [{"old": "private"}], "base_version_handle": "1234"})


async def test_write_flags_require_json_booleans(bond):
    tools = {t.name: t for t in workspace_tools()}
    with pytest.raises(ToolError, match="dry_run"):
        await tools["write_document"].invoke(bond, {"draft": "Review", "dry_run": "no"})
    with pytest.raises(ToolError, match="edits.0.replace_all"):
        await tools["edit_document"].invoke(bond, {
            "base_version_handle": "1234", "edits": [{"old": "A", "new": "B", "replace_all": "yes"}],
        })


async def test_an_invocation_keeps_backend_errors_and_workspace_scope(tmp_path):
    failure = ValidationError.from_exception_data("Backend", [{"type": "missing", "loc": ("key",), "input": {}}])

    class Broken(Log):
        async def validate_write(self, prepared_version):
            raise failure

    tools = {t.name: t for t in workspace_tools(policy=ALLOW_UNCOVERED_CONTENT)}
    with pytest.raises(ValidationError) as error:
        await tools["write_document"].invoke(Broken().open_workspace(), {"draft": "Hi"})
    assert error.value is failure
    first, second = local(tmp_path / "first"), local(tmp_path / "second")
    await ingest(first, "book.md", b"Amber")
    listing = tools["list_documents"]
    listed = await listing.invoke(first, {})
    assert isinstance(listed, list) and len(listed) == 1
    assert isinstance(listed[0], DocumentSummary) and listed[0].document_name == "book.md"
    assert await listing.invoke(second, {}) == []
