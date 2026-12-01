"""Write plans: a write decided, but not yet done.

Bond.plan_write checks a write against the workspace as it is and returns a WritePlan, or raises WriteError with
every issue, as the write itself would. Planning stores nothing. Bond.commit(plan) does the write: it hands the
plan's output to the workspace's host (Corpus.put), which keeps it and says its ref. So a caller can check a write
without doing it (an agent's dry run), or decide it in one step and do it in the next.

A plan lives in the process that made it, and only the Bond of its workspace commits it: commit refuses a plan
Bond's checks didn't make, since it doesn't check it again. A plan stays good: what it checked can't stop being
true, since refs never change what they name and checks read only the plan's own content and versions already kept
(unless the deployment stops linking to a workspace it cites in between).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .manifest import Output


@dataclass(frozen=True)
class WritePlan:
    """A checked write of one workspace: the output to hand its host.

    Made only by Bond.plan_write; commit refuses one made any other way."""

    workspace: str  # the workspace's id: a plan is committed only where it was made
    output: Output
    _seal: object = field(default=None, compare=False, repr=False)  # set by Bond's checks; see Bond.commit
