"""rollout-harness: the agents our own Harbor runs use, so that a task's image and network hold nothing of any harness.

Each agent is Harbor's own, with one step replaced: the harness is copied into the task's container from the host at
setup, never fetched inside it. Built for Harbor 0.25.0, whose agents' install helpers it calls.
"""

__version__ = "0.2.0"
HARBOR = "0.25.0"
