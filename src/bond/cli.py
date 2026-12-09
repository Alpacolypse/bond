"""The bond command.

WorkspaceProvider live in a Bond home (bond.local): `bond create-workspace` makes one, `bond add-sources` adds files to it as sources,
`bond transcribe` writes the text of a source with none of its own (a PDF) as a document citing where it was read,
`bond link-workspace` lets one's documents cite another's, and `bond grant` lets an agent's server
configuration work in one. Those are a person's decisions; an agent gets none of these commands, only the
authoring tools `bond mcp` serves.

    bond create-workspace smith --folder ~/Cases/Smith                # a folder of files, as a workspace
    bond create-workspace jones                                       # a new folder in the Bond home
    bond add-sources smith fax.md notes.md                       # files, as sources, named after the files
    bond add-sources smith fax-v2.md --as fax.md --replace-existing        # replace a document's file
    bond transcribe smith report.pdf                     # its text, by a producer Bond runs: report.pdf.pypdf
    bond transcribe smith fax.pdf --producer reducto --producer-output-file fax.reducto.json   # a parse Reducto returned
    bond link-workspace smith --read-from criteria                        # smith's documents may cite criteria's
    bond grant smith --configuration desktop                        # bond mcp --configuration desktop may work in smith
    bond workspaces                                      # what the home holds, its links and grants

`bond view` serves workspaces to the viewer in a browser, read-only, on localhost. `bond mcp` serves them to an
agent over MCP (stdio): the authoring tools, for the workspaces named and the ones they link to.

    bond view                                                               # every workspace in the home
    bond view --workspace smith --workspace jones                           # some of them
    bond mcp --workspace smith --workspace jones                            # an agent's workspaces
    bond mcp --workspace smith --read-from policies                              # and a workspace it may cite too
    bond mcp --configuration desktop                                               # what a person granted desktop

WorkspaceProvider are folders, named in the Bond home (BOND_HOME, or --home). Serving never creates one; `bond create-workspace` does,
a person's decision.

The command serves the home's workspaces. A deployment on its own system of record gives Bond a backend
(docs/hosts.md) and serves its workspaces with bond.mcp.server.create_server or bond.http.server.create_app.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import ipaddress
import sys
import threading
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType

from . import inspection
from .engine import Bond
from .formats import spec
from .http.viewer import GRAPH_LIMIT
from .local import LocalWorkspaceRegistry
from .models import BondError, Format, VersionId
from .sources import SourceFile, add_sources, readable
from .workspaces import FixedWorkspaces, WorkspaceProvider


def main(argv: Sequence[str] | None = None) -> int:
    args = parse(argv)
    commands = {"view": run_view, "mcp": run_mcp, "create-workspace": run_new, "add-sources": run_add,
                "transcribe": run_transcribe, "link-workspace": run_link, "unlink-workspace": run_link,
                "grant": run_grant, "revoke": run_grant, "workspaces": run_workspaces}
    return commands[args.command](args)


def parse(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """The command line's arguments; exits with a usage message if they don't go together."""
    parser = argparse.ArgumentParser(prog="bond", description="Write documents with traceable citations.")
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("view", help="browse workspaces in the viewer", description=__doc__,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
    _workspace_arguments(view, required=False)
    view.add_argument("--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)")
    view.add_argument("--port", type=int, default=8000)
    view.add_argument("--graph-limit", type=int, default=GRAPH_LIMIT,
                      help=f"draw workspaces of up to this many versions whole (default: {GRAPH_LIMIT}); browse "
                           "larger ones")
    view.add_argument("--no-browser", action="store_true", help="don't open a browser")
    view.add_argument("--replay", type=Path, metavar="FILE",
                      help="a recorded agent session to replay over its workspace (examples/seed.py records one)")
    mcp = commands.add_parser("mcp", help="serve workspaces' authoring tools to an agent over MCP (stdio)",
                              description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _workspace_arguments(mcp, required=True).add_argument(
        "--configuration", dest="grants", metavar="NAME", help="serve the workspaces a person granted this configuration (in the view, or "
                                         "with bond grant), from the Bond home")
    mcp.add_argument("--read-from", dest="link", action="append", default=[], metavar="WORKSPACE",
                     help="a workspace the served ones link to, so their documents may cite its own, besides "
                          "their links in the home, by name (repeatable)")
    new = commands.add_parser("create-workspace", help="create a workspace in the Bond home")
    new.add_argument("workspace", help="its name")
    new.add_argument("--folder", type=Path, help="the folder it is: its files are its documents (default: a new "
                                                  "folder in the Bond home)")
    _home_argument(new)
    add = commands.add_parser("add-sources", help="add files to a workspace as sources")
    add.add_argument("workspace", help="a workspace in the Bond home, by name")
    add.add_argument("files", nargs="+", type=Path, metavar="FILE")
    add.add_argument("--as", dest="name", help="the document's name (default: the file's name); one file only")
    add.add_argument("--replace-existing", dest="update", action="store_true",
                     help="add a file whose name is taken in place of what it holds")
    _home_argument(add)
    transcribe = commands.add_parser("transcribe", help="write the text of a source with none of its own (a PDF), "
                                                        "so it can be cited")
    transcribe.add_argument("workspace", help="a workspace in the Bond home, by name")
    transcribe.add_argument("document", help="the source's document")
    transcribe.add_argument("--producer", dest="producer", metavar="PRODUCER",
                            help="pypdf (default: Bond reads the PDF's own text layer) or reducto (write a parse "
                                 "you ran, with --producer-output-file)")
    transcribe.add_argument("--producer-output-file", dest="output", type=Path, metavar="FILE",
                            help="read an existing producer output from this file instead of running extraction")
    transcribe.add_argument("--source-version-id", dest="source", metavar="VERSION",
                            help="with --producer-output-file: the version of the document the producer read (default: the "
                                 "one it holds now)")
    _home_argument(transcribe)
    for command, remove in (("link-workspace", False), ("unlink-workspace", True)):
        link = commands.add_parser(command, help="configure which workspace's documents may be read and cited")
        link.add_argument("workspace", help="the workspace whose documents may cite")
        link.add_argument("--read-from", dest="source", required=True,
                          help="the workspace they may cite (a policy library, say)")
        link.set_defaults(remove=remove)
        _home_argument(link)
    for command, remove in (("grant", False), ("revoke", True)):
        grant = commands.add_parser(command, help="configure an MCP server configuration's workspace access")
        grant.add_argument("workspace", help="a workspace in the Bond home")
        grant.add_argument("--configuration", dest="config", required=True,
                           help="the configuration, as given to bond mcp --configuration")
        grant.set_defaults(remove=remove)
        _home_argument(grant)
    list_documents = commands.add_parser("workspaces", help="list the workspaces in the Bond home, their links and grants")
    _home_argument(list_documents)
    args = parser.parse_args(argv)
    if args.command == "mcp" and args.grants and args.link:
        parser.error("--read-from goes with --workspace; in grant mode, workspaces cite what they link to in the home")
    return args


def _workspace_arguments(command: argparse.ArgumentParser, required: bool) -> argparse._MutuallyExclusiveGroup:
    where = command.add_mutually_exclusive_group(required=required)
    where.add_argument("--workspace", action="append",
                       help="a workspace in the Bond home, by name (repeatable)")
    _home_argument(command)
    return where


def _home_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument("--home", type=Path, help="the Bond home (default: BOND_HOME, or the platform's app data)")


def home_of(args: argparse.Namespace) -> LocalWorkspaceRegistry:
    return LocalWorkspaceRegistry(args.home) if args.home else LocalWorkspaceRegistry.default()


# --- a person's decisions ----------------------------------------------------------


def run_new(args: argparse.Namespace) -> int:
    """bond create-workspace: a workspace in the home, named as given."""
    try:
        home = home_of(args)
        folder = home.create(args.workspace, args.folder)
        print(f"created workspace {args.workspace!r}: the folder {folder}")
        return 0
    except BondError as e:
        print(f"bond create-workspace: {e}", file=sys.stderr)
        return 1


def run_add(args: argparse.Namespace) -> int:
    """bond add-sources: files into a workspace's folder as sources (bond.sources), each copied from where it is. Every
    file is checked before any is added."""
    try:
        if args.name and len(args.files) > 1:
            raise BondError("--as names one file; add the others separately")
        for f in args.files:
            if not f.is_file():
                raise BondError(f"not a file: {f}")
            readable(f.name)  # before reading any bytes
        files = [SourceFile(args.name or f.name, f.read_bytes()) for f in args.files]
        bond = home_of(args).open_workspace(args.workspace)
        workspace = bond.workspace.name
        try:
            result = asyncio.run(add_sources(bond, files, update=args.update))
        except BondError as e:
            hint = "; use --as for another name, or --replace-existing" if "already has a document" in str(e) else ""
            raise BondError(f"{e}{hint}") from None
        for f, done in zip(args.files, result.added, strict=True):
            print(f"added {f} to {workspace!r} as {done.name!r}" if done.added else
                  f"{done.name!r} in {workspace!r} already is {f}; nothing added")
        if result.note:
            print(result.note)
        for f in files:
            if not spec(readable(f.name)).supports_text_queries:
                print(f"  transcribe it with: bond transcribe {args.workspace} {f.name!r}")
        return 0
    except BondError as e:
        print(f"bond add-sources: {e}", file=sys.stderr)
        return 1


def run_transcribe(args: argparse.Namespace) -> int:
    """bond transcribe: a PDF's text, read here from its own text layer, or written from a Reducto parse of it."""
    from .importers import reducto, text_layer

    try:
        if args.producer not in (None, text_layer.PRODUCER, reducto.NAME):
            raise BondError(f"Bond knows producers {text_layer.PRODUCER} and {reducto.NAME}, not {args.producer!r}")
        if args.output is not None and args.producer is None:
            raise BondError("--producer-output-file is a producer's output: name the producer with --producer")
        if args.output is None and args.producer == reducto.NAME:
            raise BondError("Bond doesn't run Reducto: run it, and write its parse with --producer reducto --producer-output-file FILE")
        if args.source is not None and args.output is None:
            raise BondError("--source-version-id names the version a written output was read from: give the output with --producer-output-file")
        if args.output is not None and not args.output.is_file():
            raise BondError(f"not a file: {args.output}")
        return asyncio.run(_transcribe(args, home_of(args).open_workspace(args.workspace)))
    except BondError as e:
        print(f"bond transcribe: {e}", file=sys.stderr)
        return 1


