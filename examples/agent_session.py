"""Record an agent's session with Bond's tools, for the viewer to replay step by step.

An agent works a new case, 002, from nothing but its sources: it lists the documents, searches the fax, the building's
maintenance portal export (a long source, mostly about other units) and the policy for what it needs, writes an intake review (refused once, for a sentence it didn't cite), searches again and
edits one line in, writes a JSON determination that cites the review, and traces the decision back to the fax page.

Every call is a real call through `bond.tools`, the catalog any agent framework registers, and its result is what
Bond returned; only the agent's choices are scripted, so the demo is the same every time. Each step records the
tokens that crossed the tool boundary (arguments sent, result received) next to what an agent without Bond would
have spent on the same step: reading whole documents instead of searching them, and writing the whole document
again instead of an edit. Tokens are estimated as one per four characters of JSON.

Run by examples/seed.py, which writes the session to <home>/replays/case-002.json; serve it with
bond view --home .bond-demo --replay .bond-demo/replays/case-002.json
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bond import Bond, ContentRef, VersionId, WholeVersionLocator, inspection
from bond.authoring import resolve_handle
from bond.http import viewer
from bond.tools import TOOLS
from bond.workspaces import FixedWorkspaces

WORKSPACE = "case-002"
REVIEW = "intake_review_case_002.md"
DETERMINATION = "determination_case_002.json"
FAX = "fax_case_002.reducto"
# The building's maintenance portal export: a long, synthetic source (fixtures/generate_portal_log.py), mostly about
# other units, as a system of record's sources are. Searching it costs what the agent needs; reading it costs all of it.
PORTAL = "maintenance_portal_case_002"
EXPENSES = "expenses_case_002"  # a CSV: what the tenant spent herself
INSPECTION = "inspection_case_002"  # a JSON record: the city's inspection
FORMAT = "bond.replay/1"

# How tokens are estimated: one per four characters, the usual rule of thumb for English and JSON.
CHARS_PER_TOKEN = 4

Record = dict[str, Any]  # a JSON object, as the replay records it

_TAGS = re.compile(r"</?bond:[^>]*>")


def tokens(value: Any | str) -> int:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def plain(draft: str) -> str:
    """A draft without its citation markup: what an agent with no citations to write would have written."""
    return _TAGS.sub("", draft)


@dataclass
class Session:
    """The case's tools, called and recorded one step at a time."""

    bond: Bond
    steps: list[Record] = field(default_factory=list)
    # What the viewer reads of each version the session wrote, as it was then: a folder keeps no old versions, so the
    # review the agent wrote before its edit is gone by the end, and the replay answers for it.
    snapshots: Record = field(default_factory=dict)
    read_whole: set[tuple[str, str]] = field(default_factory=set)  # (workspace, document) the agent without Bond read

    def __post_init__(self) -> None:
        workspaces = FixedWorkspaces({WORKSPACE: self.bond})
        self.handlers = {tool.name: tool.bind(workspaces) for tool in TOOLS}
        self.definitions = {tool.name: tool for tool in TOOLS}

    async def call(self, say: str, tool: str, **arguments: Any) -> Any:
        """Call a tool as the agent would, and record the step: what was sent, what came back, and what it cost."""
        sent: Record = {"workspace": WORKSPACE, **arguments}
        result = self.definitions[tool].serialize_result(await self.handlers[tool](**sent))
        naive_tokens, naive_what = await self.naive(tool, arguments, result)
        created = await self.created(result)
        for version in created:
            await self.snapshot(version)
        self.steps.append({
            "tool": tool,
            "say": say,
            "arguments": sent,
            "result": result,
            "tokens": {"sent": tokens(sent), "received": tokens(result)},
            "naive": {"tokens": naive_tokens, "what": naive_what},
            "created": created,
            # The graph after a write, which by the end may no longer hold what this step wrote.
            "graph": dict(await viewer.graph(self.bond)) if created else None,
            "refs": await self.refs(tool, result),
            "focus": focus(tool, result),
        })
        return result

    async def naive(self, tool: str, arguments: Record, result: Any) -> tuple[int, str]:
        """The same step for an agent without Bond: it reads whole files and writes whole files, and cites nothing."""
        match tool:
            case "search_text":
                names = sorted({(m["workspace"], m["document_names"][0]) for m in result} - self.read_whole)
                self.read_whole |= set(names)
                if not names:
                    return 0, "already read in full"
                texts = [await self.text(workspace, name) for workspace, name in names]
                return sum(tokens(t) for t in texts), "reads " + ", ".join(name for _, name in names) + " in full"
            case "write_document":
                draft = arguments["draft"]
                if result["status"] == "refused" or not self.wrote(arguments["document_name"]):
                    content = plain(draft) if isinstance(draft, str) else json.dumps(_values(draft), indent=2)
                    return tokens(content), "writes the whole document"
                return 0, "nothing stops the uncited sentence: it was written the first time"
            case "edit_document":
                if result["status"] != "written":
                    raise SystemExit(f"the edit failed: {result}")
                [name] = result["document_names"]
                return tokens(await self.text(WORKSPACE, name)), "writes the whole document again"
            case "trace_provenance":
                return 0, "no equivalent: nothing recorded where the words came from"
            case _:
                return tokens(arguments) + tokens(result), "the same"

    def wrote(self, name: str) -> bool:
        """Whether an earlier write of name was written (rather than refused)."""
        return any(s["tool"] == "write_document" and s["arguments"].get("document_name") == name
                   and s["result"]["status"] == "written" for s in self.steps)

    async def snapshot(self, version: str) -> None:
        """Keep what the viewer's drawer reads of a version, by the API route it reads it from."""
        v = VersionId(version)
        route = f"/api/versions/{version}"
        self.snapshots[route] = dict(await viewer.Summaries(self.bond).detail(await inspection.get_version(self.bond, v)))
        self.snapshots[route + "/citations"] = [
            dict(c) for c in await viewer.serialize_citations(self.bond, await self.bond.list_citations(v))]
        self.snapshots[route + "/annotations"] = dict(await viewer.claim_annotations(self.bond, v))

    async def text(self, workspace: str, name: str) -> str:
        bond = self.bond if workspace == WORKSPACE else next(
            b for b in self.bond.list_readable_workspaces() if b.workspace.name == workspace)
        version = await bond.resolve_version_id(name)
        text = await bond.read_text(ContentRef(version, WholeVersionLocator()))
        assert text is not None, f"{name} has no text of its own"
        return text

    async def created(self, result: Any) -> list[str]:
        """The version a write made, by its full id, for the viewer to add to the graph at this step."""
        if isinstance(result, dict) and result.get("status") == "written":
            return [(await resolve_handle(self.bond, result["version_handle"])).version_id]
        return []

    async def refs(self, tool: str, result: Any) -> dict[str, Record]:
        """Every handle the result gives, as the ref the viewer opens for it: the spans a search found or a trace
        walked, the version a write made."""
        if tool == "search_text":
            handles = [m["citation_handle"] for m in result]
        elif tool == "trace_provenance":
            handles = [span["citation_handle"] for span in result["spans"] if not span["unreachable"]]
        elif isinstance(result, dict) and result.get("status") == "written":
            handles = [result["version_handle"]]
        else:
            handles = []
        return {h: dict(await viewer.shown_ref(self.bond, await resolve_handle(self.bond, h))) for h in handles}


