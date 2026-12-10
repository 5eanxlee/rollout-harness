"""A run's plan: its job file, its tasks and snapshot, its name and folder, and the record kept beside it.

The plan is built before anything is written, so that `--dry-run` shows exactly what a run would write and start. The
same plan serves a run here and one on another machine: there, paths are that machine's, the tasks travel as the job's
snapshot and the dataset's files the run needs travel beside it.
"""

from __future__ import annotations

import copy
import datetime
import filecmp
import os
import re
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from rollout_harness import __version__
from rollout_harness import dataset as ds_mod
from rollout_harness import jobfile, tasks as tasks_mod
from rollout_harness.errors import Refusal

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


@dataclass
class Target:
    """Where the run happens: here, or on a named machine reached over SSH."""

    host: str | None = None
    home: str | None = None          # the remote machine's home folder
    jobs_dir_real: str | None = None  # its jobs folder, with links resolved

    @property
    def remote(self) -> bool:
        return self.host is not None


@dataclass
class Plan:
    name: str
    folder: str
    jobs_dir: str
    job: dict
    tasks: list
    task_paths: list[str]
    snapshot: str | None
    snapshot_written: bool
    neutral: bool
    family: str | None
    record: dict
    env_names: list[str]
    warnings: list[str] = field(default_factory=list)
    stage: list[tuple[Path, str]] = field(default_factory=list)   # (dataset file, its name in the jobs folder)
    uploads: list[tuple[Path, str]] = field(default_factory=list)  # (dataset path, its path under <name>.files)
    root: Path | None = None


def now() -> datetime.datetime:
    return datetime.datetime.now()


def default_name(kind: str, round_: str | None, profiles: list[str], effort: str | None) -> str:
    """<kind>-[<round>-]<profiles>[-<effort>]-<date>-<time>: the kind first, so that runs of one kind group together."""
    parts = [kind] + ([round_] if round_ else []) + ["+".join(profiles)] + ([effort] if effort else [])
    return "-".join(parts) + f"-{now():%Y%m%d-%H%M}"


def git_state(folder: Path, paths: list[Path] | None = None) -> dict:
    head = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode != 0:
        return {"commit": None}
    status = subprocess.run(["git", "-C", str(folder), "status", "--porcelain", "--", *[str(p) for p in paths or []]],
                            capture_output=True, text=True)
    return {"commit": head.stdout.strip(), "dirty": bool(status.stdout.strip())}


def check_name(value: str, flag: str) -> str:
    if not NAME.match(value):
        raise Refusal(f"{flag} takes a folder's name: letters, digits, '.', '_', '+' and '-', not {value!r}")
    return value


def resolve_jobs_dir(given: str, target: Target, base: Path) -> str:
    """The jobs folder as the target machine names it: ~ is that machine's home; a relative path is from `base` here,
    or from the home folder there."""
    if target.remote:
        path = given.replace("~", target.home or "~", 1) if given.startswith("~") else given
        return path if path.startswith("/") else str(PurePosixPath(target.home or "~") / path)
    path = Path(given).expanduser()
    return str(path if path.is_absolute() else (base / path).resolve())


def neutral_check(jobs_dir_real: str, words: list[str]) -> None:
    found = tasks_mod.leaks(jobs_dir_real, words)
    if found:
        raise Refusal(f"the jobs folder {jobs_dir_real} names {found!r}, which Harbor's mounts would show inside the "
                      "sandbox: choose a jobs folder whose path names no task")


def exception_file(dataset, tasks: list, given: list[str]) -> Path | None:
    """The job configuration that replaces the profiles for these tasks: -c, or the dataset's per-task exception file
    when every task given has the same one."""
    if given:
        if len(given) > 1:
            raise Refusal("a run takes one exception configuration (-c)")
        path = Path(given[0]).expanduser().resolve()
        if not path.is_file():
            raise Refusal(f"no configuration at {path}")
        return path
    if not dataset.exceptions:
        return None
    own = []
    for task in tasks:
        candidate = dataset.root / dataset.exceptions.format(task=task.id, task_dir=os.path.relpath(task.path, dataset.root))
        if candidate.is_file():
            own.append(candidate)
    if not own:
        return None
    if len(own) != len(tasks) or any(not filecmp.cmp(own[0], o, shallow=False) for o in own[1:]):
        raise Refusal("the tasks' own configurations differ, or some tasks have none: run them one at a time")
    return own[0]