async def _transcribe(args: argparse.Namespace, bond: Bond) -> int:
    from .importers import reducto, text_layer

    if args.source is not None:
        version = VersionId(args.source)
    elif (listed := await bond.find_document(args.document)) is not None:
        version = listed.version_id
    else:
        raise BondError(f"nothing in {bond.workspace.name!r} is named {args.document!r}")
    source = await bond.read_bytes(version)
    fmt = (await inspection.get_version(bond, version)).format
    if spec(fmt).supports_text_queries:
        raise BondError(f"{args.document!r} is {fmt.value}, which has text of its own: it is read, searched and "
                        "cited as it is, never transcribed")
    if args.output is not None and args.producer == reducto.NAME:
        producer, output = reducto.NAME, args.output.read_bytes()
        cited = reducto.build_citations(output, version)
    elif args.output is not None:
        producer, output = text_layer.PRODUCER, args.output.read_bytes()
        cited = text_layer.build_citations(output, version)
    else:
        producer = text_layer.PRODUCER
        output, cited = text_layer.extract_text_with_citations(source, version)
    name = f"{args.document}.{producer}"
    existing = await bond.find_document(name)  # bond transcribe is the only writer of its output documents
    written = await bond.write_version(output, cited, format=Format.JSON, document_name=name,
                               base_version_id=existing.version_id if existing else None)
    print(f"{name!r} already is this transcription; nothing written" if existing and existing.version_id == written
          else f"transcribed {args.document!r} as {name!r}")
    return 0


