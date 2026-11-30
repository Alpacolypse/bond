"""Bond for synchronous callers: scripts, notebooks, tests and command lines.

Bond is async: it reads its host by awaiting it (bond.host). Here each call runs on an event loop of its own, with
asyncio.run, and returns its result:

    from bond import sync

    bond = sync.Bond(folder.bond())
    bond.write_document("note", text, citations)
    sync.details.version(bond, v)
    sync.Tools(bond).search("written notice")
    sync.call(import_reducto, bond, pdf, parse, "fax")

Call these only where no event loop is running (asyncio.run refuses to start one inside another); code that has a
loop awaits Bond itself.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Callable, Coroutine, Iterable
from types import SimpleNamespace
from typing import Any, cast

from . import api, authoring
from . import details as _details
from .authoring import AGENT_POLICY
from .policies import Policy


def call[R](fn: Callable[..., Coroutine[Any, Any, R]], *args: Any, **kwargs: Any) -> R:
    """Run one of Bond's coroutine functions to its result, with any sync Bond or Tools among its arguments given
    as the async one it wraps."""
    return asyncio.run(fn(*(_inner(a) for a in args), **{k: _inner(v) for k, v in kwargs.items()}))


class _Sync:
    """Forwards to an async object: each coroutine method runs to its result, everything else is as it is."""

    def __init__(self, inner: Any):
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._inner, name)
        if not inspect.iscoroutinefunction(found):
            return found

        @functools.wraps(found)
        def blocking(*args: Any, **kwargs: Any) -> Any:
            return call(found, *args, **kwargs)

        return blocking

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)


class Bond(_Sync):
    """bond.api.Bond, each method run to its result."""

    _inner: api.Bond

    def __init__(self, inner: api.Bond):
        super().__init__(inner)

    def set_links(self, links: api.Links | Iterable[Bond] | Callable[[], Iterable[Bond]]) -> None:
        if callable(links):
            given = cast(Callable[[], Iterable[Any]], links)
            self._inner.set_links(lambda: [_inner(b) for b in given()])
        else:
            self._inner.set_links([_inner(b) for b in links])


class Tools(_Sync):
    """bond.authoring.Tools on a Bond, each tool run to its result."""

    def __init__(self, bond: Bond | api.Bond | authoring.Tools, policy: Policy = AGENT_POLICY):
        super().__init__(bond if isinstance(bond, authoring.Tools) else authoring.Tools(_inner(bond), policy))


def _wrapped(fn: Callable[..., Coroutine[Any, Any, Any]]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def blocking(*args: Any, **kwargs: Any) -> Any:
        return call(fn, *args, **kwargs)

    return blocking


# bond.details, each function run to its result.
details = SimpleNamespace(**{
    name: _wrapped(fn) if inspect.iscoroutinefunction(fn) else fn
    for name, fn in vars(_details).items() if not name.startswith("_") and callable(fn)
})


def _inner(value: Any) -> Any:
    if isinstance(value, _Sync):
        return value._inner
    if isinstance(value, list):
        return [_inner(v) for v in value]
    return value
