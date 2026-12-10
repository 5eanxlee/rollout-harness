# Quick start

This walks through a dataset's first rollouts with the tool: install it, write the dataset file, check the machine,
run, follow, report and regrade. You need an x86_64 machine with Docker and [uv](https://docs.astral.sh/uv/), and a
dataset of Harbor tasks.

## 1. Install

Install the tool into Harbor's own uv environment, so that Harbor loads its agents with no `PYTHONPATH`:

```bash
uv tool install harbor==0.25.0 \
  --with "rollout-harness @ https://github.com/5eanxlee/rollout-harness/releases/download/v0.3.0/rollout_harness-0.3.0-py3-none-any.whl" \
  --with-executables-from rollout-harness --force
```

This puts `rollout-harness` on `PATH`, and its shorter name, `rollouts`. If Harbor's environment holds other
packages, such as a rollout monitor's collector, use `install.sh` from this repository instead: it keeps them.

```bash
rollout-harness version
```

## 2. Write the dataset file

Create `rollouts.toml` at the root of the dataset's repository:

```toml
[pins]
harbor = "0.25.0"
tool = "0.3.0"
claude-code = "2.1.329"

[dataset]
tasks = ["tasks"]
jobs-dir = "~/runs/jobs"
secrets = ".env.local"

[defaults]
k = 4
setup-timeout = 1200
snapshot = true

[profiles.opus]
model = "anthropic/claude-opus-5-5"
effort = "max"
disallowed-tools = ["WebSearch", "WebFetch"]

[profiles.qwen]
model = "qwen3.8-max-0902"
effort = "max"
endpoint = "dashscope"
disallowed-tools = ["WebSearch", "WebFetch"]
```

Put the keys in `.env.local`, which git should ignore:

```bash
ANTHROPIC_API_KEY=...
DASHSCOPE_API_KEY=...
DASHSCOPE_ANTHROPIC_BASE_URL=https://<workspace>.maas.aliyuncs.com/apps/anthropic
```

The tool reads them by name and never prints them. [`examples/rollouts.toml`](../examples/rollouts.toml) shows more
settings, and the [reference](reference.md#the-dataset-file) lists them all.

## 3. Check the machine

```bash
rollout-harness check
```

It prints the releases and checks that Harbor and the tool match the pins, and that each profile's agent loads. It
exits 1 if it finds a problem.

If the dataset reports its runs to a rollout monitor, describe the monitor in a
[`[monitor]` table](reference.md#monitor-1): the script that enrols a machine, the variables that hold its address and
token, and what `check` should look at. Put the address and the token in the secrets file, and run:

```bash
rollout-harness monitor enrol
```

From then on, `check` also reports whether the monitor's collector is ready.

## 4. Look before you run

```bash
rollout-harness run --model qwen my-task --k 2 --dry-run
```

This prints the Harbor job file the run would use, and notes on what it would write. Nothing runs and nothing is
written. `--validate` goes one step further and has Harbor check the job file.

## 5. Run

```bash
rollout-harness run --model qwen my-task --k 2 --round pilot
```

The job is named `calib-pilot-qwen-<date>-<time>`. The tool writes, in `~/runs/jobs`:

- `calib-pilot-qwen-....job.yaml`, the job file;
- `calib-pilot-qwen-....run.json`, the record of the run;
- `calib-pilot-qwen-....tasks/`, the snapshot of the tasks;
- `calib-pilot-qwen-.../`, Harbor's job folder.

Then it runs Harbor and waits. To run the same job again without the tool, use the command at the top of the job
file:

```bash
harbor run -y -c ~/runs/jobs/calib-pilot-qwen-....job.yaml
```

Two models in one job:

```bash
rollout-harness run --model opus --model qwen my-task other-task --k 4 --round r1
```

## 6. Run on another machine

From wherever the dataset is, with SSH access to a rollout machine that has the tool installed:

```bash
rollout-harness run --model qwen my-task --k 4 --host rollouts-1
rollout-harness status --host rollouts-1
rollout-harness pull --host rollouts-1 calib-qwen-20261210-1433 --wait
```

`run --host` sends the job, its snapshot and its secrets in one SSH stream and returns once Harbor has started there.
`pull --wait` waits for the job to end and copies it back into the local jobs folder.

## 7. Report

```bash
rollout-harness report calib-r1-opus+qwen-20261210-1433
```

It prints avg@k and pass@k for each task and model, the invalid runs and why, the per-check tables, and each model's
dataset numbers. Add `[report]` thresholds to the dataset file, and `--check` makes the command exit 1 when one is
unmet. `--json` prints the same as one JSON object.

## 8. Regrade

After a verifier fix, grade old trials again without running a model:

```bash
rollout-harness regrade calib-r1-opus+qwen-20261210-1433                     # with the tasks as they ran
rollout-harness regrade calib-r1-opus+qwen-20261210-1433 --tasks current     # with the tasks as they are now
```

Regrading needs tasks whose verifier runs in a container of its own (`[verifier] environment_mode = "separate"`).

## Next

- [Concepts](concepts.md) explains snapshots, neutral names, records, the monitor and runs on other machines.
- [The migration guide](migration.md) moves a dataset off its launch scripts.
- [The reference](reference.md) lists every command, flag and setting.
