"""Register and call Bond's agent tools without a server or an agent-framework dependency.

Run with: uv run python examples/agent_tools.py
"""

import asyncio
import json
import tempfile
from typing import Any

from bond.folder import FolderBackend
from bond.sources import add_source
from bond.tools import INSTRUCTIONS, TOOLS
from bond.workspaces import FixedWorkspaces


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="bond-tools-") as directory:
        workspace = FolderBackend(directory, name="case").open_workspace()
        await add_source(workspace, "policy.md", b"Six weeks of written notice.")
        workspaces = FixedWorkspaces({"case": workspace})

        # Give INSTRUCTIONS to the agent. Register these definitions with your framework.
        definitions = {tool.name: tool for tool in TOOLS}
        handlers = {tool.name: tool.bind(workspaces) for tool in TOOLS}
        registration = [
            {"name": tool.name, "description": tool.description, "input_schema": tool.input_schema,
             "output_schema": tool.output_schema}
            for tool in TOOLS
        ]
        assert len(registration) == 6 and INSTRUCTIONS

        async def call(name: str, **arguments: Any) -> Any:
            result = await handlers[name](**arguments)
            return definitions[name].serialize_result(result)

        [match] = await call("search_text", workspace="case", phrases=["Six weeks of written notice."])
        written = await call(
            "write_document", workspace="case", document_name="notes.md",
            draft=f'<bond:cite kind="quote" from="{match["citation_handle"]}">{match["text"]}</bond:cite>',
        )
        assert written["status"] == "written" and written["source_chain_status"] == "supported"
        reading = await call("read_document", workspace="case", document_name="notes.md")
        assert reading["text"] == "Six weeks of written notice."
        print(json.dumps({"written": written, "document": reading}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
