"""The ways a command ends, each with its exit status, so that scripts and agents can rely on them.

    0  done as asked
    1  the command ran and found problems: `check` found some, or `report --check` found a threshold unmet
    2  refused before anything ran: the arguments, the dataset file, a task or a secret is wrong or missing
    3  this machine, or the one named by --host, cannot run it: Harbor, the agents, the collector or SSH
    4  Harbor ran and failed
"""

from __future__ import annotations

OK, PROBLEMS, REFUSED, NOT_READY, HARBOR_FAILED = 0, 1, 2, 3, 4


class Refusal(Exception):
    """A problem with the run's inputs, reported without a traceback (exit 2)."""

    code = REFUSED


class NotReady(Refusal):
    """The machine cannot run the command as it stands (exit 3)."""

    code = NOT_READY
