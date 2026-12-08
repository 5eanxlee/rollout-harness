# rollout-harness

The agents our own Harbor runs use, so that a task holds nothing of any harness: its image has none, and its network
stays closed at setup. It is installed once on each machine that runs rollouts, into Harbor's own environment, and
datasets name the release they use; no dataset holds a copy.

## Why

A task is what a buyer receives, and a buyer runs their own model and harness, often from the host. So nothing of the
harness we use belongs in a task: the handbook's `standards/rollout-infrastructure.md` (Parity with Real Use) and
`standards/environments.md` (Policy by Phase, The Harness Is Not in the Image) keep it out of the image and out of the
task's network.

Harbor's own integrations install a harness inside the task's container at setup, from the network, and some install
more than the harness. Harbor 0.25.0's `claude-code` and `codex` agents install Node.js and npm through the image's
package manager wherever they are missing; on an image without them that adds some five hundred packages, a C compiler
among them, to the image the task was built and checked on.

Each agent here is Harbor's own, with that one step replaced. The host fetches the harness's build once per version and
platform, checks it against the release's own digest, keeps it in a cache, and copies it into the container. Harbor's
agent does all the rest: the command it runs, the logs and trajectory it records, its errors and timeouts. So the
container needs no network at setup, the image needs nothing for the harness but bash, and the job configuration opens
the model's endpoint alone, during the agent's run. Harbor does the same for the Antigravity CLI through that agent's
`binary_path` option; these agents do it for each harness, and pin its version.

## The Agents

| Harness | `import_path` | Its build, fetched on the host | Checked by | Model endpoint |
|---|---|---|---|---|
| Claude Code | `rollout_harness.claude_code:ClaudeCode` | `downloads.claude.ai/claude-code-releases/<version>/<platform>/claude`, laid out as the native installer lays it out | the release manifest's SHA-256 | `api.anthropic.com` |
| Codex | `rollout_harness.codex:Codex` | npm's platform package `@openai/codex@<version>-linux-<arch>`, whose `vendor/<triple>/` folder, the native binary with its helpers, is unpacked to `/usr/local/lib/codex` and linked from `/usr/local/bin/codex` | the registry's SHA-512 | `api.openai.com` |
| Antigravity CLI | `rollout_harness.antigravity:AntigravityCli` | Google's release service, copied to `~/.local/bin/agy` as Harbor's `binary_path` branch copies it, without that branch's `apt-get install ca-certificates` | the release manifest's SHA-512 | `generativelanguage.googleapis.com` |

Each requires a fixed version (`kwargs: version`) and keeps the name of Harbor's agent, so a trial's records read as
any other's. The Antigravity CLI's model is named as `agy models` lists it, such as `gemini-3.8-flash-medium`, since Harbor passes the name to it unchanged. Google's release service offers only the Antigravity CLI's latest build, so a pinned version must be the
latest when a host first fetches it; a host that holds it in its cache keeps serving it.

The image needs `bash`, in which each harness runs its commands, `ca-certificates`, and for Codex's searches `ripgrep`.
All three are among the handbook's universal utilities.

## Installing

Install it into Harbor's own uv tool environment, so that Harbor loads the agents by their `import_path` with no
`PYTHONPATH`, and the `rollout-harness` command is on `PATH`:

```bash
uv tool install harbor==0.25.0 \
  --with "rollout-harness @ https://github.com/5eanxlee/rollout-harness/releases/download/v0.2.0/rollout_harness-0.2.0-py3-none-any.whl" \
  --with-executables-from rollout-harness --force
```

`uv tool install` replaces Harbor's environment as a whole, so anything else installed with Harbor, such as the rollout
monitor's collector, has to be named again. `install.sh` does that: it reads what Harbor's environment holds, keeps it,
and adds this package, from a release, a wheel or a source folder:

```bash
./install.sh            # this checkout's version, from its GitHub release
./install.sh 0.2.0      # a released version
./install.sh dist/rollout_harness-0.2.0-py3-none-any.whl
```

On a machine that cannot reach GitHub, copy the release's wheel to it and install from the file.

## Using It in a Dataset

A dataset names the release its runs use, in its standards or its infrastructure's README, and its job configurations
name the agents, adding no host to the sandbox's network at setup:

