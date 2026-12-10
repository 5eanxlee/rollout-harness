# Moving a dataset to the tool

Many datasets start their Harbor rollouts with a launch script of their own and a job configuration for each model.
This guide replaces them with a dataset file, `rollouts.toml`, step by step, and lists what to expect along the way.

## Steps

1. **Install the release** on every machine that runs rollouts, in Harbor's environment (see the
   [quick start](quickstart.md#1-install)). The tool still runs job configurations as they are, with `rollout-harness
   run -c`, so scripts that call it keep working during the move.
2. **Write `rollouts.toml`** at the dataset's root. Take the pins from the scripts and job configurations. Make one
   profile for each job configuration's agent. Copy what every configuration shares (`environment`, `verifier`,
   `retry`) into `[job]`. [`examples/rollouts.toml`](../examples/rollouts.toml) shows every setting.
3. **Compare the job files.** For a few runs, produce the old script's job file and the tool's:

   ```bash
   rollout-harness run --model qwen my-task --k 2 --name cmp --dry-run > tool.yaml
   ```

   Compare them key by key. [What to expect](#what-to-expect) lists the differences that are expected.
4. **Run one small job** with the tool on a rollout machine and read its records.
5. **Point the dataset's documents at the tool.** Replace the script's usage with `rollout-harness run --model ...`.
6. **Remove the scripts** once the dataset's runs no longer use them. Keep anything the tool does not do, such as
   filing rollouts into a task's own records, as a script of its own.

## From a job configuration to a profile

A job configuration's agent becomes a profile. Most of its keys have a profile key of their own:

| In the job configuration | In the profile |
|---|---|
| `model_name` | `model` |
| `import_path` of one of this package's agents | `harness`, with the version in `[pins]` |
| any other `import_path` | `agent`, and `pythonpath` for the folder that holds it |
| `kwargs.reasoning_effort` | `effort` |
| `kwargs.disallowed_tools` | `disallowed-tools` |
| `kwargs.max_turns` | `max-turns` |
| other `kwargs` | `kwargs` |
| `override_setup_timeout_sec` | `setup-timeout` |
| `extra_allowed_hosts` and `env` for the model's endpoint | `endpoint`, and `key` or `base-url` where needed |
| other `extra_allowed_hosts` and `env` | `hosts` and `env` |
| `environment.extra_docker_compose` | `compose` |

What a script did around Harbor has keys too: the variables it set or removed in Harbor's own process are `host-env`
and `unset-env`, and the files it copied into the jobs folder are `stage`.

A job configuration kept for one task becomes an exception. Name where such files live with `dataset.exceptions`,
such as `records/{task}/config.yaml`, in a folder beside the tasks rather than in the task's own folder. `-c FILE`
names one for a single run.

## From script flags to the tool

| A launch script's flag | The tool |
|---|---|
| a model and a task folder | `rollout-harness run --model PROFILE TASK` |
| attempts, concurrency, a job name, a jobs folder | `--k`, `--concurrent`, `--name`, `--jobs-dir` |
| a turn limit or a setup time for one run | `--max-turns`, `--setup-timeout`, unless the dataset locks them |
| a live view | `--live` |
| a task's own configuration | `-c FILE`, or `dataset.exceptions` to find it by itself |
| a second way to run the same model, such as another protocol | a profile of its own |
| a round's name | `--round` (it names and records the round; filing trials stays a script's) |
| print the job file | `--dry-run` |
| a report script | `rollout-harness report` |
| `harbor trials regrade` by hand | `rollout-harness regrade` |
| copying scripts to a rollout machine and starting them there | `--host`, then `status --host` and `pull --host` |

A rule a script enforced on every run is a dataset setting:

| The rule | The setting |
|---|---|
| `--k` must be given | no `k` in `[defaults]` |
| some flags are refused | `defaults.locked` |
| `--live` only for some models, or small rounds | `defaults.live-profiles`, `defaults.live-max-k` |
| task names must carry a version | `defaults.require-task-version` |
| a snapshot of the tasks for every job | `defaults.snapshot` |
| job and trial folders that name no task | `defaults.neutral-names`, `dataset.neutral-words` |
| the sandbox's lifetime from the tasks' timeouts | `defaults.sandbox-lifetime = "tasks"` |
| one trial at a time for a task that needs a GPU | `defaults.gpu-tasks-alone` |

## From a report script to `report`

A report script's rules move into the dataset file:

```toml
[report]
tau = 1.0
leading = "opus"
baseline = "qwen"
invalid = ["environment", "verifier"]      # add the dataset's own rules

[[report.checks]]
kind = "avg-at-most"      # qwen avg@k <= 0.6 on every task
model = "qwen"
value = 0.6
[[report.checks]]
kind = "gap-at-least"     # opus mean - qwen mean >= 0.2
value = 0.2
```

The [reference](reference.md#report) lists every invalid-run rule and every kind of threshold. `report` reads the files
a report script usually reads (`result.json`, `reward.json`, `verdict.json`), and a CTRF report (`ctrf.json`) and
`reward-details.json` besides.

## What to expect

These differences are expected when a script's job file is compared with the tool's:

- **Concurrency is written as `n_concurrent_trials`.** A script that writes the older `orchestrator.n_concurrent_trials`
  gives the same run, since Harbor 0.25.0 reads that key as the new one.
- **Every run keeps its job file** in the jobs folder, with comment lines at the top that say how to run it again.
  Scripts often write it to a temporary file.
- **Reports are not printed when Harbor ends.** Run `rollout-harness report <job>` instead.
- **The round is recorded, not filed.** The tool writes the round into the job's name and record, but does not copy
  trials into a task's records. Keep a script for that, and run it after the job.
- **The snapshot holds each task's folder alone**, which is what Harbor runs. If a task's verifier reads files from
  outside its folder, a regrade on the snapshot needs them added.
- **The family comes from `dataset.family`**, or `--family`, not from the task.
- **Neutral words come from the tasks' ids and names**, and from `dataset.neutral-words`. List any other identifying
  word there.
- **A required version is `-v<n>` at the end of the task's name.** The tool warns, but does not refuse, when the name
  does not start with the task's folder name.
- **The tool does not change files in the dataset**, such as a file's mode before a run. Keep them as the run needs
  them in the repository.
- **Signals.** Ctrl-C reaches Harbor directly. A `TERM` sent to the tool's process is not passed on.
- **Exceptions are read only where `dataset.exceptions` says.** A configuration elsewhere is ignored, not refused.
- **DashScope's own host is taken from `DASHSCOPE_ANTHROPIC_BASE_URL`**, so no other variable needs to name it.
- **A profile's own agent needs its folder on `PYTHONPATH`.** Give it with `pythonpath`, which the tool adds to
  Harbor's process.
- **A job with neutral names starts with `j`**, so its folder's name does not show its kind.
