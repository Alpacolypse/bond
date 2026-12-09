"""Build the one-page story of what Bond is for, from the agent session the seed recorded.

The page is one picture to step through with a click or the arrow keys: a case's sources on the left, each drawn as
what it is (the fax's PDF page, drawn from the PDF's own text runs, a CSV ledger, a JSON record, Markdown), and on the right the review an agent writes
from them. Each sentence draws a thread to the exact span it rests on: a region of the page, a cell, a row, a JSON
value, a phrase. Nothing in it is mocked up: the sources are the case's, the review, its citations, the refusal and the
token counts are the recorded session's (examples/agent_session.py), and this script only lays them out.

Run after examples/seed.py: uv run python examples/story.py --home .bond-demo
It writes one self-contained HTML file (default: bond-story.html beside the home) to open in a browser.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import agent_session
from pypdf import PdfReader

from bond import Bond, ContentRef, WholeVersionLocator
from bond.local import LocalWorkspaceRegistry

TEMPLATE = Path(__file__).resolve().parent / "story_template.html"
POLICY = "policy_ip112"
FAX_PDF = "fax_case_002"
DATA_MARK = "/*STORY_DATA*/null"
# How much of the long maintenance log the page shows around the span cited: the rest is only counted.
LOG_BEFORE, LOG_AFTER = 420, 330

Record = dict[str, Any]


async def text(bond: Bond, name: str) -> str:
    for b in (bond, *bond.list_readable_workspaces()):
        if await b.find_document(name) is not None:
            content = await b.read_text(ContentRef(await b.resolve_version_id(name), WholeVersionLocator()))
            assert content is not None, f"{name} has no text of its own"
            return content
    raise KeyError(name)


async def raw(bond: Bond, name: str) -> bytes:
    return await bond.read_bytes(await bond.resolve_version_id(name))


def fax_page(pdf: bytes, parse: Record, page: int) -> Record:
    """A page of the fax as the PDF draws it, and the blocks OCR read on it.

    The lines are the page's own text runs, each where the PDF puts it (points from the top left), so the page can be
    drawn as it is. Each block has its box (0 to 1 from the top left) and, for every character OCR read, the line and
    column of the page that character is, so a span of the transcription lands on the glyphs it names. OCR's text is
    not quite the page's (a rejoined hyphen, a curly quote), hence the alignment.
    """
    sheet = PdfReader(io.BytesIO(pdf)).pages[page - 1]
    width, height = float(sheet.mediabox.width), float(sheet.mediabox.height)
    lines: list[Record] = []

    def run(content: str, _cm: Any, tm: Any, font: Any, size: float) -> None:
        if content.strip():
            lines.append({"x": float(tm[4]), "y": height - float(tm[5]), "size": float(size) * float(tm[0]),
                          "bold": "Bold" in str((font or {}).get("/BaseFont", "")), "text": content.rstrip("\n")})

    sheet.extract_text(visitor_text=run)
    blocks = []
    for c, chunk in enumerate(parse["result"]["chunks"]):
        for b, block in enumerate(chunk["blocks"]):
            box = block["bbox"]
            if box["page"] != page:
                continue
            top, bottom = box["top"] * height, (box["top"] + box["height"]) * height
            glyphs = [(n, col, ch) for n, line in enumerate(lines) if top <= line["y"] <= bottom + 2
                      for col, ch in enumerate(line["text"])]
            where: list[list[int] | None] = [None] * len(block["content"])
            drawn = "".join(ch for _, _, ch in glyphs)
            for m in SequenceMatcher(None, block["content"], drawn, autojunk=False).get_matching_blocks():
                for k in range(m.size):
                    where[m.a + k] = list(glyphs[m.b + k][:2])
            blocks.append({"pointer": f"/result/chunks/{c}/blocks/{b}/content", "text": block["content"],
                           "box": [box["left"], box["top"], box["width"], box["height"]], "where": where})
    return {"page": page, "pages": len(PdfReader(io.BytesIO(pdf)).pages),
            "width": width, "height": height, "lines": lines, "blocks": blocks}


def excerpt(content: str, spans: list[tuple[int, int]]) -> Record:
    """The part of a long text around the spans cited, cut at entry headings, and how much there is in all."""
    start = content.rfind("\n## ", 0, max(0, min(s for s, _ in spans) - LOG_BEFORE)) + 1
    end = content.find("\n## ", max(e for _, e in spans) + LOG_AFTER)
    end = len(content) if end == -1 else end
    return {"offset": start, "text": content[start:end], "length": len(content),
            "entries": content.count("\n## ")}


def claims(citations: list[Record], names: dict[str, str]) -> list[Record]:
    """A version's citations as the page draws them: the span claimed, its kind, and each support by source."""
    out = []
    for c in citations:
        targets = []
        for s in c["supports"]:
            targets.append({"source": names.get(s["name"], "self"), "locator": s["locator"], "text": s["text"]})
        out.append({"start": c["claim"]["start"], "end": c["claim"]["end"], "kind": c["kind"], "targets": targets})
    return out


