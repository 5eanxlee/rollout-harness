# rollout-harness

The agents our own Harbor runs use, so that a task holds nothing of any harness: its image has none, and its network
stays closed at setup. Every dataset installs the same copy, as it installs the [RL task handbook](../rl-handbook).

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

## Using It in a Dataset

Install it, or upgrade it, from this folder:

```bash
~/RL-envs/rollout-harness/install.sh <dataset root>
```

This copies `rollout_harness/` into the dataset's `internal/harness/`, with a README that records the version and the commit.
The copy is never edited; it is replaced by installing again.

The dataset's job configurations name its agents, and add no host to the sandbox's network at setup:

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

Every run puts the installed copy on `PYTHONPATH`:

```bash
PYTHONPATH=internal/harness harbor run -c <job configuration>.yaml -p tasks/<task>
```

A dataset whose runs need more of an agent, such as stopping the agent's processes when its run ends, subclasses these
agents rather than Harbor's, so that the harness still arrives from the host.

## The Host's Cache

Builds are kept in `$ROLLOUT_HARNESS_CACHE`, by default `~/.cache/rollout-harness/<harness>/<version>/<platform>/`, under a lock
so that trials starting together fetch a build once. Delete a folder to fetch its build again.

## Harbor's Version

The agents are built for Harbor 0.25.0 and call its install helpers (`_installed_claude_satisfies_version`,
`_installed_codex_satisfies_version`, and the antigravity agent's `binary_path`). Run the tests and the smoke test again
before moving to another Harbor release.

## Testing

- `PYTHONPATH=. python3 -m pytest tests`: offline tests of the platform names, the digests, the cache and the
  extraction of each build.
- `smoke/run.sh <out dir> claude-code codex antigravity`, on an x86_64 machine with Docker and Harbor 0.25.0: each
  harness on probe tasks for Debian and Alpine, as root and as a user of their own. Every trial uses a deliberately
  invalid key, so it passes on the endpoint's refusal, with the harness's version reported and no package manager run
  at setup, and spends nothing.

## Versioning

`VERSION` holds the release, as semantic versioning gives it; each dataset's `internal/harness/README.md` records the
release and the commit it installed.