def focus(tool: str, result: Any) -> str | None:
    """The handle the viewer opens at a step: the match a search found that the agent cites, the version a write
    made, the span a trace ends at: a region of the fax's page."""
    if tool == "search_text" and result:
        return best(result)
    if tool == "trace_provenance" and result["spans"]:
        return result["spans"][-1]["citation_handle"]
    if isinstance(result, dict) and result.get("status") == "written":
        return result["version_handle"]
    return None


def _values(draft: Any) -> Any:
    """A JSON draft without its $bond wrappers."""
    if isinstance(draft, dict):
        if "$bond" in draft:
            return _values(draft.get("value"))
        return {k: _values(v) for k, v in draft.items()}
    if isinstance(draft, list):
        return [_values(v) for v in draft]
    return plain(draft) if isinstance(draft, str) else draft


def best(matches: list[Any], phrase: str | None = None, document: str | None = None) -> str:
    """The handle an agent would cite for phrase (in document, if given): a match whose support reaches a source, as a
    transcribed block of the fax does (a parse's whole-chunk text is unsourced), else the first."""
    found = [m for m in matches if (phrase is None or m["phrase"] == phrase)
             and (document is None or document in m["document_names"])]
    return next((m for m in found if m["source_chain_status"] == "supported"), found[0])["citation_handle"]


def cite(kind: str, handles: str | list[str], text: str) -> str:
    supports = handles if isinstance(handles, str) else " ".join(handles)
    return f'<bond:cite kind="{kind}" from="{supports}">{text}</bond:cite>'


def anchored(name: str, text: str) -> str:
    return f'<bond:anchor id="{name}">{text}</bond:anchor>'


def unsourced(text: str) -> str:
    return f'<bond:cite kind="unsourced">{text}</bond:cite>'


def cited(kind: str, handles: str | list[str], value: Any) -> Record:
    supports = handles if isinstance(handles, str) else " ".join(handles)
    return {"$bond": {"cite": {"kind": kind, "from": supports}}, "value": value}


