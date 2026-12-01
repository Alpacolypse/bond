"""Moving implementations must preserve the identities exposed by existing public imports."""

from importlib import import_module


def test_public_import_paths_share_the_canonical_definitions():
    aliases = [
        ("bond", "Bond", "bond.engine", "Bond"),
        ("bond.api", "Bond", "bond.engine", "Bond"),
        ("bond.api", "ReadableWorkspaces", "bond.engine", "ReadableWorkspaces"),
        ("bond.host", "WorkspaceBackend", "bond.backend", "WorkspaceBackend"),
        ("bond.host", "VersionContent", "bond.backend", "VersionContent"),
        ("bond.host", "WriteValidator", "bond.backend", "WriteValidator"),
        ("bond.host", "SourceWriter", "bond.backend", "SourceWriter"),
        ("bond.derived", "parsed", "bond.parse_cache", "parsed"),
        ("bond.derived", "clear", "bond.parse_cache", "clear"),
        ("bond.support", "check_source_chains", "bond.source_chains", "check_source_chains"),
        ("bond.kinds", "validate_citation", "bond.citation_validation", "validate_citation"),
        ("bond.details", "locate_pointer", "bond.inspection", "locate_pointer"),
        ("bond.details", "citation_edges", "bond.workspace_queries", "citation_edges"),
        ("bond.manifest", "PreparedVersion", "bond.models", "PreparedVersion"),
        ("bond.manifest", "VersionRecord", "bond.models", "VersionRecord"),
        ("bond.manifest", "now", "bond.timestamps", "now"),
        ("bond.local.home", "LocalWorkspaceRegistry", "bond.local.workspace_registry", "LocalWorkspaceRegistry"),
        ("bond.authoring", "AuthoringTools", "bond.authoring.tools", "AuthoringTools"),
        ("bond.authoring", "Edit", "bond.authoring.models", "Edit"),
        ("bond.authoring.tools", "WriteSuccess", "bond.authoring.models", "WriteSuccess"),
        ("bond.authoring", "AGENT_POLICY", "bond.authoring.operations", "AGENT_POLICY"),
        ("bond.authoring.tools", "search_text", "bond.authoring.operations", "search_text"),
        ("bond.authoring.tools", "list_documents", "bond.authoring.operations", "list_documents"),
        ("bond.authoring.tools", "read_document", "bond.authoring.operations", "read_document"),
        ("bond.authoring.tools", "trace_provenance", "bond.authoring.operations", "trace_provenance"),
        ("bond.authoring.tools", "write_document", "bond.authoring.operations", "write_document"),
        ("bond.authoring.tools", "edit_document", "bond.authoring.operations", "edit_document"),
        ("bond.authoring.tools", "linked", "bond.authoring.operations", "linked"),
        ("bond.parsers", "ParsedDoc", "bond.parsers.base", "ParsedDoc"),
        ("bond.parsers", "JsonDoc", "bond.parsers.json", "JsonDoc"),
        ("bond.parsers", "LineContext", "bond.search_types", "LineContext"),
    ]
    for old_module, old_name, new_module, new_name in aliases:
        assert getattr(import_module(old_module), old_name) is getattr(import_module(new_module), new_name), (
            old_module, old_name, new_module, new_name,
        )
