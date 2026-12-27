"""Ordered candidates for overlap queries on one version, shared by checking and tracing."""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from itertools import accumulate

from .locators import JsonLocator, Locator, PdfLocator, TextLocator, WholeVersionLocator, overlaps


class LocatorIndex[T]:
    """Narrow by path, page or interval, then apply the same overlap rules as a scan."""

    def __init__(self, entries: Iterable[tuple[Locator, T]]):
        self._entries = list(entries)
        self._whole: list[int] = []
        self._paths: dict[tuple[int, ...], list[int]] = {}
        self._pages: dict[int, list[int]] = {}
        spans = []
        for i, (loc, _) in enumerate(self._entries):
            if isinstance(loc, WholeVersionLocator):
                self._whole.append(i)
            elif isinstance(loc, JsonLocator):
                self._paths.setdefault(loc.position_path, []).append(i)
            elif isinstance(loc, PdfLocator):
                self._pages.setdefault(loc.page, []).append(i)
            elif isinstance(loc, TextLocator):
                spans.append((loc.start, loc.end, i))
        self._keys = sorted(self._paths)
        spans.sort()
        self._starts = [start for start, _, _ in spans]
        self._ends = list(accumulate((end for _, end, _ in spans), max))
        self._order = [i for _, _, i in spans]

    def _candidates(self, loc: Locator) -> Iterable[int]:
        if isinstance(loc, JsonLocator):
            path = loc.position_path
            for n in range(len(path)):
                yield from self._paths.get(path[:n], ())
            # Descendants of a path are contiguous in lexicographic order.
            for i in range(bisect_left(self._keys, path), len(self._keys)):
                key = self._keys[i]
                if key[:len(path)] != path:
                    break
                yield from self._paths[key]
        elif isinstance(loc, TextLocator):
            # No earlier interval ends after the query starts, even if spans nest.
            yield from self._order[bisect_right(self._ends, loc.start):bisect_left(self._starts, loc.end)]
        elif isinstance(loc, PdfLocator):
            yield from self._pages.get(loc.page, ())
        else:
            # A table row may intersect every column, and a whole version spans all claims.
            yield from range(len(self._entries))
            return
        yield from self._whole

    def matching(self, loc: Locator) -> list[T]:
        return [self._entries[i][1] for i in sorted(self._candidates(loc)) if overlaps(self._entries[i][0], loc)]
