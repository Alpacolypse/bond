"""The indexed coverage pass agrees with direct containment for whole JSON values."""

import itertools
import json

from bond import CitationKind, JsonLocator, Locator
from bond.importers import JsonValueCitation, build_json_citations
from bond.locators import contains
from bond.parsers.json import JsonDoc


def test_coverage_including_root_overlapping_subtrees_and_adjacent_siblings():
    raw = '{"a":[{"b":1,"c":false},{"b":2}],"d":[[],0,null,"","!"],"e":{"x":"ok"}}'
    doc = JsonDoc.parse(raw)
    assert isinstance(doc, JsonDoc)
    pointers = ["", "/a", "/a/0", "/a/0/b", "/a/1/b", "/d", "/d/4", "/e"]
    for size in range(4):
        for selection in itertools.combinations(pointers, size):
            result = build_json_citations(raw, [JsonValueCitation(CitationKind.SOURCE, p) for p in selection])
            covered = [c.subject for c in result[:size]]
            uncovered = [unit for unit in doc.claims() if not any(contains(c, unit) for c in covered)]
            assert [c.subject for c in result[size:]] == uncovered
            # The importer records punctuation. The word coverage policy exempts it.
            assert doc.gaps(covered) == [u for u in uncovered if doc.read_text(u) != "!"]


def test_ranges_stay_on_their_own_leaf_and_whole_values_take_precedence():
    doc = JsonDoc.parse('["one two three","one two three","one two three"]')
    assert isinstance(doc, JsonDoc)
    spans: list[Locator] = [JsonLocator((i,), (0, 3)) for i in range(3)]
    spans.extend([JsonLocator((0,), (4, 7)), JsonLocator((1,))])
    assert doc.gaps(spans) == [JsonLocator((0,), (8, 13)), JsonLocator((2,), (4, 13))]
    assert doc.gaps(spans, JsonLocator((2,), (0, 7))) == [JsonLocator((2,), (4, 7))]


def test_large_import_keeps_one_declaration_per_nonempty_value():
    count = 1000
    data = json.dumps([{"name": str(i), "unit": "each"} for i in range(count)])
    fields = [JsonValueCitation(CitationKind.SOURCE, f"/{i}/name") for i in range(count)]
    result = build_json_citations(data, fields)
    assert len(result) == 2 * count
    assert all(c.kind is CitationKind.UNSOURCED for c in result[count:])
    doc = JsonDoc.parse(data)
    assert isinstance(doc, JsonDoc)
    assert doc.gaps([c.subject for c in result]) == []
