# Concepts

rollout-harness runs a dataset's rollouts on Harbor. This page explains the parts it is made of and why each works as
it does. The [reference](reference.md) lists every flag and setting.

## A thin layer over Harbor

The tool does three things around Harbor, and nothing inside it:

1. **Before a run**, it writes an ordinary Harbor job file, from the dataset file and the flags given, and checks the
   machine.
2. **During a run**, it starts `harbor run -c <job file>` and waits, or starts it on another machine.
3. **After a run**, it reads Harbor's job folders: to report, to regrade with Harbor's own `source_jobs`, or to copy
   them back.

Harbor builds the environments, runs the agents, enforces the network rules, runs the verifiers and writes the
records. The tool never replaces any of that.

So every run can be repeated without the tool. The job file starts with the command that does it:

```bash
harbor run -y -c ~/runs/jobs/calib-opus-20261210-1433.job.yaml
```

Run it from the environment that holds Harbor and rollout-harness, with the variables the comment names set. The
file's other comments name anything else Harbor's process needs: a `PYTHONPATH`, variables for Compose overlays,
variables to unset, files to copy. `--dry-run` prints the same file without writing anything.

The agents are the other half of the package. They are Harbor's own `claude-code`, `codex` and `antigravity` agents,
with one step changed: the harness is copied in from the host's cache instead of installed from the network. The
README explains them.

## The dataset file

A dataset keeps one file, `rollouts.toml`, at its root. It replaces the launch scripts that datasets used to copy and
change. It holds:

- **pins**: Harbor's release, the tool's release and each harness's release;
- **the dataset's layout**: where tasks are, where jobs go, which file holds the secrets;
- **defaults**: attempts, concurrency, setup time, the run's kind, and which integrity features are on;
- **`[job]`**: anything Harbor's job file takes that is the same for every run;
- **profiles**: one for each model the dataset runs;
- **report rules**: the pass threshold, the invalid-run rules and the acceptance thresholds;
- **`[monitor]`**: a rollout monitor, if the dataset uses one.

Nothing in it is a secret. A key is named by its variable, and its value stays in the secrets file.

Pins differ between datasets on purpose. One dataset may pin an older Claude Code to match a benchmark, while
another pins the latest. The pins live with the dataset, so changing one is a change to that dataset, reviewed with
it.

Every key is checked when the file is read. A misspelt setting is refused, not ignored.

## Profiles

A profile is one model as the dataset runs it. `--model opus` picks the profile named `opus`; `--model
claude-opus-5-5` finds it by its model. `--effort` replaces the profile's effort for one run.

A profile sets:

- **the harness**: Claude Code, Codex or the Antigravity CLI, at the pinned release;
- **the endpoint**: the maker's API, a cloud provider (Bedrock, Vertex AI, Azure), a provider such as DashScope, an
  address of the dataset's own, or none;
- **the key**, by the name of its variable;
- **the agent's environment and options**, such as disallowed tools, a turn limit, or Claude Code's subagent
  settings.

The endpoint decides the allowed hosts and the variables the agent receives. For example, `endpoint = "dashscope"`
allows Model Studio's public hosts and the workspace's own host, sets `ANTHROPIC_BASE_URL` from
`DASHSCOPE_ANTHROPIC_BASE_URL`, and reads the key from `DASHSCOPE_API_KEY`. The profile can add more of each.

A dataset that needs its own agent, such as one that keeps the key outside the sandbox behind a gateway, names it with
`agent` and `pythonpath`, and adds the Compose overlay, staged files and Harbor-side variables the agent needs. Its
endpoint is `none`, since the profile gives its own hosts and variables.

Several `--model` flags run several models in one job, one agent each.

### Exceptions

Sometimes one task needs a job configuration of its own. `dataset.exceptions` names where such a file lives, for
example `records/{task}/config.yaml`, in a folder beside the tasks. Keep it out of the task's own folder, which
should hold only the task. When every task in a run has the same exception file, it replaces the profiles' agents.
`-c FILE` names one for a single run.

## Names

### Tasks

A task is given by its folder, or by its folder's name, which is looked up in the dataset's task folders in order.

A task's version is part of its name in `task.toml`, as `<org>/<task-id>-v<n>`. A round of rollouts measures one
version, and the name says which. `defaults.require-task-version` makes the version required, for every task or only
for the tasks in some folders, such as tasks still being built.

