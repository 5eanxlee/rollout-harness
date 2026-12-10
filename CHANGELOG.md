# Changelog

## 0.3.0 (2026-12-10)

The package becomes one tool for a dataset's rollouts. The agents and their `import_path`s are unchanged.

- **A dataset file.** A dataset describes its rollouts in `rollouts.toml` at its root: the releases of Harbor, the
  tool and each harness; a profile for each model, with its endpoint, effort, environment and the keys it reads by
  name; its task folders, jobs folder and secrets file; its defaults; anything else its job files share; and how its
  rounds are reported. Every key is checked when the file is read.
- **`run --model PROFILE`** builds the job file from the dataset file. `--effort` replaces a profile's effort.
  Several `--model` flags run several models in one job. Tasks are given by folder or by id. A dataset's per-task
  exception file still replaces the profiles.
- **Endpoints**: the maker's API, DashScope, Amazon Bedrock, Google Cloud's Vertex AI, Azure AI Foundry, an address of
  the dataset's own, or none, for an agent behind a gateway. Each sets the allowed hosts and the agent's variables.
- **Names.** Default job names start with the run's kind (`calib`, `qa`, `run`), then the round, the profiles and the
  effort when it differs, so that runs of one kind group together. `--round` and `--family` are recorded. A dataset can
  require every task, or the tasks in some folders, to be named `-v<n>`.
- **Integrity features as dataset defaults or flags**: a snapshot of the tasks beside each job, neutral job and trial
  folder names, the sandbox's lifetime from the tasks' timeouts, and one trial at a time for a task that needs a GPU.
- **`regrade`** grades a job's trials again with Harbor's `source_jobs`, on the job's snapshot by default, or on the
  tasks as they are now.
- **`report`** gives avg@k, pass@k, invalid runs by the dataset's rules, per-check tables from a CTRF report
  (`ctrf.json`), a `verdict.json` or `reward.json`, comparisons between models, and the dataset's thresholds.
  `report --check` exits 1 when a threshold is unmet.
- **Runs on another machine.** `run --host` sends the job, its snapshot and its secrets over SSH in one stream, and
  starts Harbor there detached. `status --host` follows it and `pull --host` brings it back.
- **A rollout monitor.** A dataset can name a monitor whose collector is installed with Harbor, in a `[monitor]`
  table: the script that enrols a machine and how it gets the token, the variable that keeps a run off the monitor,
  and what `check` looks at to tell whether the collector is ready. `monitor enrol` runs that script on a machine,
  with the token on standard input. `--monitor` and `--no-monitor` set the variable for one run. A dataset can make
  the monitor required.
- **For scripts and agents.** Every command takes `--json`. Exit statuses are fixed: 0 done, 1 problems found, 2
  refused, 3 the machine cannot run it, 4 Harbor failed, 70 an error in the tool.
- **The job file is kept** in the jobs folder as `<name>.job.yaml`, with the plain `harbor run` command that repeats
  it, and a record of the run as `<name>.run.json`. A second run of the same name with a different job file is
  refused.
- **`--dry-run` now prints the job file** and writes nothing. It used to write the job file and have Harbor check it,
  which `--validate` now does.
- **`run` exits 3, not 2, when the machine cannot run the job**: the installed release differs from `--require`, or
  Harbor or an agent is missing. Exit 2 now means only that the run itself was refused.
- **`run` exits 4 when Harbor fails.** It returned Harbor's own exit status.
- `rollouts` is installed as a shorter name for `rollout-harness`.
- Documentation: a quick start, concepts, a reference, a migration guide and a design for development rollouts, with
  a site and an MCP server for the documentation.

## 0.2.0 (2026-12-08)

- The `rollout-harness` command: `run` turns job configurations into one job file and runs Harbor; `check` checks a
  machine; `fetch` fetches a harness's build.
- `install.sh` installs the package into Harbor's environment and keeps the other packages installed there.
- A warning when a task reads a variable with an empty default that is unset.

## 0.1.0 (2026-11-27)

- Harbor's Claude Code, Codex and Antigravity CLI agents, with each harness copied into the task's container from the
  host.
