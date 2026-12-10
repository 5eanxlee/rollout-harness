# Development rollouts (design)

This page is a design. Nothing on it is built yet.

A development rollout runs a fresh agent on a subscription's sign-in, with no API key. The agent is a headless CLI,
such as `claude -p`, `codex exec`, `agy -p` or `grok -p`. It works in a sandbox that holds the task's environment,
through a small wrapper, because the CLI itself must run where its sign-in is. These runs are for development only.
They are not part of the dataset's records, and no monitor reports them.

## Why Harbor does not run them

Harbor runs the harness inside the task's container, with an API key in its environment. A subscription's sign-in
lives on one machine, in the CLI's own files, and cannot be copied into a container. So the CLI runs on the machine
that holds the sign-in, and the work happens in a sandbox elsewhere. The wrapper joins them: the agent's only way to
act is to run commands in its own sandbox and copy files out of it.

## Commands

```text
rollout-harness dev start  --model PROFILE TASK [--host MACHINE] [--runs N] [--name NAME] [--dry-run]
rollout-harness dev sh     ID 'COMMANDS'
rollout-harness dev get    ID PATH
rollout-harness dev status [NAME]
rollout-harness dev pull   NAME
rollout-harness dev check  NAME
rollout-harness dev grade  NAME
rollout-harness dev stop   NAME
```

### `dev start`

1. **Freeze the task.** Take its tracked files from a commit into a snapshot, as `run` does. Files kept outside version
   control are checked by size and hash against their store's listing.
2. **Build the environment image** on the sandbox machine from the frozen `environment/` folder. Check that the
   image's working directory matches the frozen environment, and that none of the task's tests or solution is in it
   beyond what the agent is meant to have.
3. **Start one sandbox per run**: `docker run -d --network none --cpuset-cpus <cores> --memory <task's memory>
   --user <agent user> -w <workdir> <image> sleep infinity`. Each sandbox gets cores of its own, as many as the
   task's CPUs, so that `nproc` inside gives the sandbox's count.
4. **Start a timer for each run** on the sandbox machine, detached from SSH. It takes copies of the work at set marks,
   a final copy at the task's own time limit, and then pauses the sandbox.
5. **Write the brief**: a short note on how to work through the wrapper, then the task's instruction unchanged.
6. **Start the CLI** for each run, from an empty folder outside every repository, with `env -i` and the flags that
   keep the operator's memory, settings, plugins and MCP servers out. The flags for each CLI are:
   `claude -p` with `--setting-sources project,local --strict-mcp-config` and tools allowed only for the run's own
   wrapper commands; `codex exec` with `--ignore-user-config --ignore-rules` and the default features turned off;
   `agy -p` with session-only `--settings`; `grok -p` with `--deny` rules.

`--dry-run` prints every command it would run, Docker's and the CLI's, and runs nothing. As with `run`, each command is
an ordinary one that can be run by hand.

### `dev sh` and `dev get`

These are the wrapper. They accept only the round's own run ids.

- `dev sh ID 'COMMANDS'` runs the commands in a fresh `bash -s` in the sandbox's working directory, as the agent's
  user, under a timeout. The commands travel on SSH's standard input, never on a command line.
- `dev get ID PATH` copies one file out of the sandbox into the run's own folder, and prints the local path, so the
  agent can open a picture or a file it made.

### `dev status`, `dev pull`, `dev stop`

`dev status` shows each run's phase: working, finished (the agent replied `finished`), at its limit, or ended on an
error, with its time so far. `dev pull` copies the runs' copies, transcripts and CLI output back. `dev stop` takes a
final copy, stops the sandboxes and the timers, and removes the images.

### `dev check`

Checks each run's confinement from its transcript: every shell command was the wrapper for the run's own id, and
every file it opened was its brief or a file it copied out. Anything else is listed for a person to count by hand.

### `dev grade`

Grades each run's final copy in the task's verifier image, with the task's tests, as Harbor's verifier would. The
result is written beside the run, in the same form as a Harbor trial's `verifier/` folder, so that `report` can read
it.

## The dataset file

Development profiles are separate from Harbor profiles, since they name a CLI and a sign-in rather than an endpoint
and a key:

```toml
[dev]
sandbox-host = "rollouts-1"       # where the sandboxes run; the CLI runs here
marks = [3600, 7200, 14400]      # seconds at which the timer takes a copy

[dev.profiles.opus]
cli = "claude"                    # claude, codex, agy or grok
model = "claude-opus-5-5"
effort = "max"

[dev.profiles.gpt]
cli = "codex"
model = "gpt-6.2-sol"
effort = "high"
```

`check` would report whether each CLI is installed and signed in, without reading its credentials.

## Records

Each run keeps, in `<jobs-dir>/<name>/<id>/`:

- `brief.md`, the brief as given;
- `run.jsonl` and `run.err`, the CLI's output;
- the CLI's own transcript, copied from its folder (`~/.claude/projects/`, `~/.codex/sessions/`,
  `~/.gemini/antigravity-cli/conversations/`, `~/.grok/sessions/`);
- `copies/<mark>/`, the copies the timer took, each with the hashes of the result files and the time it was taken;
- `verifier/`, once graded;
- `run.json`, the record, as for `run`.

A run's hours are counted from the timer's start to the start of its final copy.

## What stays out

- **The monitor.** Development runs are not part of the dataset's records, so they stay off its monitor.
- **API keys.** The runs use the subscription's sign-in. A run that needs a key is a Harbor run.
- **Sub-agents of an interactive session.** They carry the session's memory and tools, which no setting keeps out, so
  the tool does not offer them.

## Open questions

- Whether the CLI should run on the sandbox machine instead, with the sign-in copied there, to remove the SSH hop from
  every command. That would put a long-lived credential on a shared machine.
- How to resume a run after an API error with each CLI, and whether `dev start` should do it by itself.
- Whether `dev grade` should run the verifier through Harbor, with a job file whose agent is a no-op and whose tasks
  start from the final copy, so that grading stays Harbor's.
