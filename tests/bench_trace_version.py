"""Run with PYTHONPATH=examples uv run python tests/bench_trace_version.py 50 200.

Twenty lines per page. Each line has a transcription and an assessment citing it internally.
Build a fresh in-memory document for each size. Clear the parse cache before the first trace.
"""

import asyncio
import io
import json
import sys
from time import perf_counter

from reportlab.pdfgen.canvas import Canvas

from bond import Citation, CitationKind, ContentRef, DraftRef, Format, JsonLocator, PdfLocator, VersionId, parse_cache
from conftest import Log


async def measure(pages: int) -> None:
    store = Log()
    bond = store.open_workspace()
    buffer = io.BytesIO()
    pdf = Canvas(buffer)
    rows = []
    for page in range(pages):
        for line in range(20):
            value = f"Page {page} line {line}"
            pdf.drawString(40, 800 - line * 24, value)
            rows.append([value, "High"])
        pdf.showPage()
    pdf.save()
    source = await store.add_source("catalog", buffer.getvalue(), Format.PDF)
    claims = []
    for i in range(len(rows)):
        page, line = divmod(i, 20)
        box = PdfLocator(page, (0.05, 0.02 + line * 0.03, 0.8, 0.04 + line * 0.03))
        text = JsonLocator((i, 0))
        claims.append(Citation(CitationKind.TRANSCRIPTION, text, [ContentRef(source, box)]))
        claims.append(Citation(CitationKind.ASSESSMENT, JsonLocator((i, 1)), [DraftRef(text)]))

    parse_cache.clear()
    start = perf_counter()
    pending = await bond.prepare_version(json.dumps(rows), claims, format=Format.JSON)
    version = VersionId("draft")
    preview = await bond.preview(pending, version)
    print(f"{pages} pages, {len(claims)} claims, prepare {perf_counter() - start:.3f}s")
    parse_cache.clear()
    for run in ("cold", "warm"):
        start = perf_counter()
        results = await preview.trace_version(version)
        elapsed = perf_counter() - start
        assert len(results) == len(claims)
        assert all(len(next(iter(row.origins.values()))) == 1 for row in results)
        print(f"  {run} trace {elapsed:.3f}s")


if __name__ == "__main__":
    for size in sys.argv[1:]:
        asyncio.run(measure(int(size)))