def run_link(args: argparse.Namespace) -> int:
    """bond link-workspace: let one workspace's documents in the home cite another's, or stop that."""
    try:
        home = home_of(args)
        if args.remove:
            changed = home.unlink(args.workspace, args.source)
            print(f"documents in {args.workspace!r} can no longer cite {args.source!r}" if changed else
                  f"{args.workspace!r} wasn't linked to {args.source!r}")
        else:
            changed = home.link(args.workspace, args.source)
            print(f"documents in {args.workspace!r} can cite {args.source!r}" + ("" if changed else " (already linked)"))
        return 0
    except BondError as e:
        print(f"bond link-workspace: {e}", file=sys.stderr)
        return 1


def run_grant(args: argparse.Namespace) -> int:
    """bond grant: let a server configuration's agent work in a workspace, or stop that; for hosts with no view."""
    try:
        home = home_of(args)
        if args.remove:
            changed = home.revoke(args.config, args.workspace)
            print(f"{args.config!r} can no longer work in {args.workspace!r}" if changed else
                  f"{args.config!r} couldn't work in {args.workspace!r}")
        else:
            changed = home.grant(args.config, args.workspace)
            print(f"{args.config!r} can work in {args.workspace!r}" + ("" if changed else " (already could)"))
        return 0
    except BondError as e:
        print(f"bond grant: {e}", file=sys.stderr)
        return 1


def run_workspaces(args: argparse.Namespace) -> int:
    """bond workspaces: the workspaces in the home, what each links to, and who may work in it."""
    try:
        home = home_of(args)
        names = home.list_workspace_names()
        if not names:
            print(f"no workspaces in {home.root}; create one with: bond create-workspace NAME")
        for name in names:
            notes = [f"links to: {', '.join(readable_workspaces)}" for readable_workspaces in [home.list_linked_workspace_names(name)] if readable_workspaces]
            notes += [f"granted to: {', '.join(grantees)}" for grantees in [home.grantees(name)] if grantees]
            print(name + (f"  ({'; '.join(notes)})" if notes else ""))
        return 0
    except BondError as e:
        print(f"bond workspaces: {e}", file=sys.stderr)
        return 1