```yaml
environment:
  type: docker                # no extra_allowed_hosts: nothing is fetched inside the container
agents:
  - import_path: rollout_harness.claude_code:ClaudeCode
    model_name: anthropic/claude-opus-5-5
    kwargs:
      version: "2.1.283"
    extra_allowed_hosts:
      - api.anthropic.com     # the model's endpoint, during the agent's run alone
    env:
      ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY}
```

A dataset whose runs need more of an agent, such as stopping the agent's processes when its run ends, subclasses these
agents rather than Harbor's, so that the harness still arrives from the host.

## Running Rollouts

`rollout-harness run` turns a job configuration into the job file for one run and starts `harbor run` from the
environment that holds the agents:

```bash
rollout-harness run -c internal/infra/harbor/qwen.yaml tasks/<task> --k 4 --name calib-qwen-1
rollout-harness run -c opus.yaml -c qwen.yaml --agent qwen tasks/<a> tasks/<b> --k 2 --live
rollout-harness run -c opus.yaml tasks/<task> -- --disable-verification     # flags after -- go to harbor run
```

It sets only what varies between runs, and leaves the rest to the configuration:

- **Tasks, name and folder**: the task folders given, `--name` (by default `run-<date>-<time>`) and `--jobs-dir` (by
  default the configuration's, or `~/runs/jobs`).
- **Attempts and concurrency**: `--k` and `--concurrent`, which defaults to `--k`. Unset, they are the configuration's.
- **Agents**: several configurations combine their agents, and `--agent` keeps those whose model name, name or import
  path contains its text.
- **Secrets**: the repository's `.env.local`, or a git worktree's main checkout's, is loaded as bash's `set -a; source`
  would load it; `--env-file` names another and `--no-env-file` loads none. The job file names variables, never their
  values, and a variable that the configuration needs but nothing sets stops the run before it starts.
- **Hosts**: Harbor checks allowed hosts before it expands variables, so each `${VAR}` among them is made literal, and a
  variable that holds a URL gives its hostname. `--agent-host` adds a host, or a `${VAR}` holding one, by name to every
  agent that already allows a host in its domain, such as a provider's workspace host beside its public names.
- **Options**: `--live` mounts the trial's folders for the rollout monitor's live view; `--max-turns` (a number, or
  `none`) and `--setup-timeout` override the agents' settings.
- **Checks**: Harbor's version, every agent's import, each task's `task.toml` and its name (`--require-version` refuses a
  name without `-v<n>`), unset variables that tasks name, and `--require <version>` for the dataset's pinned release.
  `--dry-run` writes the job file and has Harbor validate it, running nothing.

A dataset keeps only what is its own beside the command: its configurations, which configuration a task uses, and how it
reports a round.

## Checking a Machine

```bash
rollout-harness check [-c <job configuration>.yaml ...] [--require 0.2.0]
```

prints the installed release, Harbor's version and command, and the cache, and checks that every agent loads and that
each configuration's agents load, pin a version and open no host at setup.

## Fetching a Build

```bash
rollout-harness fetch claude 2.1.283 [--platform linux-x64]      # also codex, and agy (platform linux_amd64)
```

fetches a harness's build into the host's cache, checked as the agents check it, and prints its path, for scripts that
copy the harness into an image themselves, as a check of an environment does.

## The Host's Cache

Builds are kept in `$ROLLOUT_HARNESS_CACHE`, by default `~/.cache/rollout-harness/<harness>/<version>/<platform>/`, under a lock
so that trials starting together fetch a build once. Delete a folder to fetch its build again.

## Harbor's Version

The agents are built for Harbor 0.25.0 and call its install helpers (`_installed_claude_satisfies_version`,
`_installed_codex_satisfies_version`, and the antigravity agent's `binary_path`). Run the tests and the smoke test again
before moving to another Harbor release.

## Testing

- `uv run --no-project --with pytest --with pyyaml python -m pytest tests`: offline tests of the command and of the
  platform names, the digests, the cache and the extraction of each build.
- `smoke/run.sh <out dir> claude-code codex antigravity`, on an x86_64 machine with Docker and Harbor 0.25.0: each
  harness on probe tasks for Debian and Alpine, as root and as a user of their own. Every trial uses a deliberately
  invalid key, so it passes on the endpoint's refusal, with the harness's version reported and no package manager run
  at setup, and spends nothing.

## Versioning and Releases

The release is `__version__` in `rollout_harness/__init__.py`, as semantic versioning gives it. A release is tagged
`v<version>`, and its wheel, built with `uv build`, is attached to the GitHub release of that tag, from which machines
install it.