def spent(steps: list[Record]) -> Record:
    """Tokens through Bond (sent and received) and by an agent that reads and writes whole files, over some steps."""
    return {"bond": sum(s["tokens"]["sent"] + s["tokens"]["received"] for s in steps),
            "naive": sum(s["naive"]["tokens"] for s in steps)}


async def story(bond: Bond, replay: Record) -> Record:
    steps = replay["steps"]
    listed, searched, refused, written, _, edited = steps[:6]
    assert refused["result"]["status"] == "refused" and edited["tool"] == "edit_document"
    # Each source by the key the page knows it by. The fax is cited through its transcription, a JSON parse whose
    # blocks each rest on a region of the page: the page draws the region.
    names = {agent_session.FAX: "fax", agent_session.EXPENSES: "ledger", agent_session.INSPECTION: "inspection",
             agent_session.PORTAL: "log", POLICY: "policy"}

    def version(step: Record) -> Record:
        [v] = step["created"]
        detail = replay["snapshots"][f"/api/versions/{v}"]
        return {"content": detail["content"], "claims": claims(replay["snapshots"][f"/api/versions/{v}/citations"], names)}

    before, after = version(written), version(edited)
    log = await text(bond, agent_session.PORTAL)
    log_spans = [(t["locator"]["start"], t["locator"]["end"]) for c in after["claims"] for t in c["targets"]
                 if t["source"] == "log"]
    parse = json.loads(await text(bond, agent_session.FAX))
    return {
        "task": "An agent reads a tenant's case file and decides: does legal aid take the case?",
        "tokens_per": replay["tokens_per"],
        "sources": {
            "fax": {"name": FAX_PDF, "format": "pdf", **fax_page(await raw(bond, FAX_PDF), parse, 2)},
            "ledger": {"name": agent_session.EXPENSES, "format": "csv",
                       "text": await text(bond, agent_session.EXPENSES)},
            "inspection": {"name": agent_session.INSPECTION, "format": "json",
                           "value": json.loads(await text(bond, agent_session.INSPECTION))},
            "log": {"name": agent_session.PORTAL, "format": "markdown", **excerpt(log, log_spans)},
            "policy": {"name": POLICY, "format": "markdown", "text": await text(bond, POLICY)},
        },
        "review": {"before": before, "after": after,
                   "refused": {"text": "Recommend accepting the case.", "issue": refused["result"]["issues"][0]}},
        "tokens": {
            "search": spent([listed, searched]),
            "write": spent(steps[:4]),
            "edit": {"bond": edited["tokens"]["sent"] + edited["tokens"]["received"],
                     "naive": edited["naive"]["tokens"]},
            "written": spent(steps[:6]),
        },
    }


def render(data: Record) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    assert DATA_MARK in template
    # "</" can't appear inside a script element.
    return template.replace(DATA_MARK, json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))


async def build(root: Path, out: Path) -> None:
    home = LocalWorkspaceRegistry(root)
    bond = home.open_workspace(agent_session.WORKSPACE, readable_workspaces=[home.open_workspace("policies")])
    replay = json.loads((root / "replays" / f"{agent_session.WORKSPACE}.json").read_text(encoding="utf-8"))
    out.write_text(render(await story(bond, replay)), encoding="utf-8")


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--home", dest="root", type=Path, default=Path(".bond-demo"),
                        help="the demo Bond home examples/seed.py wrote (default: .bond-demo)")
    parser.add_argument("--out", type=Path, help="the HTML file to write (default: bond-story.html beside the home)")
    args = parser.parse_args(argv)
    out = args.out or args.root.parent / "bond-story.html"
    await build(args.root, out)
    print(f"wrote {out}: open it in a browser, and step with a click or the arrow keys")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