# --- serving -----------------------------------------------------------------------


def run_view(args: argparse.Namespace) -> int:
    try:
        return serve(view_workspaces(args), args)
    except (BondError, ImportError) as e:
        print(f"bond view: {e}", file=sys.stderr)
        return 1


def view_workspaces(args: argparse.Namespace) -> FixedWorkspaces:
    """The workspaces bond view offers, by name: each --workspace given, or with none every workspace in the home,
    each with its links in the home. Nothing is created."""
    home = home_of(args)
    values = args.workspace or home.list_workspace_names()
    if not values:
        raise BondError(f"no workspaces in {home.root}; create one with bond create-workspace NAME")
    open_linked = home_opener(home)
    offered: dict[str, Bond] = {}
    for bond in [open_linked(value) for value in values]:
        if bond.workspace.name in offered:
            raise BondError(f"two workspaces given are named {bond.workspace.name!r}; the viewer names "
                            "workspaces by name")
        offered[bond.workspace.name] = bond
    return FixedWorkspaces(offered)


def serve(offered: WorkspaceProvider, args: argparse.Namespace) -> int:
    uvicorn = _require("uvicorn", "bond[view]")
    from .http.server import create_app

    if not _is_loopback(args.host):
        print(f"bond view: listening on {args.host}, not localhost. The viewer has no authentication: anyone who "
              "can reach it can read every offered workspace.", file=sys.stderr)
    url = f"http://{'localhost' if _is_loopback(args.host) else args.host}:{args.port}"
    replay = args.replay
    if replay is not None and not replay.is_file():
        raise BondError(f"no replay at {replay}")
    app = create_app(offered, graph_limit=args.graph_limit, replay=replay)
    print(f"Bond viewer on {url} (Ctrl-C to stop)")
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, (url,)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def run_mcp(args: argparse.Namespace) -> int:
    """bond mcp: serve the authoring tools over stdio, which carries the protocol, so problems go to stderr."""
    try:
        _require("mcp", "bond[mcp]")
        from .local.grants import GrantedWorkspaces
        from .local.grants import create_server as grant_server
        from .mcp.server import create_server
        from .mcp.view import packaged_view

        workspaces = mcp_workspaces(args)
        if isinstance(workspaces, GrantedWorkspaces):
            server = grant_server(workspaces, view=packaged_view())
        else:
            server = create_server(workspaces, view=packaged_view())
        server.run("stdio")
        return 0
    except (BondError, ImportError) as e:
        print(f"bond mcp: {e}", file=sys.stderr)
        return 1


def mcp_workspaces(args: argparse.Namespace) -> WorkspaceProvider:
    """The workspaces bond mcp serves, by name: each workspace the arguments name, linked to the workspaces it links
    to in the home and to every --read-from, or in grant mode what was granted.

    A workspace must already be in the home, since making one is a person's decision (bond create-workspace). Each is opened
    once, however often it's named.
    """
    if args.grants:
        from .local.grants import GrantedWorkspaces

        return GrantedWorkspaces(home_of(args), args.grants)
    open_linked = home_opener(home_of(args))
    extra = [open_linked(value) for value in args.link]
    served: dict[str, Bond] = {}
    for value in args.workspace:
        bond = open_linked(value, also=extra)
        name = bond.workspace.name
        if name in served:
            raise BondError(f"two workspaces given are named {name!r}; an agent names workspaces by name")
        served[name] = bond
    return FixedWorkspaces(served)


def home_opener(home: LocalWorkspaceRegistry) -> Callable[..., Bond]:
    """A function that opens a workspace in the home by name once, however often it is asked for. Each is linked to
    what it links to in the home, read at each call and opened when first needed; the first opening also links it
    to the workspaces given as also."""
    opened: dict[str, Bond] = {}

    def open_once(name: str, also: Sequence[Bond] = ()) -> Bond:
        if name not in opened:
            def list_linked_workspaces(name: str = name, also: tuple[Bond, ...] = tuple(also)) -> list[Bond]:
                return [*(open_once(n) for n in home.list_linked_workspace_names(name) if home.exists(n)), *also]
            opened[name] = home.open_workspace(name, readable_workspaces=list_linked_workspaces)
        return opened[name]

    return open_once


def _require(module: str, package: str) -> ModuleType:
    """Import a module that only some commands need, or say what to install."""
    try:
        return importlib.import_module(module)
    except ImportError:
        raise ImportError(f"this needs {module}; install it with: pip install '{package}'") from None


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:  # ipaddress only says a string isn't an address by raising
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


if __name__ == "__main__":
    sys.exit(main())