### Jobs

A job's default name is:

```text
<kind>-[<round>-]<profiles>[-<effort>]-<YYYYmmdd>-<HHMM>
```

for example `calib-r2-qwen-20261210-1433`. The kind comes first: `calib` for calibration, `qa` for quality
assurance, `run` for anything else. So runs of one kind sort together, and anything that reads a job's kind from its
name, such as a dashboard, finds it there. `--round` adds the round, `--effort` adds the effort when it differs from
the profile's, and `--name` replaces the whole name.

`--family` records the task's family, and the snapshot keeps the tasks under a folder of that name, so that a trial's
task path names its family.

## Integrity

Three features keep a run honest and checkable. Each is a default in the dataset file, or a flag for one run.

### Snapshots

With a snapshot, the job runs a copy of its tasks, kept beside the job in `<name>.tasks/`. An index, `tasks.json`,
records each task's id, name, source folder and a hash of its files.

The snapshot answers two questions later. What did the agent actually see? And can the trials be graded again on the
same tasks, after the dataset has moved on? A snapshot is written once and never changed. A run with the same name
reuses it.

### Regrading

`regrade` grades a job's trials again, without running any model. It writes a job file with Harbor's `source_jobs`
and runs it. By default it uses the job's snapshot, so the grade is that of the tasks as they were run. `--tasks
current` uses the tasks as the dataset holds them now, to see what a changed verifier makes of old trials.

Harbor regrades only tasks whose verifier runs in a container of its own (`environment_mode = "separate"`), since it
grades the artifacts the trial left, not a live sandbox.

### Neutral names

Harbor names a job's folder after the job, and each trial's folder after its task. Some of those folders are mounted
into the sandbox, so an agent could read the task's name from its own mount paths. With neutral names:

- the job's folder is `j` followed by 12 hexadecimal digits, and `<jobs-dir>/<name>` is a link to it;
- the tasks run from the snapshot, as `t1`, `t2` and so on, so trials are named `t1__<id>`;
- the jobs folder's own path is checked, and a run is refused if it names a task.

The index in the snapshot maps `t1` back to the task, and `report` reads the task's real name from Harbor's records.

A job with neutral names starts with `j`, so its folder's name no longer shows its kind.

### Sandbox lifetime

A sandbox can outlive its trial if something goes wrong. `defaults.sandbox-lifetime = "tasks"` sets the lifetime from
the tasks themselves: the largest agent timeout plus verifier timeout among them, plus an hour. A number sets it in
seconds.

## The run's records

Beside Harbor's job folder, each run keeps:

- **the job file**, `<name>.job.yaml`, which plain Harbor can run again;
- **the record**, `<name>.run.json`: the tool's release, the dataset's commit and whether the tasks had uncommitted
  changes, the pins, the profiles, the models and effort, the kind, round and family, each task's source and the path
  it ran from, the host, the names of the variables used (never their values), the command, and Harbor's exit status;
- **the snapshot**, when there is one.

A job file is never overwritten. A second run with the same name and a different job file is refused, so a name
always means one thing.

## Secrets

The secrets file, `.env.local` by default, is read as `set -a; source` would read it. The tool reads variables by
name and never prints a value. The job file names `${VAR}`, and Harbor reads the value when the trial starts.

A variable that the job needs and nothing sets stops the run before it starts. `--dry-run` only notes it, so a dry
run works on a machine without the keys.

Harbor checks allowed hosts before it expands variables. So the tool writes each `${VAR}` among the hosts as its
value, and a URL as its host name. This is the one place a value enters the job file, and it is a host name, not a key.

## A rollout monitor

A rollout monitor shows a dataset's runs as they happen and keeps their results. The tool works with any monitor whose
collector is installed with Harbor, in Harbor's own environment: the collector attaches to each job Harbor runs and
reports it, and often a service uploads the finished trials.

The tool knows nothing of any particular monitor. The dataset file describes its monitor in a `[monitor]` table, and
the tool uses it in four ways:

- **`monitor enrol`** runs the table's enrol script on a machine, with the monitor's address and the machine's label.
  The token goes on standard input, never on a command line, and the script reads it from a variable or from its own
  standard input.
- **`check`** reports the collector's state, by the checks the table turns on: the collector's package, its startup
  hook, the Harbor releases it supports, its configuration, its upload service, the folders it uploads from, and a
  status command of the monitor's own.
- **`--no-monitor`** keeps one run off the monitor by setting the table's off-variable for Harbor. `--monitor` removes
  the variable, so the run is reported.
- **`--live`** mounts the trial's folders (Harbor's `auto_mounting`), so that a monitor can show the run while it runs.

`defaults.monitor = "required"` stops a run when the collector is not ready. Otherwise its problems are warnings, and
the run goes on. A dataset file without a `[monitor]` table has no monitor, and the tool checks none.

## Runs on another machine

Rollouts run on machines made for them: Docker, Harbor at the pinned release, enough cores and memory, and the
dataset's monitor, if it has one. The dataset and its keys usually live somewhere else. `--host` joins the two.

### What happens

```bash
rollout-harness run --model qwen my-task --k 4 --host rollouts-1
```

1. **Ask.** The tool asks the other machine's own rollout-harness for its release, Harbor's release, its home folder
   and the state of the collector that the dataset's `[monitor]` table describes, over SSH. If the pins differ, it
   stops here (exit 3).
2. **Plan here.** It builds the job file here, with the other machine's paths: the jobs folder there, the snapshot
   there, and copies of the dataset files the profile needs there.
3. **Send once.** It sends one tar stream over SSH: the job file, the record, the snapshot and the dataset files. The
   secrets the job names travel in the same stream, as one entry that the other side reads into memory. They are
   never written to disk there, and never appear on a command line.
4. **Start there.** The other machine's tool checks the stream, writes the files, and starts `harbor run` detached,
   with the secrets in Harbor's environment and its output in `<name>.log`. It answers with the process number, and
   the command returns.
5. **Follow and fetch.** `status --host` reads the job's state there. `pull --host --wait` waits until it ends and
   copies the job folder and its records back. A pulled job reads like a local one.

### Why it works this way

- **Plan where the dataset is.** The dataset file, the tasks and their git state are here, so the job file is built
  here. The other machine needs no copy of the dataset.
- **Ship the snapshot, not the repository.** The tasks travel as the snapshot, which is what Harbor runs anyway. So a
  run with `--host` always takes a snapshot.
- **The other machine runs Harbor, as always.** The job file on it is an ordinary job file, and the run there can be
  repeated there with plain Harbor.
- **Detached.** A rollout can take hours, so it must not depend on the SSH session that started it. Harbor runs in a
  session of its own, and `status` reads its process and exit files.
- **One stream, one connection.** Everything goes in one SSH command, so a run cannot start half sent.
- **SSH is the only transport.** Access is whatever the user's SSH configuration allows, including jump hosts and
  keys. `ROLLOUT_HARNESS_SSH` replaces the SSH command.

### Limits

- The other machine needs rollout-harness installed in its Harbor environment.
- `regrade` and `report` run where the job's folder is. Pull the job first, or run them there.
- `pull` copies a job's folder whole, every time.
- A run is not stopped from here. Stop it on the machine.

## Reports

`report` reads Harbor's job folders and turns them into the numbers a dataset is accepted on:

- **avg@k**: the mean reward of a task's valid runs;
- **pass@k**: whether any valid run reached the pass threshold `tau`;
- **invalid runs**: runs that say nothing about the model, such as a build failure or a verifier fault, which are
  left out of both numbers and counted on their own;
- **per-check tables**: each check's pass count by model, from a CTRF report (`ctrf.json`), or from a grader's
  `verdict.json` and `reward.json`;
- **comparisons**: each model's mean, and the gap between a leading model and a baseline;
- **thresholds**: the dataset's own acceptance rules, each marked as holding or not.

What counts as invalid is the dataset's choice, from a fixed set of rules, because datasets differ in what they
accept. The thresholds are the dataset's too. `report --check` exits 1 when one is unmet, so a script can act on it.

## Exit status and JSON

Every command returns a status worth relying on: 0 done, 1 problems found, 2 refused before anything ran, 3 the
machine cannot run it, 4 Harbor failed, 70 an error in the tool. With `--json`, every command prints one JSON value
on standard output and everything else on standard error. A refusal prints `{"error": ..., "exit": ...}`. An agent
can drive the tool with no parsing of text.

## Versions

The tool has one release number, in `rollout_harness/__init__.py`, and is built for one Harbor release. A dataset
pins both. `run` and `check` refuse a machine whose releases differ from the pins, so a round never mixes them by
accident.