def pick_exception_agents(cfg: dict, profiles: list, effort: str | None) -> dict:
    agents = cfg.get("agents") or []
    kept = []
    for profile in profiles:
        found = [a for a in agents if profile.model_id in str(a.get("model_name") or "")]
        if len(found) != 1:
            raise Refusal(f"the exception configuration has {len(found)} agents for {profile.model_id}; it needs one")
        agent = copy.deepcopy(found[0])
        if effort:
            agent.setdefault("kwargs", {})["reasoning_effort"] = effort
        kept.append(agent)
    cfg["agents"] = kept
    return cfg


def build(args, dataset, target: Target, *, dry_run: bool) -> Plan:
    """The plan of a run in a dataset, from its dataset file and the flags given."""
    d = dataset.defaults
    warnings: list[str] = []
    for flag in d.locked:
        if getattr(args, flag.replace("-", "_"), None) not in (None, False):
            raise Refusal(f"--{flag} is not a run setting in this dataset: it is the dataset file's, and the same for "
                          "every run")
    names = args.model or ([next(iter(dataset.profiles))] if len(dataset.profiles) == 1 else [])
    if not names:
        raise Refusal(f"name a model profile with --model; the profiles are {', '.join(dataset.profiles) or 'none'}")
    profiles = [dataset.profile(n) for n in names]
    effort = args.effort

    if not args.tasks:
        raise Refusal("no tasks given")
    tasks = [tasks_mod.resolve(t, dataset.root, dataset.task_dirs) for t in args.tasks]
    required = True if args.require_version else d.require_task_version
    warnings += tasks_mod.check_names(tasks, required)
    for task in tasks:
        text = (task.path / "task.toml").read_text()
        empty = sorted({m.group(1) for m in jobfile.VAR.finditer(text)
                        if m.group(2) == "" and m.group(1) not in os.environ})
        if empty:
            warnings.append(f"{task.id}: task.toml reads {', '.join(empty)} from the environment, unset here, so empty")

    k = args.k if args.k is not None else d.k
    if k is None:
        raise Refusal("--k is required in this dataset: choose the round's number of rollouts of each task")
    concurrent = args.concurrent if args.concurrent is not None else (k if d.concurrent == "k" else d.concurrent)
    live = d.live if args.live is None else args.live
    if live:
        if d.live_profiles is not None and any(p.name not in d.live_profiles for p in profiles):
            raise Refusal(f"--live is for {', '.join(d.live_profiles) or 'no profile'} alone in this dataset")
        if d.live_max_k is not None and k > d.live_max_k:
            raise Refusal(f"--live is for rounds of at most {d.live_max_k} rollouts in this dataset")
    kind = args.kind or d.kind
    if kind not in ds_mod.KINDS:
        raise Refusal(f"--kind takes {', '.join(sorted(ds_mod.KINDS))}")
    round_ = check_name(args.round, "--round") if args.round else None
    family = check_name(args.family or dataset.family, "--family") if (args.family or dataset.family) else None
    shown_effort = effort if effort and any(effort != p.effort for p in profiles) else None
    name = check_name(args.name, "--name") if args.name else default_name(kind, round_, [p.name for p in profiles],
                                                                          shown_effort)
    if not name.startswith(kind) and args.name:
        warnings.append(f"the job's name does not start with {kind}, so it does not group with the other {kind} runs")

    neutral = d.neutral_names if args.neutral_names is None else args.neutral_names
    snapshot = d.snapshot if args.snapshot is None else args.snapshot
    if neutral and args.snapshot is False:
        raise Refusal("neutral names need the job's snapshot, whose folders carry the neutral names Harbor gives trials")
    if target.remote and args.snapshot is False:
        raise Refusal("a run on another machine takes its tasks there as the job's snapshot")
    snapshot = snapshot or neutral or target.remote

    jobs_dir = resolve_jobs_dir(args.jobs_dir, target, Path.cwd()) if args.jobs_dir else \
        resolve_jobs_dir(dataset.jobs_dir, target, dataset.root)
    if neutral:
        words = tasks_mod.identifying_words(tasks, dataset.root, dataset.task_dirs, dataset.neutral_words)
        if target.remote:
            real = target.jobs_dir_real or jobs_dir
            neutral_check(real, words)
            folder = tasks_mod.neutral_folder_of(real, name)
        else:
            neutral_check(os.path.realpath(jobs_dir), words)
            folder = tasks_mod.job_folder(Path(jobs_dir), name, True)
    else:
        folder = name

    # the tasks as the job runs them: in its snapshot, or where the dataset keeps them
    snap = f"{jobs_dir}/{name}.tasks" if snapshot else None
    if snap and not target.remote:
        planned = tasks_mod.planned_snapshot(Path(snap), tasks, neutral, family)
        task_paths = [str(p) for p in planned]
        written = Path(snap).exists()
    elif snap:
        task_paths = [f"{snap}/{rel}" for rel in tasks_mod.snapshot_dirs(tasks, neutral, family)]
        written = False
    else:
        task_paths = [str(t.path) for t in tasks]
        written = False

    # the dataset's files on the target: here, the dataset itself; there, copies beside the job
    root_there = f"{jobs_dir}/{name}.files" if target.remote else str(dataset.root)
    uploads: list[tuple[Path, str]] = []

    def there(rel: str) -> str:
        local = (dataset.root / rel).resolve()
        if not local.exists():
            raise Refusal(f"{dataset.path}: {rel} does not exist")
        try:
            inside = local.relative_to(dataset.root.resolve()).as_posix()
        except ValueError:
            raise Refusal(f"{dataset.path}: {rel} is outside the dataset") from None
        if target.remote and (local, inside) not in uploads:
            uploads.append((local, inside))
        return f"{root_there}/{inside}" if target.remote else str(local)

    exception = exception_file(dataset, tasks, args.config)
    if exception is not None:
        cfg = jobfile.load_configs([exception])
        cfg = pick_exception_agents(cfg, profiles, effort)
        warnings.append(f"runs the exception configuration {exception}")
        overlays = (cfg.get("environment") or {}).get("extra_docker_compose") or []
        if target.remote and overlays:
            cfg["environment"]["extra_docker_compose"] = [
                there(os.path.relpath(o, dataset.root)) for o in overlays]
    else:
        cfg = copy.deepcopy(dataset.job)
        cfg["agents"] = [_agent(dataset, p, effort) for p in profiles]
    used = {str(a.get("import_path")) for a in cfg.get("agents") or []}
    active = [p for p in profiles if p.import_path in used]

    host_env: dict[str, str] = {}
    unset_env: list[str] = []
    pythonpath: list[str] = []
    stage: list[tuple[Path, str]] = []
    for p in profiles:
        pythonpath += [there(x) for x in p.pythonpath if there(x) not in pythonpath]
    for p in active:
        for overlay in p.compose:
            env = cfg.setdefault("environment", {})
            env.setdefault("extra_docker_compose", [])
            if there(overlay) not in env["extra_docker_compose"]:
                env["extra_docker_compose"].append(there(overlay))
        for rel in p.stage:
            source = (dataset.root / rel).resolve()
            if not source.is_file():
                raise Refusal(f"{dataset.path}: {rel}, which the {p.name} profile stages, is not a file")
            stage.append((source, source.name))
        for rel in p.files:
            there(rel)
        values = {"root": root_there, "jobs_dir": jobs_dir}
        for var, template in p.host_env.items():
            host_env[var] = ds_mod.fill(template, values)
        unset_env += [v for v in p.unset_env if v not in unset_env]

    cfg = jobfile.literal_hosts(cfg, args.agent_host, keep_unset=dry_run)
    jobfile.expand_codex_providers(cfg, keep_unset=dry_run)
    lifetime = None
    if d.sandbox_lifetime == "tasks":
        lifetime = tasks_mod.sandbox_lifetime(tasks)
    elif isinstance(d.sandbox_lifetime, int):
        lifetime = d.sandbox_lifetime
    if d.gpu_tasks_alone and concurrent and concurrent > 1 and any(tasks_mod.asks_gpu(t) for t in tasks):
        warnings.append(f"a task that needs a GPU runs one trial at a time: {concurrent} at once becomes 1")
        concurrent = 1
    setup_timeout = args.setup_timeout if args.setup_timeout is not None else (
        d.setup_timeout if exception is not None else None)
    max_turns = args.max_turns if args.max_turns is not None else (
        d.max_turns if exception is not None else None)
    job = jobfile.apply_run(cfg, name=folder, jobs_dir=Path(jobs_dir), tasks=[Path(t) for t in task_paths], k=k,
                            concurrent=concurrent, live=bool(live), setup_timeout=setup_timeout, max_turns=max_turns,
                            sandbox_lifetime=lifetime)
    if live is False and args.live is False:
        job.setdefault("environment", {}).setdefault("kwargs", {})["auto_mounting"] = False
    job = jobfile.ordered(job)
    # On another machine the job file names that machine's paths, which jobfile wrote as this machine's paths
    if target.remote:
        job["jobs_dir"] = jobs_dir
        job["tasks"] = [{"path": t} for t in task_paths]

    refs = jobfile.references(job)
    for t in tasks:
        refs |= {m.group(1) for m in jobfile.VAR.finditer((t.path / "task.toml").read_text())}
    refs |= {m.group(1) for v in host_env.values() for m in jobfile.VAR.finditer(v)}
    env_names = sorted(refs)
    monitor = d.monitor if args.monitor is None else args.monitor
    if args.monitor is not None and dataset.monitor is None:
        warnings.append(f"--{'' if args.monitor else 'no-'}monitor changes nothing: the dataset file has no [monitor] "
                        "table")
    record = {
        "tool": f"rollout-harness {__version__}",
        "name": name, "job_folder": folder, "jobs_dir": jobs_dir,
        "dataset": {"name": dataset.name, "file": str(dataset.path), **git_state(dataset.root, [t.path for t in tasks])},
        "pins": dataset.pins,
        "profiles": [p.name for p in profiles],
        "models": [a.get("model_name") for a in job.get("agents") or []],
        "effort": effort or (profiles[0].effort if len(profiles) == 1 else None),
        "kind": kind, "round": round_, "family": family,
        "tasks": [{"id": t.id, "name": t.name, "source": str(t.path), "path": p} for t, p in zip(tasks, task_paths)],
        "snapshot": snap, "neutral_names": neutral, "exception": str(exception) if exception else None,
        "k": k, "concurrent": job.get("n_concurrent_trials"), "live": bool(live),
        "monitor": False if monitor is False else ("required" if monitor == "required" else True),
        "monitor_forced": args.monitor is True, "monitor_switch": monitor_switch(dataset.monitor),
        "host": target.host or socket.gethostname(),
        "env_names": env_names, "host_env": host_env, "unset_env": unset_env, "pythonpath": pythonpath,
        "stage": [n for _, n in stage],
        "harbor_args": list(getattr(args, "harbor_args", []) or []),
        "command": list(getattr(args, "argv", []) or []),
    }
    return Plan(name=name, folder=folder, jobs_dir=jobs_dir, job=job, tasks=tasks, task_paths=task_paths,
                snapshot=snap, snapshot_written=written, neutral=neutral, family=family, record=record,
                env_names=env_names, warnings=warnings, stage=stage, uploads=uploads, root=dataset.root)


