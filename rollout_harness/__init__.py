"""rollout-harness: one tool for a dataset's Harbor rollouts, and agents that keep a task's image and network free of
any harness.

Each agent is Harbor's own, with one step replaced: the harness is copied into the task's container from the host at
setup, never fetched inside it. Built for Harbor 0.25.0, whose agents' install helpers it calls.
"""

__version__ = "0.3.0"
HARBOR = "0.25.0"