FACTS = {
    "client": "Priya Natarajan",
    "problem": "Mice in the kitchen and bedroom, with droppings in the cabinets, for 5 weeks",
    "notice": "4 weeks of written notice (2 letters), a portal message",
    "bite": "The tenant's son was “bitten once” in September.",
    "deferred": "Pest control is included in the building's quarterly service, next scheduled for October.",
    "infestation": "Active rodent infestation in the kitchen and one bedroom",
    "code": "HC 14.1",
    "traps": "Electronic traps (2)",
    "amount": "31.98",
    "six_weeks": "at least 6 weeks of written notice",
    "threat": "a serious threat to health or safety",
}
# Where each fact is looked for, when the phrase alone would also be found elsewhere.
WHERE = {"code": INSPECTION, "infestation": INSPECTION, "traps": EXPENSES, "amount": EXPENSES}


async def record(bond: Bond) -> Record:
    """Run the agent's session over bond, the case-002 workspace (linked to the policies), and return the replay."""
    s = Session(bond)
    await s.call("See what the case holds", "list_documents")

    matches = await s.call("Find the facts the review needs, and the policy's criteria", "search_text",
                           phrases=list(FACTS.values()))
    h = {key: best(matches, phrase, WHERE.get(key)) for key, phrase in FACTS.items()}
    row = h["traps"].rsplit(":c", 1)[0]  # the whole row of the ledger the traps are on

    findings = "\n".join([
        f"# {cite('paraphrase', h['client'], 'Intake review: Priya Natarajan')}",
        "",
        f"## {unsourced('Findings')}",
        "",
        f"- {cite('paraphrase', h['problem'], 'Mice in the kitchen and bedroom for 5 weeks, with droppings in the cabinets.')}",
        f"- {cite('quote', h['bite'], anchored('bite', 'The tenant’s son was “bitten once” in September.'))}",
        f"- {cite('paraphrase', [h['infestation'], h['code']], anchored('inspection', 'The city inspector found an active rodent infestation and cited HC 14.1.'))}",
        f"- {cite('paraphrase', h['deferred'], 'The manager’s only reply put pest control off until October.')}",
        f"- {cite('paraphrase', row, 'She bought electronic traps herself, for')} ${cite('quote', h['amount'], '31.98')}.",
        "",
        f"## {unsourced('Conclusion')}",
        "",
        cite('paraphrase', [h['notice'], h['six_weeks']],
             'Written notice has lasted 4 weeks, short of the 6 weeks that policy IP-112 requires.') + " "
        + anchored('met', cite('paraphrase', ['#bite', '#inspection'],
                               'But an active infestation that has already bitten a child is')
                   + " " + cite('quote', h['threat'], 'a serious threat to health or safety') + "."),
        "",
    ])
    await s.call("Write the review. The recommendation is the agent's own, and cites nothing", "write_document",
                 document_name=REVIEW, draft=findings + "\nRecommend accepting the case.\n")
    written = await s.call("Rest the recommendation on the conclusion, and write again", "write_document",
                           document_name=REVIEW,
                           draft=findings + "\n" + cite("paraphrase", "#met", "Recommend accepting the case.") + "\n")

    gnaw = best(await s.call("Look for more evidence of spread", "search_text",
                             phrases=["Fresh droppings in 3 rooms."], document_name=FAX))
    edited = await s.call("Add one finding: a single edit, not the whole document again", "edit_document",
                          base_version_handle=written["version_handle"], edits=[{
                              "old": "with droppings in the cabinets.</bond:cite>",
                              "new": "with droppings in the cabinets.</bond:cite>\n- "
                                     + cite("quote", gnaw, "Fresh droppings in 3 rooms."),
                          }])

    review = await s.call("Find the review's conclusion, to cite in the determination", "search_text",
                          document_name=REVIEW, phrases=[
                              "Written notice has lasted 4 weeks, short of the 6 weeks that policy IP-112 requires.",
                              "But an active infestation that has already bitten a child is",
                              "Recommend accepting the case."])
    r = {m["phrase"]: best(review, m["phrase"]) for m in review}
    determination = {
        "client": cited("quote", h["client"], FACTS["client"]),
        "policy": cited("paraphrase", h["six_weeks"], "Intake Policy IP-112"),
        "criteria": [
            {"criterion": cited("quote", h["six_weeks"], FACTS["six_weeks"]),
             "met": cited("paraphrase", r[review[0]["phrase"]], False)},
            {"criterion": cited("quote", h["threat"], FACTS["threat"]),
             "met": cited("paraphrase", r["But an active infestation that has already bitten a child is"], True)},
        ],
        "decision": cited("paraphrase", r["Recommend accepting the case."], "accepted"),
    }
    decided = await s.call("Write the determination as JSON, citing the review", "write_document",
                           document_name=DETERMINATION, draft=determination)
    await s.call("Trace the decision back to its source", "trace_provenance",
                 citation_handle=decided["version_handle"] + "/decision")
    assert edited["status"] == "written"
    return {
        "format": FORMAT,
        "workspace": WORKSPACE,
        "title": "An agent works case 002 through Bond's tools",
        "tokens_per": f"{CHARS_PER_TOKEN} characters",
        "steps": s.steps,
        "snapshots": s.snapshots,
    }


def save(replay: Record, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(replay, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