def monitor_switch(monitor) -> dict | None:
    """The variable, and its value, that keep a run off the monitor, as the run's record carries them."""
    if monitor is None or not monitor.off_variable:
        return None
    return {"variable": monitor.off_variable, "off": monitor.off_value}


def _agent(dataset, profile, effort: str | None) -> dict:
    d = dataset.defaults
    return ds_mod.agent_config(dataset, profile, effort, setup_timeout=d.setup_timeout, max_turns=d.max_turns)


def header(plan_record: dict, job_file: str) -> str:
    """The comment that heads a job file: where it came from, and how plain Harbor runs it again."""
    lines = [f"# Harbor job file written by {plan_record['tool']}"
             + (f" for {plan_record['dataset']['name']}" if plan_record.get("dataset") else "")
             + (f" (profiles: {', '.join(plan_record['profiles'])})" if plan_record.get("profiles") else "") + ".",
             "# Run it again with Harbor alone, from the environment that holds rollout-harness:"]
    prefix = []
    if plan_record.get("pythonpath"):
        prefix.append("PYTHONPATH=" + os.pathsep.join(plan_record["pythonpath"]))
    switch = plan_record.get("monitor_switch") or {}
    if plan_record.get("monitor") is False and switch.get("variable"):
        prefix.append(f"{switch['variable']}={switch.get('off', 'off')}")
    lines.append("#   " + " ".join(prefix + ["harbor", "run", "-y", "-c", job_file]))
    if plan_record.get("env_names"):
        lines.append("# with these variables set, as the secrets file sets them: " + ", ".join(plan_record["env_names"]))
    if plan_record.get("host_env"):
        lines.append("# and, for its Compose overlays: " + ", ".join(
            f"{k}={v}" for k, v in plan_record["host_env"].items()))
    if plan_record.get("unset_env"):
        lines.append("# and these unset: " + ", ".join(plan_record["unset_env"]))
    if plan_record.get("stage"):
        lines.append("# and these files copied into the jobs folder: " + ", ".join(plan_record["stage"]))
    return "\n".join(lines) + "\n"
