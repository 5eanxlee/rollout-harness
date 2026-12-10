# Reference

This page lists every command, flag, setting, file and exit status of rollout-harness 0.3.0. The tool is also
installed as `rollouts`, a shorter name for the same command. [Concepts](concepts.md) explains why each part works
as it does.

## Commands

| Command | What it does |
|---|---|
| [`run`](#run) | Builds a Harbor job file for one run, checks the machine and starts `harbor run`. |
| [`regrade`](#regrade) | Grades a job's trials again with Harbor's `source_jobs`, using the job's snapshot of its tasks. |
| [`report`](#report) | Turns job folders into avg@k, pass@k, invalid runs, per-check tables and the dataset's thresholds. |
| [`status`](#status) | Shows how jobs stand, here or on another machine. |
| [`pull`](#pull) | Copies jobs and their records back from another machine. |
| [`check`](#check) | Checks that a machine can run the dataset's rollouts. |
| [`monitor`](#monitor) | Enrols a machine in the dataset's rollout monitor, or shows its collector's state. |
| [`fetch`](#fetch) | Fetches a harness's build into the host's cache. |
| [`version`](#version) | Prints the installed release. |

Every command takes `--help`. Most take `--json` and `--dataset`.

- **`--json`** prints one JSON value on standard output. Messages, warnings and Harbor's own output go to standard
  error. A refusal prints `{"error": "...", "exit": <status>}`.
- **`--dataset FILE`** names the dataset file. Without it, the tool uses `$ROLLOUTS_FILE`, or else the nearest
  `rollouts.toml` in the current folder or a folder above it.

## Exit status

| Status | Meaning |
|---|---|
| 0 | Done as asked. |
| 1 | `check` found a problem, or `report --check` found a threshold unmet. |
| 2 | Refused before anything ran: the arguments, the dataset file, the tasks or the secrets. Also argparse's usage errors. |
| 3 | This machine, or the one `--host` names, cannot run it: Harbor's release, the tool's release, an agent that does not load, the collector when the monitor is required, or SSH. |
| 4 | Harbor ran and failed. `run` and `regrade` return it when `harbor run` exits non-zero, and `run --validate` when Harbor rejects the job file. |
| 70 | An error in this tool. The traceback goes to standard error. |
| 130 | Interrupted. |

A trial that fails is not an error of the run. Harbor exits 0 when every trial ends, whatever the rewards, so `run`
does too. Read the rewards with `report`.

## `run`

```text
rollout-harness run [--model PROFILE ...] [TASK ...] [flags] [-- HARBOR FLAGS]
```

`run` has two modes.

- **With `--model`**, it reads the dataset file. Each `--model` adds one agent, built from a profile. This is the
  normal mode.
- **With `-c` and no `--model`**, it reads the job configurations given, as release 0.2.0 did. The dataset file is not
  needed. See [Job configurations without a dataset file](#job-configurations-without-a-dataset-file).

Flags after `--` go to `harbor run` unchanged, such as `-- --debug`.

### What runs

| Flag | Meaning |
|---|---|
| `TASK ...` | Task folders, or task identifiers. An identifier is a task folder's name, looked up in each of `dataset.tasks` in order. |
| `--model PROFILE` | A profile, by its table name (`opus`) or its model (`anthropic/claude-opus-5-5`, `claude-opus-5-5`). Repeat it to run several models in one job. If the dataset has one profile, it is the default. |
| `--effort EFFORT` | Replaces the profile's effort. It changes `reasoning_effort`, every `{effort}` in the profile's `env`, and the default name. |
| `-c, --config FILE` | With `--model`: an exception configuration, used in place of the profiles. Without `--model`: a job configuration to run; a second one adds its agents. |
| `--agent TEXT` | Without `--model`: keep only the agents whose `model_name`, `name` or `import_path` contains this text. |

### How many

| Flag | Meaning |
|---|---|
| `--k N` | Attempts of each task (`n_attempts`). Default: `defaults.k`. If the dataset sets no `k`, the flag is required. |
| `--concurrent N` | Trials at once (`n_concurrent_trials`). Default: `defaults.concurrent`, which is `--k` unless set. |

### Names and records

| Flag | Meaning |
|---|---|
| `--name NAME` | The job's name. Letters, digits, `.`, `_`, `+` and `-`. Default: `<kind>-[<round>-]<profiles>[-<effort>]-<YYYYmmdd>-<HHMM>`. Profiles are joined with `+`. The effort appears only when `--effort` differs from a profile's own. |
| `--kind {calib,qa,run}` | Starts the default name, so that runs of one kind group together. Default: `defaults.kind`, else `calib`. |
| `--round NAME` | The round, such as `r2` or `pilot`. It goes into the default name and the record. |
| `--family NAME` | The family. It goes into the record, and the snapshot keeps its tasks under a folder of this name, so that each trial's task path names the family. Default: `dataset.family`. |
| `--jobs-dir DIR` | Where jobs are kept. Default: `dataset.jobs-dir`, else `~/runs/jobs`. A relative path is from the current folder; in the dataset file it is from the dataset's root. |
| `--job-file FILE` | Where to write the job file. Default: `<jobs-dir>/<name>.job.yaml`. |

### Integrity

| Flag | Meaning |
|---|---|
| `--snapshot`, `--no-snapshot` | Run a copy of the tasks kept beside the job, for regrading. Default: `defaults.snapshot`. Neutral names and `--host` always take a snapshot. |
| `--neutral-names`, `--no-neutral-names` | Give the job's folder and its task folders names that say nothing about the tasks. Default: `defaults.neutral-names`. |
| `--require-version` | Refuse a task whose `[task].name` does not end in `-v<n>`. |
| `--require VERSION` | Refuse to run unless this release of rollout-harness is installed. |

### Environment

| Flag | Meaning |
|---|---|
| `--env-file FILE` | The secrets file. Default: `dataset.secrets`, else the repository's `.env.local` (or the main checkout's, from a git worktree). |
| `--no-env-file` | Load no secrets file. |
| `--agent-host HOST` | A host, URL or `${VAR}` to allow for every agent that already allows a host in the same domain. Repeatable. |
| `--live`, `--no-live` | Mount the trial's folders (`auto_mounting: true`), so that a monitor can show the run while it runs. `--no-live` also sets `auto_mounting: false`. Default: `defaults.live`. |
| `--monitor`, `--no-monitor` | Report this run to the dataset's monitor, by removing its `off-variable` from Harbor's environment, or keep the run off it, by setting that variable to its `off-value`. Default: `defaults.monitor`. Without a `[monitor]` table, both change nothing. |
| `--max-turns N` | Replace the agents' turn limit: a number, or `none` for no limit. |
| `--setup-timeout SEC` | Seconds allowed for each agent's setup (`override_setup_timeout_sec`). |

A dataset can lock some of these with `defaults.locked`. A locked flag is refused.

### Where and how

| Flag | Meaning |
|---|---|
| `--host HOST` | Run on this SSH host. See [Runs on another machine](#runs-on-another-machine). |
| `--remote-tool COMMAND` | The tool's command on that host. Default: `$ROLLOUT_HARNESS_REMOTE_TOOL`, else `rollout-harness`. |
| `--dry-run` | Print the job file, then comment lines on what the run would write. Write nothing, run nothing. |
| `--validate` | Have Harbor check the job file (`harbor run --dry-run`). Nothing runs. Exit 4 if Harbor rejects it. |

### What `run` checks

Before it starts Harbor, `run` refuses (exit 2) when:

- a task is missing, or has no `task.toml`;
- a task must carry a version and does not;
- `--k` is required and missing, or `--live` is not allowed for this profile or this `k`;
- a flag is locked by the dataset;
- the name is not a plain folder name;
- the job file or an agent names a variable that nothing sets;
- a job of the same name was started with a different job file;
- neutral names are on and the jobs folder's own path names a task.

It stops with exit 3 when the machine's Harbor or rollout-harness differs from `[pins]`, when an agent does not load,
or when the monitor is `"required"` and the collector is not ready.

It warns, and goes on, when a task's name does not start with its folder's name, when a `task.toml` reads a variable
that is unset and so empty, when a task that needs a GPU forces one trial at a time, and when the collector is not
ready.

### What `run` writes

For a job named `NAME` in the jobs folder `JOBS`:

| Path | What it is |
|---|---|
| `JOBS/NAME.job.yaml` | The Harbor job file. Its first lines are comments: the plain `harbor run` command that runs it again, and the variables it needs. |
| `JOBS/NAME.run.json` | The record: tool release, dataset, commit and whether the tasks had uncommitted changes, pins, profiles, models, effort, kind, round, family, tasks, snapshot, k, monitor, host, the variables' names (never values), the command, start and end times, and Harbor's exit status. |
| `JOBS/NAME.tasks/` | The snapshot, when there is one. `tasks.json` lists each task: id, name, source folder, folder in the snapshot, and a hash of its files. |
| `JOBS/NAME/` | Harbor's job folder, with a folder for each trial. |
| `JOBS/NAME.exit` | Harbor's exit status, written when it ends. |
| `JOBS/NAME.log`, `JOBS/NAME.pid` | For a run started with `--host`: Harbor's output, and the process that waits for it. |
| `JOBS/NAME.files/` | For a run started with `--host`: the dataset files the run needs (Compose overlays, Python paths). |

With neutral names, Harbor's folder is `JOBS/j<12 hex digits>`, and `JOBS/NAME` is a link to it.

`--json` prints, for a run here:

```json
{"job": "NAME", "job_dir": "...", "job_file": "...", "record": "...", "snapshot": "... or null", "harbor_exit": 0}
```

for a run on another machine:

```json
{"job": "NAME", "host": "HOST", "pid": 1234, "log": "...", "job_dir": "...", "secrets_sent": ["ANTHROPIC_API_KEY"]}
```

and for `--dry-run`:

```json
{"job_file": "...", "job": {...}, "text": "the job file as written", "record": {...}, "job_dir": "...", "warnings": []}
```

### Job configurations without a dataset file

Without `--model`, `run` works as it did in release 0.2.0:

```bash
rollout-harness run -c qwen.yaml tasks/my-task --k 4 --name calib-qwen-1
rollout-harness run -c opus.yaml -c qwen.yaml --agent qwen tasks/a tasks/b --k 2 --live
```

It sets the tasks, the name (default `run-<date>-<time>`), the jobs folder (the configuration's, else `~/runs/jobs`),
`--k`, `--concurrent`, `--live`, `--max-turns` and `--setup-timeout`, and leaves the rest to the configurations. The
job file is kept in the jobs folder, and `--dry-run` prints it.

## `regrade`

```text
rollout-harness regrade JOB [--tasks snapshot|current|FOLDER ...] [--name NAME] [--concurrent N] [--dry-run]
```

Writes a job file whose `source_jobs` is `[{action: regrade, type: local, path: <JOB's folder>}]` and runs it. Harbor
runs each task's verifier again on the trials' recorded artifacts. No model runs.

| Flag | Meaning |
|---|---|
| `JOB` | The job's folder, or its name in the jobs folder. |
| `--tasks snapshot` | The default. The tasks are the job's snapshot, as the trials ran them. When the job has no snapshot, the default uses the job's own task paths, with a note, and `--tasks snapshot` given explicitly is refused. |
| `--tasks current` | The tasks as the dataset holds them now, from the record's source folders. Use it to grade old trials with a changed verifier. |
| `--tasks FOLDER ...` | These task folders. |
| `--name NAME` | Default: `<JOB>-regrade-<YYYYmmdd>-<HHMM>`. |
| `--jobs-dir DIR` | Where the job is. Default: the dataset's, else `~/runs/jobs`. |
| `--concurrent N` | Trials graded at once. Default: Harbor's. |
| `--monitor`, `--no-monitor` | As for `run`. |
| `--dry-run` | Print the job file. Run nothing. |
| `--env-file`, `--no-env-file` | As for `run`. Missing variables are not refused, since most verifiers read none. |

Harbor regrades only tasks whose verifier runs separately (`[verifier] environment_mode = "separate"`). A task with a
shared verifier fails in Harbor, and `regrade` exits 4. A regrade of a job with neutral names gets a neutral folder too.

## `report`

```text
rollout-harness report JOB ... [--tau T] [--rule RULE ...] [--leading M] [--baseline M] [--check] [--out FILE]
```

Reads Harbor's job folders and prints, in Markdown or with `--json` as one object:

- for each task and model: avg@k over valid runs, pass@k, the runs, the invalid runs and why, and the scored runs
  that need review;
- for each task: a table of its checks, with each model's pass count, when the grader records checks;
- for each model: the mean avg@k, the pass@k rate and the invalid-run rate;
- the dataset file's thresholds, each with whether it holds.

A model run at more than one effort is reported as `model@effort`.

| Flag | Meaning |
|---|---|
| `JOB ...` | Job folders, or names in the jobs folder. Regrade jobs work too. |
| `--tau T` | The reward at which a run passes. Default: `report.tau`, else 1.0. |
| `--rule RULE` | An invalid-run rule. Repeatable. Default: `report.invalid`, else `environment` and `verifier`. |
| `--leading M`, `--baseline M` | The two models compared. Default: `report.leading`, `report.baseline`. |
| `--no-checks` | Leave out the thresholds. |
| `--check` | Exit 1 when a threshold is unmet. |
| `--jobs-dir DIR` | Where jobs given by name are. |
| `--out FILE` | Also write the report to this file (JSON with `--json`). |

### Invalid-run rules

An invalid run is left out of avg@k and pass@k and counted on its own.

| Rule | A run is invalid when |
|---|---|
| `environment` | Harbor's exception names the environment, the build, Docker, an image, a port, a dependency or the agent's setup. |
| `compose` | Harbor's exception names Docker Compose. |
| `credentials` | Harbor's exception is a missing credential, a bad model parameter, an authentication failure or an unknown model. |
| `verifier` | The verifier failed, wrote no reward, or reported its own fault (`verdict.json` `error`, or `reward-details.json` with `outcome: fault`). This rule always applies. |
| `harbor-error-policy` | Harbor 0.25.0's error policy holds the reward invalid: the sandbox failed, the provider failed, Harbor failed, or the trial was cancelled. |
| `provider-refusal` | The provider's content filter refused a request (`DataInspectionFailed`). |
| `other-model` | Another model served steps of the leading model's run, by the trajectory's `model_name`. |

A run that timed out is scored when the verifier still wrote a reward. Any other exception is scored and listed for
review, with a one-line reason read from the agent's log.

### Per-check results

`report` reads each run's checks from `verifier/ctrf.json`, a report in the Common Test Report Format: each test that
passed or failed. A run without one is read as other graders write their results:

1. `verifier/verdict.json` or `verifier/logs/verdict.json`: `groups` (name to true or false) and `checks` (`id`,
   `ok`);
2. `verifier/reward.json`: every entry whose value is 0 or 1 and that is not a summary such as `reward`.

### Thresholds

Each `[[report.checks]]` table has a `kind`, a `value` and, where needed, a `model` (profile name or model) and `at`.
`name` replaces the printed label. Values are compared at three decimals, as rewards are recorded.

| Kind | Holds when |
|---|---|
| `avg-at-most` | Every task's avg@k for `model` is at most `value`. |
| `pass-at-least` | Every task has a passing run of `model` (pass@k above zero). |
| `share-at-least` | At least `value` of the tasks have `model`'s avg@k at or above `at` (default 0.25). |
| `share-at-most` | At most `value` of the tasks have `model`'s avg@k at or below `at`, zeros included. |
| `gap-at-least` | The leading model's mean avg@k minus the baseline's is at least `value`. `leading` and `baseline` may be given in the check. |
| `invalid-at-most` | The invalid-run rate is at most `value`, for `model` or for every model. |

A check with no valid runs to judge holds neither way and does not fail `--check`.

## `status`

```text
rollout-harness status [JOB ...] [--jobs-dir DIR] [--limit N] [--host HOST]
```

Shows, for each job: its state, Harbor's exit status, trials finished out of those expected, and its folder. With no
job named, it lists the latest jobs started with this tool (20, or `--limit`).

| State | Meaning |
|---|---|
| `running` | The process that runs Harbor is alive. |
| `finished` | Harbor exited 0, or the job's `result.json` exists. |
| `failed` | Harbor exited non-zero. |
| `stopped` | The process is gone and left no exit status: the machine restarted, or it was killed. |
| `started` | Harbor's folder exists, with no process or exit status known. |
| `not started` | Nothing of the job exists yet. |

## `pull`

```text
rollout-harness pull --host HOST JOB ... [--wait] [--into DIR] [--jobs-dir DIR]
```

Copies from the host, for each job: Harbor's folder, the link to it, the job file, record, snapshot, log, exit status
and process file. `--wait` waits until no job named is running, checking every `$ROLLOUT_HARNESS_POLL` seconds
(default 60). `--jobs-dir` is the jobs folder there; `--into` is the one here. A pulled job reads like a local one:
`report`, `status` and `regrade` work on it.

## `check`

```text
rollout-harness check [-c FILE ...] [--require VERSION] [--monitor] [--jobs-dir DIR] [--host HOST]
```

Prints the tool's release, its package, Harbor's release and command, the cache and the machine. Then it checks:

- Harbor is installed beside the tool;
- the three agents load;
- each `-c` configuration's agents load, pin a version, and open no host at setup;
- the dataset file's pins match the machine's Harbor and tool (with `--host`, the dataset file here is compared with
  the other machine);
- each profile's agent loads, with the profile's Python paths;
- the collector of the monitor that the dataset's [`[monitor]`](#monitor-1) table describes, by each check the table
  turns on: its package installed in Harbor's environment, its startup hook present, the Harbor release among those
  it supports, its configuration holding an address and a token, its upload service running, the jobs folder among
  the folders it uploads from, its status command exiting 0, and its `off-variable` not set to off.

It exits 1 when it finds a problem. The collector's problems are warnings unless `--monitor` is given or the
dataset's `defaults.monitor` is `"required"`. With `--monitor` and no `[monitor]` table, the missing table is a
problem. `--json` prints the facts with `problems` and `warnings`. The collector's token is never read into the
output.

## `monitor`

```text
rollout-harness monitor enrol [--url URL] [--label NAME] [--host HOST] [--dry-run]
rollout-harness monitor status [--host HOST]
```

Both need a [`[monitor]`](#monitor-1) table in the dataset file, and refuse (exit 2) without one.

`monitor enrol` runs the table's `enrol` script with bash, on this machine or on `--host`:

```bash
bash -c "$ENROL" enrol URL LABEL
```

`$1` is the monitor's address: `--url`, else the variable `url-variable` names, from the secrets file. `$2` is
`--label`, or empty. The token is the variable `token-variable` names, from the secrets file. It travels on standard
input, never on a command line. With `token-via = "variable"`, the default, a line before the script reads it into
that variable and exports it. With `token-via = "stdin"`, the script reads the token from its own standard input, as
one line. `--dry-run` prints the script and the address, and runs nothing. Enrolling exits 3 when the script fails.

`monitor status` is `check --monitor`: it prints what `check` prints, and exits 1 when the collector has a problem.

## `fetch`

```text
rollout-harness fetch {claude,codex,agy} VERSION [--platform PLATFORM]
```

Fetches a harness's published build into the host's cache, checks it against the release's own hash, and prints its
path. The default platform is `linux-x64`, or `linux_amd64` for `agy`.

## `version`

Prints the release. With `--json`: `{"version": "0.3.0", "harbor": "0.25.0"}`, where `harbor` is the release the
tool is built for.

## The dataset file

A dataset keeps `rollouts.toml` at its root. Reading it checks every key, so a misspelt setting is refused. Paths are
from the dataset's root. Nothing in it is a secret: keys are named by their variables. See
[`examples/rollouts.toml`](../examples/rollouts.toml), [`examples/rollouts-isolated.toml`](../examples/rollouts-isolated.toml)
and the [migration guide](migration.md).

### `[pins]`

| Key | Meaning |
|---|---|
| `harbor` | Harbor's release. `run` and `check` refuse a machine with another. |
| `tool` | rollout-harness's release. Refused likewise. |
| `claude-code`, `codex`, `antigravity` | The harness's release, given to each agent as `kwargs.version`. Required for every harness a profile uses. |

### `[dataset]`

| Key | Default | Meaning |
|---|---|---|
| `name` | the folder's name | The dataset's name, in records and job files. |
| `family` | none | The default `--family`. |
| `tasks` | `["tasks"]` | Folders where task identifiers are looked up, in order. |
| `jobs-dir` | `"~/runs/jobs"` | Where jobs are kept. |
| `secrets` | `".env.local"` | The secrets file, loaded as `set -a; source` would load it. |
| `exceptions` | none | A pattern for a task's own job configuration, with `{task}` (the id) or `{task_dir}` (the folder, from the root), such as `records/{task}/config.yaml`. When every task given has the same file, it replaces the profiles' agents. |
| `neutral-words` | `[]` | Regular expressions that the jobs folder's path must not match when neutral names are on, besides the tasks' own ids and names. |

### `[defaults]`

| Key | Default | Meaning |
|---|---|---|
| `k` | none | Attempts of each task. Without it, `--k` is required. |
| `concurrent` | `"k"` | Trials at once, or `"k"` for the same as `k`. |
| `setup-timeout` | none | Seconds for each agent's setup. |
| `max-turns` | none | The agents' turn limit, or `"none"`. |
| `kind` | `"calib"` | The default `--kind`. |
| `require-task-version` | `false` | `true`, or a list of task folders whose tasks must be named `-v<n>`. |
| `snapshot` | `false` | Take a snapshot for every run. |
| `neutral-names` | `false` | Use neutral names for every run. |
| `sandbox-lifetime` | none | Seconds, or `"tasks"`: the largest agent plus verifier timeout of the tasks, plus 3600. Set as `environment.kwargs.sandbox_timeout_secs`. |
| `monitor` | `true` | `true`, `false`, or `"required"`, which stops a run when the collector is not ready and needs a `[monitor]` table. |
| `live` | `false` | The default `--live`. |
| `live-profiles` | any | The profiles allowed to run with `--live`. |
| `live-max-k` | any | The largest `k` allowed with `--live`. |
| `locked` | `[]` | Flags refused on the command line: any of `k`, `concurrent`, `max-turns`, `setup-timeout`, `live`, `effort`. |
| `gpu-tasks-alone` | `false` | Run one trial at a time when a task asks for a GPU. |

### `[job]`

Anything Harbor's job file takes, copied into every job file: `environment`, `verifier`, `retry`, and so on. The tool
sets the job's name, folder, tasks, attempts and concurrency itself, and adds the agents from the profiles.

### `[profiles.NAME]`

| Key | Default | Meaning |
|---|---|---|
| `model` | required | The model, as Harbor's `model_name` takes it. `--model` matches it, or its last part. |
| `harness` | `"claude-code"` | `claude-code`, `codex` or `antigravity`. |
| `effort` | none | `reasoning_effort`. |
| `endpoint` | the maker's API | Where the model is served. See [Endpoints](#endpoints). |
| `key` | the endpoint's | The variable that holds the key. |
| `base-url` | none | The endpoint's address, for `azure` and `custom`, or to replace DashScope's. May be `${VAR}`. |
| `agent` | the harness's agent | Another `import_path`, such as a dataset's own subclass of an agent here. |
| `pythonpath` | `[]` | Folders added to Harbor's `PYTHONPATH`, for an `agent` kept in the dataset. |
| `disallowed-tools` | none | Tools the harness refuses, such as `["WebSearch", "WebFetch"]`. |
| `max-turns` | the default's | The turn limit. |
| `setup-timeout` | the default's | Seconds for the agent's setup. |
| `hosts` | `[]` | Hosts to allow during the agent's run, besides the endpoint's. |
| `env` | `{}` | The agent's environment. `{effort}`, `{model}` and `{model_id}` are filled in; `${VAR}` is read by Harbor when the trial starts. |
| `kwargs` | `{}` | More agent options. |
| `host-env` | `{}` | Variables set in Harbor's own process, for Compose overlays. `{root}` is the dataset's root and `{jobs_dir}` the jobs folder. |
| `unset-env` | `[]` | Variables removed from Harbor's own process. |
| `compose` | `[]` | Compose files added as `environment.extra_docker_compose`. |
| `stage` | `[]` | Files copied into the jobs folder (mode 0644) before the run. |
| `files` | `[]` | Other dataset files the run reads, sent along by `--host`. |

### Endpoints

| Harness | `endpoint` | Allowed hosts | Agent environment |
|---|---|---|---|
| claude-code | `anthropic` (default) | `api.anthropic.com` | `ANTHROPIC_API_KEY` |
| claude-code | `dashscope` | `dashscope.aliyuncs.com`, `dashscope-intl.aliyuncs.com`, `*.maas.aliyuncs.com`, the base URL's host | `ANTHROPIC_BASE_URL` (default `${DASHSCOPE_ANTHROPIC_BASE_URL}`), `ANTHROPIC_API_KEY` from `DASHSCOPE_API_KEY` |
| claude-code | `bedrock` | `bedrock-runtime.${AWS_REGION}.amazonaws.com` | `CLAUDE_CODE_USE_BEDROCK=1`, `AWS_REGION`, `AWS_BEARER_TOKEN_BEDROCK` |
| claude-code | `vertex` | `aiplatform.googleapis.com`, `oauth2.googleapis.com` | `CLAUDE_CODE_USE_VERTEX=1`, `CLOUD_ML_REGION`, `ANTHROPIC_VERTEX_PROJECT_ID` |
| claude-code | `foundry` | `${ANTHROPIC_FOUNDRY_RESOURCE}.services.ai.azure.com` | `CLAUDE_CODE_USE_FOUNDRY=1`, `ANTHROPIC_FOUNDRY_RESOURCE`, `ANTHROPIC_FOUNDRY_API_KEY` |
| claude-code | `custom` | the base URL's host | `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` |
| codex | `openai` (default) | `api.openai.com` | `OPENAI_API_KEY` |
| codex | `azure` | the base URL's host | the key (default `AZURE_OPENAI_API_KEY`), and a Codex model provider: `responses` wire API, no websockets |
| codex | `custom` | the base URL's host | the key (default `OPENAI_API_KEY`), and a Codex model provider |
| antigravity | `gemini` (default) | `generativelanguage.googleapis.com` | `GEMINI_API_KEY` |
| antigravity | `custom` | the base URL's host | `GEMINI_API_KEY` |
| any | `none` | none | none: the profile gives its own `hosts` and `env`, as an agent behind a gateway does |

`key` renames the variable the key is read from. A profile's own `hosts` and `env` are added after the endpoint's, and
its `env` wins. Vertex reads its credential from the machine, as Claude Code does, which the trial's container cannot
see unless the dataset provides for it.

### `[report]`

| Key | Default | Meaning |
|---|---|---|
| `tau` | 1.0 | The reward at which a run passes. |
| `leading`, `baseline` | none | Profiles compared by `gap-at-least` and in the per-task table. |
| `invalid` | `["environment", "verifier"]` | The invalid-run rules. |
| `checks` | `[]` | The thresholds, as `[[report.checks]]` tables. |

### `[monitor]`

A rollout monitor whose collector is installed with Harbor, in Harbor's own environment. Leave the table out if the
dataset uses none. Every key is optional, and each check runs only when its key is given. No key has a default that
names a monitor.

| Key | Default | Meaning |
|---|---|---|
| `enrol` | none | The script `monitor enrol` runs with bash. `$1` is the monitor's address and `$2` the machine's label, which may be empty. |
| `url-variable` | none | The variable, set in the secrets file, that holds the monitor's address. It is `monitor enrol`'s default `--url`, and `check` prefers it to the address in the collector's configuration. |
| `token-variable` | none | The variable, set in the secrets file, that holds the enrolment token. `check` prefers it to the token in the collector's configuration. |
| `token-via` | `"variable"` | How the enrol script receives the token: `"variable"`, exported under `token-variable`'s name, or `"stdin"`, on its standard input. Either way it never appears on a command line. |
| `label-variable` | none | The variable that names the machine on the monitor, in place of the label in the collector's configuration. |
| `off-variable` | none | The variable that keeps a run off the monitor. `--no-monitor` sets it for Harbor; `--monitor` removes it. |
| `off-value` | `"off"` | The value of `off-variable` that keeps a run off. `check` also counts `0`, `false` and `no` as off. |
| `collector` | none | The collector's package. `check` finds it in Harbor's environment and reports its version. |
| `startup-hook` | none | A file in Harbor's `site-packages`, such as a `.pth` file, that attaches the collector to each job. |
| `tested-with` | none | `module:attribute`, a list of the Harbor releases the collector supports. Harbor's release must start with one of them. |
| `config` | none | The collector's configuration file, in TOML. |
| `config-variable` | none | A variable that, when set, names another configuration file. |
| `config-keys` | `{url = "url", token = "token", label = "label", folders = "folders"}` | The keys of the configuration file that hold the monitor's address, the token, the machine's label and the folders it uploads from. |
| `folders` | `[]` | The folders the collector uploads from when its configuration names none. `check --jobs-dir` and `run` warn when the jobs folder is outside them. |
| `service` | none | The systemd unit that uploads finished trials. On Linux, `check` reports it unless it is active. |
| `upload-command` | none | The command that uploads a job kept outside those folders, named in that warning. |
| `status` | none | A command, run with bash in Harbor's environment, that reports anything else. It exits 0 when all is well. Otherwise the last lines of its output are the problems. `ROLLOUT_HARNESS_JOBS_DIR` holds the jobs folder, when one is known. |

## Runs on another machine

`run --host HOST` builds the plan here, with the other machine's paths, and sends one stream over SSH:

- the job file, the record and the snapshot of the tasks;
- the dataset files the profiles name (`pythonpath`, `compose`, `stage`, `files`), under `JOBS/NAME.files/`;
- the secrets the job needs, as one entry that the other side reads into memory and never writes to disk.

On the other machine, the tool checks the files and starts `harbor run` detached, with its output in `JOBS/NAME.log`.
`run` returns once Harbor has started. Follow the job with `status --host` and bring it back with `pull --host`.

The other machine needs SSH access without a password prompt, and rollout-harness installed in Harbor's environment.
Before it sends anything, `run` asks the other machine's tool for its release, Harbor's release and the state of the
collector that the dataset's `[monitor]` table describes, and stops (exit 3) when the pins differ. `regrade` runs where the job's folder is: pull the job first, or run
`regrade` on the other machine.

## Environment variables

| Variable | Meaning |
|---|---|
| `ROLLOUTS_FILE` | The dataset file, when `--dataset` is not given. |
| `ROLLOUT_HARNESS_HARBOR` | The `harbor` command. Default: the one beside the tool's Python, else the one on `PATH`. |
| `ROLLOUT_HARNESS_SSH` | The SSH command for `--host`. Default: `ssh -o BatchMode=yes -o ConnectTimeout=20`. |
| `ROLLOUT_HARNESS_REMOTE_TOOL` | The tool's command on the other machine. |
| `ROLLOUT_HARNESS_POLL` | Seconds between checks in `pull --wait`. Default 60. |
| `ROLLOUT_HARNESS_CACHE` | The host's cache of harness builds. Default `~/.cache/rollout-harness`. |
| `ROLLOUT_HARNESS_DOCS` | For the docs MCP server: another copy of `docs.json`. |
| `ROLLOUT_HARNESS_JOBS_DIR` | Set by the tool for the monitor's `status` command: the jobs folder, when one is known. |

The variables a monitor reads are the dataset's own, named in its [`[monitor]`](#monitor-1) table.

## Running a job file again with Harbor alone

Every job file starts with the command that runs it again:

```bash
# Run it again with Harbor alone, from the environment that holds rollout-harness:
#   harbor run -y -c /home/me/runs/jobs/calib-opus-20261210-1433.job.yaml
# with these variables set, as the secrets file sets them: ANTHROPIC_API_KEY
```

To run it again, set the variables named (for example with `set -a; . ./.env.local; set +a`), change `job_name` if the
first run's folder should be kept, and run the command. A profile with `pythonpath` adds `PYTHONPATH=...` to the
command, and a profile with `host-env` or `unset-env` lists those variables too.
