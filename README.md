# rollout-harness

One tool for a dataset's Harbor rollouts: run them with any model, follow them, report on them and grade them again.
A dataset describes its rollouts in one file, `rollouts.toml`, and the tool turns each run into an ordinary Harbor
job file that plain `harbor run -c` can repeat.

The package also holds the agents its runs use: Harbor's own agents for Claude Code, Codex and the Antigravity CLI,
changed so that the harness is copied in from the host instead of installed from the network at setup.

- [Quick start](docs/quickstart.md): a dataset's first rollouts, step by step.
- [Concepts](docs/concepts.md): dataset files, profiles, names, snapshots, records, the monitor and runs on other
  machines.
- [Reference](docs/reference.md): every command, flag, setting, file and exit status.
- [Moving a dataset to the tool](docs/migration.md).
- [Development rollouts](docs/development-rollouts.md): a design, not built yet.

## What it does

```bash
rollout-harness run --model qwen my-task --k 4 --round r2       # build the job file and run Harbor
rollout-harness run --model opus my-task --dry-run              # print the job file; run nothing
rollout-harness run --model qwen my-task --host rollouts-1      # run on another machine over SSH
rollout-harness status --host rollouts-1                        # how the jobs there stand
rollout-harness pull --host rollouts-1 calib-r2-qwen-20261210-1433 --wait
rollout-harness report calib-r2-qwen-20261210-1433              # avg@k, pass@k, invalid runs, checks
rollout-harness regrade calib-r2-qwen-20261210-1433             # grade the trials again on their snapshot
rollout-harness check                                           # can this machine run the dataset's rollouts?
rollout-harness monitor enrol                                   # enrol this machine in the dataset's monitor
```

`rollouts` is a shorter name for the same command. Every command takes `--help` and `--json`, and returns an exit
status worth relying on.

A dataset file looks like this:

```toml
[pins]
harbor = "0.25.0"
tool = "0.3.0"
claude-code = "2.1.329"

[dataset]
tasks = ["tasks", "released"]
jobs-dir = "~/runs/jobs"

[defaults]
k = 4
snapshot = true

[profiles.opus]
model = "anthropic/claude-opus-5-5"
effort = "max"
disallowed-tools = ["WebSearch", "WebFetch"]

[profiles.qwen]
model = "qwen3.8-max-0902"
effort = "max"
endpoint = "dashscope"
```

The tool stays a thin layer over Harbor. Harbor builds the environments, runs the agents, enforces the network
rules, runs the verifiers and writes the records. The tool writes the job file, checks the machine, starts Harbor,
and reads the job folders afterwards. Every job file starts with the plain `harbor run` command that runs it again.

## Installing

Install it into Harbor's own uv tool environment, so that Harbor loads the agents by their `import_path` with no
`PYTHONPATH`, and the command is on `PATH`:

```bash
uv tool install harbor==0.25.0 \
  --with "rollout-harness @ https://github.com/5eanxlee/rollout-harness/releases/download/v0.3.0/rollout_harness-0.3.0-py3-none-any.whl" \
  --with-executables-from rollout-harness --force
```

`uv tool install` replaces Harbor's environment as a whole, so anything else installed with Harbor, such as a rollout
monitor's collector, has to be named again. `install.sh` does that: it reads what Harbor's environment holds, keeps it,
and adds this package, from a release, a wheel or a source folder:

```bash
./install.sh            # this checkout's version, from its GitHub release
./install.sh 0.3.0      # a released version
./install.sh dist/rollout_harness-0.3.0-py3-none-any.whl
```

On a machine that cannot reach GitHub, copy the release's wheel to it and install from the file.

## The agents

Whoever runs a task brings their own model and harness, often from the host. So nothing of the harness belongs in a
task: not in its image, and not in its network at setup.

Harbor's own integrations install a harness inside the task's container at setup, from the network, and some install
more than the harness. Harbor 0.25.0's `claude-code` and `codex` agents install Node.js and npm through the image's
package manager wherever they are missing. On an image without them, that adds some five hundred packages, a C
compiler among them, to the image the task was built and checked on.

Each agent here is Harbor's own, with that one step replaced. The host fetches the harness's build once per version and
platform, checks it against the release's own digest, keeps it in a cache, and copies it into the container. Harbor's
agent does all the rest: the command it runs, the logs and trajectory it records, its errors and timeouts. So the
container needs no network at setup, the image needs nothing for the harness but bash, and the job file opens the
model's endpoint alone, during the agent's run.

| Harness | `import_path` | Its build, fetched on the host | Checked by | Model endpoint |
|---|---|---|---|---|
| Claude Code | `rollout_harness.claude_code:ClaudeCode` | `downloads.claude.ai/claude-code-releases/<version>/<platform>/claude`, laid out as the native installer lays it out | the release manifest's SHA-256 | `api.anthropic.com` |
| Codex | `rollout_harness.codex:Codex` | npm's platform package `@openai/codex@<version>-linux-<arch>`, whose `vendor/<triple>/` folder, the native binary with its helpers, is unpacked to `/usr/local/lib/codex` and linked from `/usr/local/bin/codex` | the registry's SHA-512 | `api.openai.com` |
| Antigravity CLI | `rollout_harness.antigravity:AntigravityCli` | Google's release service, copied to `~/.local/bin/agy` as Harbor's `binary_path` branch copies it, without that branch's `apt-get install ca-certificates` | the release manifest's SHA-512 | `generativelanguage.googleapis.com` |

Each requires a fixed version (`kwargs: version`), which the dataset file's `[pins]` gives, and keeps the name of
Harbor's agent, so a trial's records read as any other's. The Antigravity CLI's model is named as `agy models` lists
it, such as `gemini-3.8-flash-medium`, since Harbor passes the name to it unchanged. Google's release service offers
only the Antigravity CLI's latest build, so a pinned version must be the latest when a host first fetches it; a host
that holds it in its cache keeps serving it.

The image needs `bash`, in which each harness runs its commands, `ca-certificates`, and for Codex's searches `ripgrep`.

A dataset whose runs need more of an agent, such as stopping the agent's processes when its run ends, subclasses these
agents rather than Harbor's, so that the harness still arrives from the host. Its profile names the subclass with
`agent` and the folder that holds it with `pythonpath`.

### The host's cache

Builds are kept in `$ROLLOUT_HARNESS_CACHE`, by default `~/.cache/rollout-harness/<harness>/<version>/<platform>/`,
under a lock so that trials starting together fetch a build once. Delete a folder to fetch its build again.
`rollout-harness fetch claude 2.1.283` fetches a build into the cache and prints its path, for scripts that copy the
harness into an image themselves.

## The documentation site and its MCP server

`python3 tools/site.py site` builds the documentation site's source from this README, `docs/`, `CHANGELOG.md` and
`CONTRIBUTING.md`, with `llms.txt`, `docs.json` and the MCP server. Once published, an assistant can search the
documentation through the server:

```bash
claude mcp add rollout-harness-docs -- uv run https://5eanxlee.github.io/rollout-harness/mcp.py
```

## Harbor's version

The tool and its agents are built for Harbor 0.25.0. The agents call its install helpers
(`_installed_claude_satisfies_version`, `_installed_codex_satisfies_version`, and the antigravity agent's
`binary_path`), and the reports read its records. Run the tests and the smoke test again before moving to another
Harbor release.

## Testing

- `uv run --no-project --with pytest --with pyyaml python -m pytest tests`: offline tests of every command, the
  dataset file, the reports, runs on another machine (over a stand-in for SSH), and the agents' fetching and caching.
- `smoke/run.sh <out dir> claude-code codex antigravity`, on an x86_64 machine with Docker and Harbor 0.25.0: each
  harness on probe tasks for Debian and Alpine, as root and as a user of their own. Every trial uses a deliberately
  invalid key, so it passes on the endpoint's refusal, with the harness's version reported and no package manager run
  at setup, and spends nothing.

## Versioning and releases

The release is `__version__` in `rollout_harness/__init__.py`, as semantic versioning gives it. A release is tagged
`v<version>`, and its wheel, built with `tools/build.sh`, is attached to the GitHub release of that tag, from which
machines install it. [CHANGELOG.md](CHANGELOG.md) says what changed in each.
