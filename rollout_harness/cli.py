"""rollout-harness (also `rollouts`): run Harbor rollouts for a dataset, follow them, report on them and grade them again.

    rollout-harness run --model PROFILE [--effort E] TASK... [options] [-- harbor run flags]
    rollout-harness run -c JOB-CONFIG.yaml TASK... [options]          a job configuration, without a dataset file
    rollout-harness regrade JOB                                         grade a job again with its own snapshot
    rollout-harness report JOB... [--check]                             avg@k, pass@k, invalid runs, per-check tables
    rollout-harness status [JOB...] [--host H]                          how jobs stand, here or on a machine
    rollout-harness pull --host H JOB... [--wait]                       bring a job's records back from a machine
    rollout-harness check [--host H]                                    this machine, the dataset and the collector
    rollout-harness monitor enrol|status [--host H]                     a rollout monitor's collector
    rollout-harness fetch claude|codex|agy VERSION                      a harness's build, into the host's cache
    rollout-harness version

Every run writes an ordinary Harbor job file, <jobs-dir>/<name>.job.yaml, which `harbor run -y -c` runs again as it
stands, and a record of the run beside it. The tool adds nothing to Harbor's run: it builds the job file, checks the
machine, and starts Harbor.

Exit status: 0 done; 1 problems found (check, report --check); 2 refused before running (arguments, dataset file, tasks,
secrets); 3 this machine or the one named by --host cannot run it; 4 Harbor ran and failed; 70 an error in this tool.
"""

from __future__ import annotations

import argparse
import datetime
import importlib
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path, PurePosixPath


from rollout_harness import HARBOR, __version__
from rollout_harness import dataset as dataset_mod
from rollout_harness import launch, machine, plan as plan_mod, remote, report as report_mod, tasks as tasks_mod
from rollout_harness.errors import HARBOR_FAILED, NOT_READY, OK, PROBLEMS, REFUSED, NotReady, Refusal
from rollout_harness.jobfile import (  # noqa: F401  (kept importable from here)
    VAR, default_env_file, dump, expand, expand_codex_providers, host_of, literal_hosts, load_configs,
    load_env_file, references, repo_root, same_domain, select_agents, setup_hosts, unset_references,
)
from rollout_harness.machine import check_agents, check_required, harbor_executable, harbor_version  # noqa: F401

VERSIONED = tasks_mod.VERSIONED
INTERNAL_ERROR = 70
JSON_MODE = False


def say(message: str) -> None:
    print(message, file=sys.stderr)


def out(args, data, text: str | None = None) -> None:
    """A command's result: JSON on stdout with --json, else the text."""
    if getattr(args, "json", False):
        print(json.dumps(data, indent=None, default=str))
    elif text is not None:
        print(text, end="" if text.endswith("\n") else "\n")


def check_harbor() -> list[str]:
    return machine.check_harbor()


def stamp() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# The dataset and its secrets ---------------------------------------------------------------------------------------


def find_dataset(args, required: bool) -> dataset_mod.Dataset | None:
    path = dataset_mod.find(Path.cwd(), getattr(args, "dataset", None))
    if path is None:
        if required:
            raise Refusal("no dataset file: no rollouts.toml here or in a folder above, and none given with --dataset")
        return None
    return dataset_mod.load(path)


def load_secrets(args, dataset, *, optional: bool) -> Path | None:
    """Load the secrets file by name, as bash would; its values are never printed. Returns the file loaded."""
    if getattr(args, "no_env_file", False):
        return None
    if getattr(args, "env_file", None):
        path = Path(args.env_file).expanduser()
    elif dataset is not None and dataset.secrets:
        path = dataset.resolve(dataset.secrets)
    else:
        path = default_env_file(Path.cwd())
    if path is None:
        return None
    if not path.is_file():
        if optional:
            say(f"note: no secrets file at {path}, so variables stay as the environment gives them")
            return None
        raise Refusal(f"no secrets file at {path}")
    load_env_file(path)
    return path


def local_jobs_dir(args, dataset) -> Path:
    if getattr(args, "jobs_dir", None):
        return Path(args.jobs_dir).expanduser().resolve()
    if dataset is not None:
        return Path(plan_mod.resolve_jobs_dir(dataset.jobs_dir, plan_mod.Target(), dataset.root))
    return Path("~/runs/jobs").expanduser()


def remote_jobs_dir(args, dataset) -> str:
    if getattr(args, "jobs_dir", None):
        return args.jobs_dir
    return dataset.jobs_dir if dataset is not None else "~/runs/jobs"


def pin_problems(dataset, version: str | None, harbor: str | None) -> list[str]:
    problems = []
    pins = dataset.pins if dataset is not None else {}
    if pins.get("tool") and version != pins["tool"]:
        problems.append(f"rollout-harness {version or 'is not installed'}{' is installed' if version else ''}, but the "
                        f"dataset pins {pins['tool']}")
    if pins.get("harbor") and harbor != pins["harbor"]:
        problems.append(f"Harbor {harbor or 'is not installed'}{' is installed' if harbor else ''}, but the dataset "
                        f"pins {pins['harbor']}")
    return problems


def agents_load(job: dict, pythonpath: list[str]) -> list[str]:
    added = [p for p in pythonpath if p not in sys.path]
    sys.path[:0] = added
    try:
        return check_agents(job)
    finally:
        for p in added:
            sys.path.remove(p)


# run ------------------------------------------------------------------------------------------------------------------


def cmd_run(args) -> int:
    for value, flag in ((args.k, "--k"), (args.concurrent, "--concurrent")):
        if value is not None and value < 1:
            raise Refusal(f"{flag} takes a whole number of 1 or more")
    if args.max_turns is not None and args.max_turns != "none" and not str(args.max_turns).isdigit():
        raise Refusal("--max-turns takes a number or none")
    if args.config and not args.model:
        return run_configs(args)
    return run_dataset(args)


def run_dataset(args) -> int:
    dataset = find_dataset(args, required=True)
    if args.require and __version__ != args.require:
        raise NotReady(f"rollout-harness {__version__} is installed, but {args.require} is required")
    dry = args.dry_run
    load_secrets(args, dataset, optional=dry)
    target = plan_mod.Target()
    probe = None
    if args.host:
        if args.job_file:
            raise Refusal("--job-file is for runs on this machine; on another the job file is kept beside the job")
        tool = remote.remote_tool(args.remote_tool)
        probe = remote.probe(args.host, tool, remote_jobs_dir(args, dataset), monitor_settings(dataset))
        target = plan_mod.Target(host=args.host, home=probe.get("home"), jobs_dir_real=probe.get("jobs_dir_real"))
    plan = plan_mod.build(args, dataset, target, dry_run=dry or args.validate)
    for warning in plan.warnings:
        say(f"warning: {warning}")
    missing = unset_references({k: v for k, v in plan.job.items() if k != "tasks"})
    if missing:
        message = f"the job file names variables that nothing sets: {', '.join(sorted(missing))}"
        if not dry:
            raise Refusal(message + (" (set them in the dataset's secrets file)" if dataset.secrets else ""))
        say(f"note: {message}; a real run refuses this")
    paths = launch.record_paths(Path(plan.jobs_dir), plan.name)
    job_file = str(Path(args.job_file).expanduser().resolve()) if args.job_file else (
        f"{plan.jobs_dir}/{plan.name}.job.yaml")
    text = plan_mod.header(plan.record, job_file) + dump(plan.job)
    folder_note = (f"{plan.jobs_dir}/{plan.folder}, which {plan.jobs_dir}/{plan.name} links to"
                   if plan.folder != plan.name else f"{plan.jobs_dir}/{plan.name}")
    if dry:
        notes = [f"# job folder {folder_note}"]
        if plan.snapshot:
            notes.append(f"# snapshot {plan.snapshot} ({'as written before' if plan.snapshot_written else 'not yet written'})")
        notes += [f"# task {t.id} runs as {t.name or '?'} from {p}" for t, p in zip(plan.tasks, plan.task_paths)]
        if args.host:
            notes.append(f"# on {args.host}, with rollout-harness {probe.get('version')} and Harbor {probe.get('harbor')}")
        out(args, {"job_file": job_file, "job": plan.job, "text": text, "record": plan.record,
                   "job_dir": f"{plan.jobs_dir}/{plan.folder}", "warnings": plan.warnings},
            text + "\n".join(notes) + "\n")
        return OK

    if args.host:
        problems = pin_problems(dataset, probe.get("version"), probe.get("harbor"))
        collector = probe.get("collector") or {}
        switch = (plan.record.get("monitor_switch") or {}).get("variable")
        found = [p for p in collector.get("problems") or []
                 if not (plan.record.get("monitor_forced") and switch and p.startswith(f"{switch} is "))]
        if plan.record["monitor"] == "required" and found:
            problems += [f"the monitor: {p}" for p in found]
        if problems:
            raise NotReady(f"{args.host}: " + "; ".join(problems))
        if plan.record["monitor"]:
            for p in found:
                say(f"warning: {args.host}: the monitor: {p}")
        return launch_remote(args, plan, job_file, text)

    problems = pin_problems(dataset, __version__, harbor_version()) + check_harbor()
    problems += agents_load(plan.job, plan.record["pythonpath"])
    if problems:
        raise NotReady("; ".join(problems))
    monitor_ready(plan.record, Path(plan.jobs_dir), dataset.monitor)
    if args.validate:
        return validate(plan.job, plan.tasks, plan.record, plan.snapshot_written)
    return launch_local(args, plan, Path(job_file), text, paths)


def monitor_settings(dataset) -> dict | None:
    return dataset.monitor.as_json() if dataset is not None and dataset.monitor is not None else None


def monitor_ready(record: dict, jobs_dir: Path, monitor) -> None:
    """Stop a run that must be on the monitor when the collector is not ready; otherwise warn of its problems."""
    if record.get("monitor") is False or monitor is None:
        return
    state = machine.collector(monitor, jobs_dir, ignore_switch=bool(record.get("monitor_forced")))
    problems = state["problems"]
    if record.get("monitor") == "required" and problems:
        raise NotReady("this run must be on the monitor: " + "; ".join(problems))
    for problem in problems:
        say(f"warning: the monitor: {problem}")


def validate(job: dict, tasks: list, record: dict, written: bool) -> int:
    """Have Harbor check the job file, with the tasks where they are if the snapshot is not written yet."""
    check = json.loads(json.dumps(job))
    if not written and tasks:
        check["tasks"] = [{"path": str(t.path)} for t in tasks]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "job.yaml"
        path.write_text(dump(check))
        env = launch.harbor_env(record)
        code = subprocess.run(launch.harbor_command(path, ["--dry-run"]), env=env,
                              stdout=2 if JSON_MODE else None).returncode
    return OK if code == 0 else HARBOR_FAILED


def write_job_file(path: Path, text: str) -> None:
    if path.is_file() and path.read_text() != text:
        raise Refusal(f"{path}: a job of this name was started with another job file; give the run another --name")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def stage_files(stage: list[tuple[Path, str]], jobs_dir: Path) -> None:
    for source, name in stage:
        dest = jobs_dir / name
        if not dest.is_file() or dest.read_bytes() != source.read_bytes():
            shutil.copyfile(source, dest)
        dest.chmod(0o644)


def launch_local(args, plan, job_file: Path, text: str, paths: dict) -> int:
    jobs_dir = Path(plan.jobs_dir)
    jobs_dir.mkdir(parents=True, exist_ok=True)
    if plan.snapshot:
        _, written = tasks_mod.write_snapshot(Path(plan.snapshot), plan.tasks, plan.neutral, plan.family)
        say(f"{'wrote' if written else 'reuses'} the job's snapshot of its tasks, {plan.snapshot}")
    if plan.folder != plan.name:
        link = jobs_dir / plan.name
        if not link.is_symlink():
            link.symlink_to(plan.folder)
    stage_files(plan.stage, jobs_dir)
    write_job_file(job_file, text)
    record = {**plan.record, "job_file": str(job_file), "started_at": stamp()}
    paths["record"].write_text(json.dumps(record, indent=2) + "\n")
    paths["exit"].unlink(missing_ok=True)
    agents = ", ".join(str(a.get("model_name")) for a in plan.job.get("agents") or [])
    say(f"job {plan.name}: {len(plan.tasks)} task(s) x k={plan.job.get('n_attempts')}, "
        f"{plan.job.get('n_concurrent_trials')} at once, {agents}; job file {job_file}")
    command = launch.harbor_command(job_file, args.harbor_args)
    code = subprocess.run(command, env=launch.harbor_env(record), stdout=2 if args.json else None).returncode
    paths["exit"].write_text(f"{code}\n")
    record.update(finished_at=stamp(), exit=code)
    paths["record"].write_text(json.dumps(record, indent=2) + "\n")
    job_dir = jobs_dir / plan.folder
    say(f"job directory: {jobs_dir / plan.name}")
    out(args, {"job": plan.name, "job_dir": str(job_dir), "job_file": str(job_file), "record": str(paths["record"]),
               "snapshot": plan.snapshot, "harbor_exit": code})
    return OK if code == 0 else HARBOR_FAILED


def launch_remote(args, plan, job_file: str, text: str) -> int:
    """Send the job's files and its secrets in one tar stream to the machine, where the tool starts Harbor detached."""
    tool = remote.remote_tool(args.remote_tool)
    record = {**plan.record, "job_file": job_file, "started_at": stamp()}
    names = [n for n in plan.env_names if n in os.environ]
    command = [*remote.ssh_base(), args.host, "bash -lc " + shlex.quote(
        f"{shlex.quote(tool)} _launch --jobs-dir {shlex.quote(plan.jobs_dir)} --name {shlex.quote(plan.name)}")]
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / f"{plan.name}.tasks"
        tasks_mod.write_snapshot(snap, plan.tasks, plan.neutral, plan.family)
        try:
            proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise NotReady(f"no ssh command ({command[0]})") from None
        assert proc.stdin is not None
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|", format=tarfile.PAX_FORMAT) as archive:
                add_bytes(archive, f"{plan.name}.job.yaml", text.encode())
                add_bytes(archive, f"{plan.name}.run.json", (json.dumps(record, indent=2) + "\n").encode())
                archive.add(str(snap), arcname=f"{plan.name}.tasks")
                for local, rel in plan.uploads:
                    archive.add(str(local), arcname=f"{plan.name}.files/{rel}",
                                filter=lambda m: None if "__pycache__" in m.name else m)
                for source, name in plan.stage:
                    archive.add(str(source), arcname=f"stage/{name}")
                add_bytes(archive, ".secrets", remote.secret_stream(names), mode=0o600)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        stdout, stderr = proc.communicate()
    answer = stdout.decode(errors="replace").strip().splitlines()
    if proc.returncode != 0:
        detail = stderr.decode(errors="replace").strip()[-600:]
        if proc.returncode == REFUSED:
            raise Refusal(f"{args.host}: {detail}")
        raise NotReady(f"{args.host}: the launch failed (exit {proc.returncode}): {detail}")
    try:
        started = json.loads(answer[-1])
    except (ValueError, IndexError):
        raise NotReady(f"{args.host}: the launch did not answer: {stderr.decode(errors='replace')[-300:]}") from None
    say(f"job {plan.name} started on {args.host} (pid {started.get('pid')}); its output is in {started.get('log')}")
    say(f"follow it with: rollout-harness status --host {args.host} {plan.name}")
    say(f"bring it back with: rollout-harness pull --host {args.host} {plan.name} --wait")
    out(args, {"job": plan.name, "host": args.host, **started, "secrets_sent": names})
    return OK


def add_bytes(archive: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    import io

    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(data), mode, int(time.time())
    archive.addfile(info, io.BytesIO(data))


def run_configs(args) -> int:
    """A run from job configurations alone, without a dataset file."""
    configs = [Path(c).expanduser().resolve() for c in args.config]
    for config in configs:
        if not config.is_file():
            raise Refusal(f"no configuration at {config}")
    tasks = [Path(t).expanduser().resolve() for t in args.tasks]
    if not tasks:
        raise Refusal("no tasks given")
    if args.host:
        raise Refusal("--host runs a dataset's profiles (--model); a run from -c alone runs on this machine")
    dataset = find_dataset(args, required=False)  # for its [monitor] table alone
    monitor = dataset.monitor if dataset is not None else None
    problems = check_required(args.require) + ([] if args.dry_run else check_harbor())
    if problems:
        raise NotReady("; ".join(problems))
    env_file = Path(args.env_file).expanduser() if args.env_file else (
        None if args.no_env_file else default_env_file(configs[0].parent))
    if env_file is not None:
        if not env_file.is_file():
            raise Refusal(f"no secrets file at {env_file}")
        load_env_file(env_file)

    cfg = load_configs(configs)
    cfg = select_agents(cfg, args.agent)
    cfg = literal_hosts(cfg, args.agent_host, keep_unset=args.dry_run)
    missing = unset_references({k: v for k, v in cfg.items() if k != "tasks"})
    if missing and not args.dry_run:
        source = f" (from {env_file})" if env_file else ""
        raise Refusal(f"the configuration names unset variables{source}: {', '.join(sorted(missing))}")
    if not args.dry_run:
        problems = check_agents(cfg)
        if problems:
            raise NotReady("; ".join(problems))
    hosts = setup_hosts(cfg)
    if hosts:
        say(f"warning: the configuration opens {', '.join(hosts)} outside the agent's run (environment.extra_allowed_hosts)")
    check_tasks(tasks, args.require_version)

    name = args.name or cfg.get("job_name") or f"run-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    plan_mod.check_name(name, "--name")
    jobs_dir = Path(args.jobs_dir or cfg.get("jobs_dir") or "~/runs/jobs").expanduser().resolve()
    concurrent = args.concurrent if args.concurrent is not None else args.k
    from rollout_harness.jobfile import apply_run, ordered

    job = ordered(apply_run(cfg, name=name, jobs_dir=jobs_dir, tasks=tasks, k=args.k, concurrent=concurrent,
                            live=bool(args.live), setup_timeout=args.setup_timeout, max_turns=args.max_turns))
    if args.live is False:
        job.setdefault("environment", {}).setdefault("kwargs", {})["auto_mounting"] = False
    paths = launch.record_paths(jobs_dir, name)
    job_file = Path(args.job_file).expanduser().resolve() if args.job_file else paths["job"]
    record = {
        "tool": f"rollout-harness {__version__}", "name": name, "job_folder": name, "jobs_dir": str(jobs_dir),
        "configs": [str(c) for c in configs], "models": [a.get("model_name") for a in job.get("agents") or []],
        "kind": args.kind, "round": args.round, "family": args.family,
        "tasks": [{"id": t.name, "name": task_name(t), "source": str(t), "path": str(t)} for t in tasks],
        "k": job.get("n_attempts"), "concurrent": job.get("n_concurrent_trials"), "live": bool(args.live),
        "monitor": False if args.monitor is False else True, "monitor_forced": args.monitor is True,
        "monitor_switch": plan_mod.monitor_switch(monitor),
        "host": socket.gethostname(), "env_names": sorted(references({k: v for k, v in job.items() if k != "tasks"})),
        "host_env": {}, "unset_env": [], "pythonpath": [], "harbor_args": list(args.harbor_args),
        "command": list(args.argv),
    }
    text = plan_mod.header(record, str(job_file)) + dump(job)
    if args.dry_run:
        out(args, {"job_file": str(job_file), "job": job, "text": text, "record": record}, text)
        return OK
    if args.validate:
        return validate(job, [], record, True)
    monitor_ready(record, jobs_dir, monitor)
    write_job_file(job_file, text)
    jobs_dir.mkdir(parents=True, exist_ok=True)
    record.update(job_file=str(job_file), started_at=stamp())
    paths["record"].write_text(json.dumps(record, indent=2) + "\n")
    agents = ", ".join(str(a.get("model_name") or a.get("name") or a.get("import_path")) for a in job.get("agents") or [])
    say(f"job {name}: {len(tasks)} task(s), k={job.get('n_attempts', 'default')}, "
        f"{job.get('n_concurrent_trials', 'default')} at once, {agents}; from {', '.join(map(str, configs))}; "
        f"job file {job_file}")
    code = subprocess.run(launch.harbor_command(job_file, args.harbor_args), env=launch.harbor_env(record),
                          stdout=2 if args.json else None).returncode
    paths["exit"].write_text(f"{code}\n")
    say(f"job directory: {jobs_dir / name}")
    out(args, {"job": name, "job_dir": str(jobs_dir / name), "job_file": str(job_file), "harbor_exit": code})
    return OK if code == 0 else HARBOR_FAILED


def task_name(task: Path) -> str:
    try:
        return str((tasks_mod.read_toml(task).get("task") or {}).get("name") or "")
    except Refusal:
        return ""


def check_tasks(tasks: list[Path], require_version: bool) -> None:
    """Name each task as its task.toml does, refuse unversioned names where asked, and warn of unset variables."""
    for task in tasks:
        if not (task / "task.toml").is_file():
            raise Refusal(f"{task}: no task.toml")
        name = task_name(task)
        say(f"{task.name}: {name}")
        if require_version and not VERSIONED.search(name):
            raise Refusal(f"{task.name}: its task.toml names it {name!r}, with no version (<org>/<task-id>-v<n>)")
        text = (task / "task.toml").read_text()
        missing: set[str] = set()
        expand(text, missing=missing)
        if missing:
            say(f"warning: {task.name}: task.toml names unset variables, {', '.join(sorted(missing))}")
        empty = sorted({m.group(1) for m in VAR.finditer(text) if m.group(2) == "" and m.group(1) not in os.environ})
        if empty:
            say(f"warning: {task.name}: task.toml reads {', '.join(empty)} from the environment, unset here, so empty")


# The hidden commands that run on the machine a --host run names ------------------------------------------------------


def safe_member(member: tarfile.TarInfo) -> bool:
    parts = PurePosixPath(member.name).parts
    return not (member.name.startswith("/") or ".." in parts) and (member.isfile() or member.isdir() or member.issym())


def cmd_launch(args) -> int:
    jobs_dir = Path(args.jobs_dir).expanduser()
    name = plan_mod.check_name(args.name, "--name")
    jobs_dir.mkdir(parents=True, exist_ok=True)
    paths = launch.record_paths(jobs_dir, name)
    staging = Path(tempfile.mkdtemp(prefix=f".{name}.upload.", dir=jobs_dir))
    secrets: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
            for member in archive:
                if member.name == ".secrets":
                    handle = archive.extractfile(member)
                    secrets = remote.read_secret_stream(handle.read() if handle else b"")
                    continue
                if not safe_member(member):
                    raise Refusal(f"the upload holds {member.name!r}, which is not a plain file or folder in it")
                archive.extract(member, staging, **({"filter": "tar"} if hasattr(tarfile, "tar_filter") else {}))
        job_text = (staging / f"{name}.job.yaml").read_text()
        if paths["job"].is_file() and paths["job"].read_text() != job_text:
            raise Refusal(f"{paths['job']}: a job of this name was started with another job file; give another --name")
        snap = staging / f"{name}.tasks"
        reused = paths["snapshot"].exists()
        if snap.is_dir() and not reused:
            os.rename(snap, paths["snapshot"])
        files = staging / f"{name}.files"
        if files.is_dir():
            if paths["files"].exists():
                shutil.rmtree(paths["files"])
            os.rename(files, paths["files"])
        stage = staging / "stage"
        if stage.is_dir():
            stage_files([(p, p.name) for p in stage.iterdir() if p.is_file()], jobs_dir)
        os.replace(staging / f"{name}.job.yaml", paths["job"])
        os.replace(staging / f"{name}.run.json", paths["record"])
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    record = json.loads(paths["record"].read_text())
    link = jobs_dir / name
    if record.get("job_folder") and record["job_folder"] != name and not link.is_symlink() and not link.exists():
        link.symlink_to(record["job_folder"])
    problems = check_harbor()
    if problems:
        raise NotReady("; ".join(problems))
    paths["exit"].unlink(missing_ok=True)
    pid = launch.start_detached(paths["record"], launch.harbor_env(record, secrets=secrets))
    print(json.dumps({"pid": pid, "log": str(paths["log"]), "job_dir": str(jobs_dir / record.get("job_folder", name)),
                      "snapshot": "reused" if reused else "written", "secrets_received": sorted(secrets)}))
    return OK


# regrade --------------------------------------------------------------------------------------------------------------


def resolve_job(given: str, jobs_dir: Path) -> tuple[Path, str]:
    """A job by its folder or its name in the jobs folder: (jobs folder, job name)."""
    path = Path(given).expanduser()
    if path.exists() or path.is_symlink():
        return path.parent.resolve(), path.name
    if (jobs_dir / given).exists() or (jobs_dir / given).is_symlink():
        return jobs_dir, given
    raise Refusal(f"no job {given} (looked in {jobs_dir})")


def cmd_regrade(args) -> int:
    dataset = find_dataset(args, required=False)
    jobs_dir, name = resolve_job(args.job, local_jobs_dir(args, dataset))
    paths = launch.record_paths(jobs_dir, name)
    record = json.loads(paths["record"].read_text()) if paths["record"].is_file() else {}
    job_dir = (jobs_dir / name).resolve()
    if not (job_dir / "config.json").is_file():
        raise Refusal(f"{jobs_dir / name} is not a Harbor job folder (no config.json)")
    source = json.loads((job_dir / "config.json").read_text())
    if args.tasks == ["snapshot"] or not args.tasks:
        index = paths["snapshot"] / tasks_mod.INDEX
        if index.is_file():
            task_paths = [paths["snapshot"] / row["harbor"] for row in json.loads(index.read_text())]
        elif args.tasks:
            raise Refusal(f"{name} has no snapshot of its tasks ({paths['snapshot']}); name the tasks with --tasks")
        else:
            task_paths = [Path(t["path"]) for t in source.get("tasks") or [] if t.get("path")]
            say("note: the job has no snapshot, so it is graded again with its tasks as they are now")
    elif args.tasks == ["current"]:
        if not record.get("tasks"):
            raise Refusal(f"{name} has no record of where its tasks came from ({paths['record']})")
        task_paths = [Path(t["source"]) for t in record["tasks"]]
    else:
        task_paths = [Path(t).expanduser().resolve() for t in args.tasks]
    for t in task_paths:
        if not (t / "task.toml").is_file():
            raise Refusal(f"{t}: no task.toml")
    rname = plan_mod.check_name(args.name, "--name") if args.name else \
        f"{name}-regrade-{datetime.datetime.now():%Y%m%d-%H%M}"
    neutral = bool(record.get("neutral_names")) or job_dir.name != name
    folder = tasks_mod.job_folder(jobs_dir, rname, neutral)
    env_cfg = {"type": (source.get("environment") or {}).get("type") or "docker"}
    if (source.get("environment") or {}).get("import_path"):
        env_cfg["import_path"] = source["environment"]["import_path"]
    job = {"job_name": folder, "jobs_dir": str(jobs_dir)}
    if args.concurrent:
        job["n_concurrent_trials"] = args.concurrent
    job.update(environment=env_cfg, source_jobs=[{"action": "regrade", "type": "local", "path": str(job_dir)}],
               tasks=[{"path": str(t)} for t in task_paths])
    rpaths = launch.record_paths(jobs_dir, rname)
    rrecord = {"tool": f"rollout-harness {__version__}", "name": rname, "job_folder": folder, "jobs_dir": str(jobs_dir),
               "kind": "regrade", "source_job": name, "tasks": [{"path": str(t)} for t in task_paths],
               "monitor": False if args.monitor is False else True, "monitor_forced": args.monitor is True,
               "monitor_switch": plan_mod.monitor_switch(dataset.monitor if dataset is not None else None),
               "host": socket.gethostname(), "env_names": [], "host_env": {}, "unset_env": [],
               "pythonpath": [p for p in record.get("pythonpath") or [] if Path(p).is_dir()],
               "command": list(args.argv)}
    job_file = rpaths["job"]
    text = plan_mod.header(rrecord, str(job_file)) + dump(job)
    if args.dry_run:
        out(args, {"job_file": str(job_file), "job": job, "text": text}, text)
        return OK
    problems = check_harbor()
    if problems:
        raise NotReady("; ".join(problems))
    load_secrets(args, dataset, optional=True)  # a verifier that calls a judge reads its key from the environment
    write_job_file(job_file, text)
    if folder != rname and not (jobs_dir / rname).is_symlink():
        (jobs_dir / rname).symlink_to(folder)
    rrecord.update(job_file=str(job_file), started_at=stamp())
    rpaths["record"].write_text(json.dumps(rrecord, indent=2) + "\n")
    say(f"regrade {rname}: {name}, with {len(task_paths)} task(s) from "
        f"{'its snapshot' if paths['snapshot'] in task_paths[0].parents else 'the paths given'}")
    code = subprocess.run(launch.harbor_command(job_file), env=launch.harbor_env(rrecord),
                          stdout=2 if args.json else None).returncode
    rpaths["exit"].write_text(f"{code}\n")
    out(args, {"job": rname, "job_dir": str(jobs_dir / folder), "job_file": str(job_file), "harbor_exit": code})
    return OK if code == 0 else HARBOR_FAILED


# report ---------------------------------------------------------------------------------------------------------------


def cmd_report(args) -> int:
    dataset = find_dataset(args, required=False)
    settings = dict(dataset.report) if dataset is not None else {}
    jobs_dir = local_jobs_dir(args, dataset)
    job_dirs = []
    for given in args.jobs:
        folder, name = resolve_job(given, jobs_dir)
        job_dirs.append((folder / name).resolve())
    rep = report_mod.build(
        job_dirs,
        tau=args.tau if args.tau is not None else float(settings.get("tau", 1.0)),
        rules=args.rule or settings.get("invalid"),
        checks=[] if args.no_checks else settings.get("checks"),
        leading=args.leading or settings.get("leading"),
        baseline=args.baseline or settings.get("baseline"),
        profiles=dataset.profiles if dataset is not None else {},
    )
    text = report_mod.markdown(rep)
    if args.out:
        Path(args.out).write_text(json.dumps(rep, indent=2, default=str) if args.json else text)
    out(args, rep, text)
    unmet = [c for c in rep["checks"] if c["holds"] is False]
    return PROBLEMS if args.check and unmet else OK


# status and pull ------------------------------------------------------------------------------------------------------


def cmd_status(args) -> int:
    dataset = find_dataset(args, required=False)
    if args.host:
        tool = remote.remote_tool(args.remote_tool)
        answer = remote.tool_json(args.host, tool, ["status", "--json", "--jobs-dir", remote_jobs_dir(args, dataset),
                                                    "--limit", str(args.limit), *args.jobs], timeout=120)
        rows = answer["data"] or []
    else:
        jobs_dir = local_jobs_dir(args, dataset)
        rows = [launch.job_status(jobs_dir, n) for n in (args.jobs or launch.list_jobs(jobs_dir)[: args.limit])]
    lines = []
    for r in rows:
        progress = f"{r['trials_finished']}/{r['trials_expected'] or '?'} trials"
        lines.append(f"{r['name']}: {r['state']}{'' if r['exit'] is None else ' (exit ' + str(r['exit']) + ')'}, "
                     f"{progress}, {r['job_dir']}")
    out(args, rows, "\n".join(lines) if lines else "no jobs")
    return OK


def cmd_pull(args) -> int:
    dataset = find_dataset(args, required=False)
    tool = remote.remote_tool(args.remote_tool)
    rjobs = remote_jobs_dir(args, dataset)
    into = Path(args.into).expanduser().resolve() if args.into else local_jobs_dir(
        argparse.Namespace(jobs_dir=None), dataset)
    poll = float(os.environ.get("ROLLOUT_HARNESS_POLL", "60"))
    while True:
        rows = remote.tool_json(args.host, tool, ["status", "--json", "--jobs-dir", rjobs, *args.jobs],
                                timeout=120)["data"] or []
        running = [r["name"] for r in rows if r["state"] == "running"]
        if not args.wait or not running:
            break
        say(f"waiting for {', '.join(running)} on {args.host}")
        time.sleep(poll)
    pulled = []
    for r in rows:
        if r["state"] == "not started" and not r["records"]:
            raise Refusal(f"{args.host}: no job {r['name']} in {rjobs}")
        name, folder = r["name"], r["job_folder"]
        entries = [name] + ([folder] if folder != name else []) + [
            f"{name}{s}" for s in (".tasks", ".job.yaml", ".run.json", ".log", ".exit", ".pid")]
        got = remote.pull(args.host, str(Path(r["job_dir"]).parent), entries, into)
        pulled.append({"job": name, "state": r["state"], "into": str(into), "entries": got})
        say(f"{name} ({r['state']}): {', '.join(got)} into {into}")
    out(args, pulled)
    return OK


# check and monitor ----------------------------------------------------------------------------------------------------


def check_facts(args, dataset) -> tuple[dict, list[str], list[str]]:
    from rollout_harness._releases import cache_root

    facts = {
        "version": __version__, "package": str(Path(__file__).parent), "python": sys.executable,
        "harbor": harbor_version(), "harbor_built_for": HARBOR, "harbor_command": harbor_executable(),
        "cache": str(cache_root()), "home": str(Path.home()), "machine": socket.gethostname(),
    }
    problems = check_required(args.require) + check_harbor()
    warnings: list[str] = []
    for module in ("claude_code", "codex", "antigravity"):
        try:
            importlib.import_module(f"rollout_harness.{module}")
        except Exception as error:  # noqa: BLE001
            problems.append(f"rollout_harness.{module}: does not load ({type(error).__name__}: {error})")
    for config in args.config:
        cfg = load_configs([Path(config).expanduser().resolve()])
        problems += [f"{config}: {p}" for p in check_agents(cfg)]
        hosts = setup_hosts(cfg)
        if hosts:
            warnings.append(f"{config} opens {', '.join(hosts)} outside the agent's run")
    if dataset is not None:
        facts["dataset"] = {"file": str(dataset.path), "pins": dataset.pins, "profiles": list(dataset.profiles)}
        problems += pin_problems(dataset, __version__, harbor_version())
        for profile in dataset.profiles.values():
            try:
                agent = dataset_mod.agent_config(dataset, profile)
            except Refusal as refusal:
                problems.append(str(refusal))
                continue
            paths = [str((dataset.root / p).resolve()) for p in profile.pythonpath]
            problems += [f"profile {profile.name}: {p}" for p in agents_load({"agents": [agent]}, paths)]
    if args.jobs_dir:
        jd = Path(args.jobs_dir).expanduser()
        facts["jobs_dir"] = str(jd if jd.is_absolute() else Path.home() / jd)
        facts["jobs_dir_real"] = os.path.realpath(facts["jobs_dir"])
    if getattr(args, "monitor_settings", None) is not None:  # sent by the machine that asks, from its dataset file
        monitor = dataset_mod.Monitor.from_json(json.loads(args.monitor_settings))
    else:
        monitor = dataset.monitor if dataset is not None else None
    collector = machine.collector(monitor, Path(facts["jobs_dir"]) if args.jobs_dir else None)
    facts["collector"] = collector
    strict = args.monitor or (dataset is not None and dataset.defaults.monitor == "required")
    if collector is None:
        if args.monitor:
            problems.append("no monitor to check: the dataset file has no [monitor] table")
    else:
        (problems if strict else warnings).extend(f"the monitor: {p}" for p in collector["problems"])
    return facts, problems, warnings


def cmd_check(args) -> int:
    if args.host:
        tool = remote.remote_tool(args.remote_tool)
        dataset = find_dataset(args, required=False)
        extra = (["--monitor"] if args.monitor else []) + (["--require", args.require] if args.require else [])
        if dataset is not None:
            extra += ["--monitor-settings", json.dumps(monitor_settings(dataset))]
        answer = remote.tool_json(args.host, tool, ["check", "--json", *extra], timeout=120)
        data = answer["data"] or {}
        pins = pin_problems(dataset, data.get("version"), data.get("harbor")) if dataset is not None and data else []
        data["problems"] = [*(data.get("problems") or []), *pins]
        out(args, data, check_text(data))
        if answer["exit"] not in (OK, PROBLEMS):
            return NOT_READY
        return PROBLEMS if data["problems"] else OK
    dataset = find_dataset(args, required=False)
    facts, problems, warnings = check_facts(args, dataset)
    data = {**facts, "problems": problems, "warnings": warnings}
    out(args, data, check_text(data))
    return PROBLEMS if problems else OK


def check_text(data: dict) -> str:
    c = data.get("collector")
    lines = [
        f"rollout-harness {data.get('version')} ({data.get('package')})",
        f"python {data.get('python')}",
        f"harbor {data.get('harbor') or 'not installed'} (built for {data.get('harbor_built_for')}), "
        f"command {data.get('harbor_command') or 'not found'}",
        f"cache {data.get('cache')}",
    ]
    if c is None:
        lines.append("monitor: none named in the dataset file")
    else:
        parts = [f"collector {c['collector']} {c.get('installed') or 'not installed'}"] if c.get("collector") else []
        if c.get("configured"):
            parts.append(f"reporting to {c.get('url')}" + (f" as {c.get('host')}" if c.get("host") else ""))
        if c.get("sync_service"):
            parts.append(f"upload service {c['sync_service']}")
        if not c.get("switched_on", True):
            parts.append("switched off in this environment")
        lines.append("monitor: " + (", ".join(parts) or "named in the dataset file"))
    if data.get("dataset"):
        pins = ", ".join(f"{k} {v}" for k, v in data["dataset"]["pins"].items())
        lines.append(f"dataset {data['dataset']['file']}: pins {pins or 'nothing'}; profiles "
                     f"{', '.join(data['dataset']['profiles'])}")
    lines += [f"warning: {w}" for w in data.get("warnings") or []]
    lines += [f"problem: {p}" for p in data.get("problems") or []]
    lines.append("ok" if not data.get("problems") else f"{len(data['problems'])} problem(s)")
    return "\n".join(lines)


def enrol_script(monitor) -> str:
    """The dataset's enrol script, behind a line that takes the token from standard input when the script reads it
    from a variable, so that the token is never on a command line."""
    if monitor.token_variable and monitor.token_via == "variable":
        name = monitor.token_variable
        return f'IFS= read -r -d "" {name} || true; export {name}; ' + monitor.enrol
    return monitor.enrol


def cmd_monitor(args) -> int:
    dataset = find_dataset(args, required=False)
    monitor = dataset.monitor if dataset is not None else None
    if monitor is None:
        raise Refusal("no monitor: the dataset file has no [monitor] table (see the reference, [monitor])")
    if args.action == "status":
        args.config, args.require, args.jobs_dir = [], None, None
        args.monitor = True
        return cmd_check(args)
    if not monitor.enrol:
        raise Refusal("the dataset file's [monitor] table gives no enrol script")
    load_secrets(args, dataset, optional=True)
    url = args.url or (os.environ.get(monitor.url_variable) if monitor.url_variable else None)
    if not url:
        raise Refusal("no monitor address: give --url"
                      + (f", or set {monitor.url_variable} in the secrets file" if monitor.url_variable else ""))
    token = ""
    if monitor.token_variable:
        token = os.environ.get(monitor.token_variable) or ""
        if not token:
            raise Refusal(f"no token: set {monitor.token_variable} in the secrets file (it is sent on standard input, "
                          "never shown)")
    label = args.label or ""
    where = args.host or "this machine"
    script = enrol_script(monitor)
    say(f"enrols {where} with the monitor at {url}{' as ' + label if label else ''}, through the dataset's enrol script")
    if args.dry_run:
        out(args, {"host": args.host, "url": url, "label": label or None, "script": script})
        return OK
    stdin = token.encode() + (b"\0" if monitor.token_via == "variable" else b"\n") if token else b""
    if args.host:
        done = remote.shell(args.host, f"bash -c {shlex.quote(script)} enrol {shlex.quote(url.rstrip('/'))} "
                                       f"{shlex.quote(label)}", stdin=stdin, capture=False, timeout=1800)
    else:
        done = subprocess.run(["bash", "-c", script, "enrol", url.rstrip("/"), label], input=stdin)
    out(args, {"host": args.host, "url": url, "exit": done.returncode})
    return OK if done.returncode == 0 else NOT_READY


def cmd_fetch(args) -> int:
    from rollout_harness import _releases as r

    fetchers = {
        "claude": (r.fetch_claude, "linux-x64", None),
        "codex": (r.fetch_codex, "linux-x64", "codex.tgz"),
        "agy": (r.fetch_antigravity, "linux_amd64", None),
    }
    fetch, platform, filename = fetchers[args.harness]
    platform = args.platform or platform
    path = r.cached(args.harness, args.version, platform, lambda: fetch(args.version, platform), filename=filename)
    out(args, {"harness": args.harness, "version": args.version, "platform": platform, "path": str(path)}, str(path))
    return OK


def cmd_version(args) -> int:
    out(args, {"version": __version__, "harbor": HARBOR}, __version__)
    return OK


# The parser -----------------------------------------------------------------------------------------------------------

EXIT_CODES = """exit status:
  0   done as asked
  1   problems found (check), or a threshold unmet (report --check)
  2   refused before anything ran: arguments, dataset file, tasks or secrets
  3   this machine, or the one --host names, cannot run it: Harbor, the agents, the collector, SSH
  4   Harbor ran and failed
  70  an error in this tool"""

RUN_EPILOG = """With a dataset file (rollouts.toml, found from the current folder upwards), --model picks a model
profile and the run takes its settings from the file. With -c and no --model, the job configurations given are the
run's (as before datasets had a file). Flags win over the dataset file's defaults.

examples:
  rollout-harness run --model qwen tasks/my-task --k 2 --live
  rollout-harness run --model opus --effort high my-task --round r2 --dry-run
  rollout-harness run --model qwen my-task --host rollouts-1          # on another machine
  rollout-harness run -c opus.yaml tasks/my-task --k 4 -- --debug     # flags after -- go to harbor run

The job file is <jobs-dir>/<name>.job.yaml; run it again with `harbor run -y -c <file>`.

""" + EXIT_CODES


def parser() -> argparse.ArgumentParser:
    fmt = argparse.RawDescriptionHelpFormatter
    top = argparse.ArgumentParser(prog="rollout-harness", description=__doc__.split("\n\n")[0], epilog=EXIT_CODES,
                                  formatter_class=fmt)
    top.add_argument("--version", action="version", version=f"rollout-harness {__version__}")
    sub = top.add_subparsers(dest="command", required=True, metavar="COMMAND",
                             title="commands (rollout-harness COMMAND --help for each)")

    def common(p, dataset=True, json_flag=True):
        if dataset:
            p.add_argument("--dataset", metavar="FILE", help="the dataset file (default: the nearest rollouts.toml "
                                                             "from here upwards, or $ROLLOUTS_FILE)")
        if json_flag:
            p.add_argument("--json", action="store_true", help="print the result as JSON on stdout; messages go to "
                                                               "stderr")

    def secrets(p):
        p.add_argument("--env-file", metavar="FILE", help="the secrets file to load by name (default: the dataset "
                                                          "file's, else the repository's .env.local)")
        p.add_argument("--no-env-file", action="store_true", help="load no secrets file")

    def host(p, what):
        p.add_argument("--host", metavar="HOST", help=f"{what} on this SSH host instead of here")
        p.add_argument("--remote-tool", metavar="COMMAND", help="the tool's command on that host (default: "
                                                                "$ROLLOUT_HARNESS_REMOTE_TOOL, else rollout-harness)")

    run = sub.add_parser("run", help="run a Harbor job for a dataset's model profile, or from job configurations",
                         description="Build a Harbor job file for one run, check the machine, and start harbor run.",
                         epilog=RUN_EPILOG, formatter_class=fmt)
    run.add_argument("tasks", nargs="*", metavar="TASK", help="task folders, or task identifiers in the dataset's "
                                                              "task folders")
    g = run.add_argument_group("what runs")
    g.add_argument("--model", action="append", default=[], metavar="PROFILE",
                   help="a model profile of the dataset file, by name or model (repeatable: one job, several agents)")
    g.add_argument("--effort", metavar="EFFORT", help="the reasoning effort, in place of the profile's")
    g.add_argument("-c", "--config", action="append", default=[], metavar="FILE",
                   help="with --model, a task's exception configuration in place of the profile's; without, a job "
                        "configuration to run (a second one adds its agents)")
    g.add_argument("--agent", action="append", default=[], metavar="TEXT",
                   help="with -c alone: keep the agents whose model_name, name or import_path contains this")
    g = run.add_argument_group("how many")
    g.add_argument("--k", type=int, metavar="N", help="attempts of each task (default: the dataset's)")
    g.add_argument("--concurrent", type=int, metavar="N", help="trials at once (default: the dataset's, else --k)")
    g = run.add_argument_group("names and records")
    g.add_argument("--name", help="the job's name (default: <kind>-[<round>-]<profile>[-<effort>]-<date>-<time>)")
    g.add_argument("--kind", choices=sorted(dataset_mod.KINDS),
                   help="calib, qa or run: starts the default name, so that runs of one kind group together")
    g.add_argument("--round", metavar="NAME", help="the round, such as r2 or pilot: in the name and the record")
    g.add_argument("--family", metavar="NAME", help="the family: in the record, and the folder of the snapshot that "
                                                    "holds the tasks")
    g.add_argument("--jobs-dir", metavar="DIR", help="where jobs are kept (default: the dataset's, else ~/runs/jobs)")
    g.add_argument("--job-file", metavar="FILE", help="where to write the job file (default: <jobs-dir>/<name>.job.yaml)")
    g = run.add_argument_group("integrity")
    g.add_argument("--snapshot", action=argparse.BooleanOptionalAction, default=None,
                   help="run a copy of the tasks kept beside the job for regrading (default: the dataset's)")
    g.add_argument("--neutral-names", action=argparse.BooleanOptionalAction, default=None,
                   help="keep task names out of every folder the sandbox can see (default: the dataset's)")
    g.add_argument("--require-version", action="store_true",
                   help="refuse a task whose name carries no version (<org>/<task-id>-v<n>)")
    g.add_argument("--require", metavar="VERSION", help="refuse to run unless this rollout-harness release is installed")
    g = run.add_argument_group("environment")
    secrets(g)
    g.add_argument("--agent-host", action="append", default=[], metavar="HOST",
                   help="a host, URL or ${VAR} to allow by name for agents that allow its domain (repeatable)")
    g.add_argument("--live", action=argparse.BooleanOptionalAction, default=None,
                   help="mount the trial's folders, so that a monitor can show the run while it runs")
    g.add_argument("--monitor", action=argparse.BooleanOptionalAction, default=None,
                   help="report to the dataset's monitor, or keep this run off it (its off-variable)")
    g.add_argument("--max-turns", metavar="N", help="replace the agents' turn limit (a number, or none)")
    g.add_argument("--setup-timeout", type=float, metavar="SEC", help="seconds allowed for each agent's setup")
    g = run.add_argument_group("where and how")
    host(g, "run")
    g.add_argument("--dry-run", action="store_true", help="print the job file and what the run would write; run "
                                                          "nothing, write nothing")
    g.add_argument("--validate", action="store_true", help="have Harbor check the job file (harbor run --dry-run)")
    common(run)
    run.set_defaults(func=cmd_run)

    rg = sub.add_parser("regrade", help="grade a job's trials again, with its snapshot of its tasks",
                        description="Write a Harbor job file that grades a job's trials again (Harbor's source_jobs), "
                                    "and run it. The tasks are the job's snapshot by default.",
                        epilog=EXIT_CODES, formatter_class=fmt)
    rg.add_argument("job", metavar="JOB", help="the job's folder, or its name in the jobs folder")
    rg.add_argument("--tasks", nargs="+", metavar="TASK",
                    help="snapshot (default), current (the tasks as the dataset holds them now), or task folders")
    rg.add_argument("--name", help="the regrade's name (default: <job>-regrade-<date>-<time>)")
    rg.add_argument("--jobs-dir", metavar="DIR", help="where the job is (default: the dataset's, else ~/runs/jobs)")
    rg.add_argument("--concurrent", type=int, metavar="N", help="trials graded at once (default: Harbor's)")
    rg.add_argument("--monitor", action=argparse.BooleanOptionalAction, default=None, help="as for run")
    rg.add_argument("--dry-run", action="store_true", help="print the job file, run nothing")
    secrets(rg)
    common(rg)
    rg.set_defaults(func=cmd_regrade)

    rp = sub.add_parser("report", help="a round's numbers from its job folders: avg@k, pass@k, invalid runs, checks",
                        description="Report on one or more jobs: per task and model avg@k over valid runs, pass@k, "
                                    "invalid runs and why, per-check tables, each model's dataset numbers, and the "
                                    "dataset file's thresholds.",
                        epilog="invalid-run rules: " + ", ".join(report_mod.INVALID_RULES) + "\n\n" + EXIT_CODES,
                        formatter_class=fmt)
    rp.add_argument("jobs", nargs="+", metavar="JOB", help="job folders, or names in the jobs folder")
    rp.add_argument("--tau", type=float, help="the reward at which a run passes (default: the dataset's, else 1.0)")
    rp.add_argument("--rule", action="append", metavar="RULE", help="an invalid-run rule (repeatable; default: the "
                                                                    "dataset's, else environment and verifier)")
    rp.add_argument("--leading", metavar="MODEL", help="the model expected to do better (profile or model)")
    rp.add_argument("--baseline", metavar="MODEL", help="the model it is compared with")
    rp.add_argument("--no-checks", action="store_true", help="leave out the dataset file's thresholds")
    rp.add_argument("--check", action="store_true", help="exit 1 when a threshold is unmet")
    rp.add_argument("--jobs-dir", metavar="DIR", help="where jobs named by name are")
    rp.add_argument("--out", metavar="FILE", help="also write the report to this file")
    common(rp)
    rp.set_defaults(func=cmd_report)

    st = sub.add_parser("status", help="how jobs stand: running, finished or failed, and trials done",
                        description="Show how jobs started with this tool stand: running, finished, failed, stopped "
                                    "or not started, with the trials done out of those expected.",
                        epilog=EXIT_CODES, formatter_class=fmt)
    st.add_argument("jobs", nargs="*", metavar="JOB", help="job names (default: the latest started with this tool)")
    st.add_argument("--jobs-dir", metavar="DIR", help="the jobs folder (default: the dataset's, else ~/runs/jobs)")
    st.add_argument("--limit", type=int, default=20, help="how many recent jobs to list (default 20)")
    host(st, "look")
    common(st)
    st.set_defaults(func=cmd_status)

    pl = sub.add_parser("pull", help="bring jobs and their records back from a machine",
                        description="Copy jobs from an SSH host into the jobs folder here: each job's folder, its job "
                                    "file, record, snapshot and log. A job's folder is copied whole each time.",
                        epilog=EXIT_CODES, formatter_class=fmt)
    pl.add_argument("jobs", nargs="+", metavar="JOB", help="job names, as run --host gave them")
    pl.add_argument("--host", required=True, metavar="HOST", help="the SSH host the jobs ran on")
    pl.add_argument("--remote-tool", metavar="COMMAND", help="the tool's command on that host (default: "
                                                             "$ROLLOUT_HARNESS_REMOTE_TOOL, else rollout-harness)")
    pl.add_argument("--jobs-dir", metavar="DIR", help="the jobs folder there (default: the dataset's, else ~/runs/jobs)")
    pl.add_argument("--into", metavar="DIR", help="the jobs folder here (default: the dataset's, else ~/runs/jobs)")
    pl.add_argument("--wait", action="store_true", help="wait for running jobs to end first (polls every "
                                                        "$ROLLOUT_HARNESS_POLL seconds, default 60)")
    common(pl)
    pl.set_defaults(func=cmd_pull)

    ck = sub.add_parser("check", help="check this machine (or --host's): the tool, Harbor, the agents, the dataset's "
                                      "pins and profiles, and the monitor's collector",
                        description="Check that this machine, or --host's, can run the dataset's rollouts: the tool's "
                                    "and Harbor's releases against the dataset's pins, that each profile's agent "
                                    "loads, and the collector of the monitor the dataset file names. Exits 1 when it "
                                    "finds a problem.",
                        epilog=EXIT_CODES, formatter_class=fmt)
    ck.add_argument("-c", "--config", action="append", default=[], metavar="FILE", help="a job configuration to check")
    ck.add_argument("--require", metavar="VERSION", help="the rollout-harness release a dataset pins")
    ck.add_argument("--monitor", action="store_true", help="count the collector's problems as problems")
    ck.add_argument("--jobs-dir", metavar="DIR", help="a jobs folder to check against the folders the collector "
                                                      "uploads from")
    ck.add_argument("--monitor-settings", metavar="JSON", help=argparse.SUPPRESS)  # from the machine that asks
    host(ck, "check")
    common(ck)
    ck.set_defaults(func=cmd_check)

    mo = sub.add_parser("monitor", help="the monitor's collector: enrol a machine, or show its state",
                        description="enrol: run the enrol script of the dataset file's [monitor] table on this "
                                    "machine or on --host, with its token from the secrets file sent on standard "
                                    "input. status: the collector's state, as check --monitor gives it.",
                        epilog=EXIT_CODES, formatter_class=fmt)
    mo.add_argument("action", choices=["enrol", "status"])
    mo.add_argument("--url", help="the monitor's address (default: monitor.url-variable from the secrets file)")
    mo.add_argument("--label", help="the machine's name on the monitor (default: the enrol script's)")
    mo.add_argument("--dry-run", action="store_true", help="say what would run, run nothing")
    host(mo, "act")
    secrets(mo)
    common(mo)
    mo.set_defaults(func=cmd_monitor)

    fe = sub.add_parser("fetch", help="fetch a harness's build into the host's cache and print its path",
                        description="Fetch a harness's published build into the cache that the agents copy into "
                                    "containers from, checking it against its published hash, and print its path.",
                        epilog=EXIT_CODES, formatter_class=fmt)
    fe.add_argument("harness", choices=["claude", "codex", "agy"], help="Claude Code, Codex or Antigravity's agy")
    fe.add_argument("version", help="the release, such as 2.1.329")
    fe.add_argument("--platform", help="the build's platform (default: linux-x64, or linux_amd64 for agy)")
    common(fe, dataset=False)
    fe.set_defaults(func=cmd_fetch)

    ve = sub.add_parser("version", help="print the installed release",
                        description="Print the installed release of the tool, and with --json the Harbor release "
                                    "it was built for.")
    common(ve, dataset=False)
    ve.set_defaults(func=cmd_version)

    return top


def launch_parser() -> argparse.ArgumentParser:
    """The command that run --host starts on the other machine: it reads the job from standard input."""
    la = argparse.ArgumentParser(prog="rollout-harness _launch")
    la.add_argument("--jobs-dir", required=True)
    la.add_argument("--name", required=True)
    la.set_defaults(func=cmd_launch, json=True)
    return la


def main(argv: list[str] | None = None) -> int:
    global JSON_MODE
    argv = list(sys.argv[1:] if argv is None else argv)
    harbor_args: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, harbor_args = argv[:cut], argv[cut + 1:]
    if argv[:1] == ["_launch"]:
        args = launch_parser().parse_args(argv[1:])
    else:
        args = parser().parse_args(argv)
    args.harbor_args = harbor_args
    args.argv = ["rollout-harness", *argv] + (["--", *harbor_args] if harbor_args else [])
    JSON_MODE = bool(getattr(args, "json", False))
    try:
        return int(args.func(args) or 0)
    except Refusal as refusal:
        say(f"rollout-harness: {refusal}")
        if JSON_MODE:
            print(json.dumps({"error": str(refusal), "exit": refusal.code}))
        return refusal.code
    except KeyboardInterrupt:
        return 130
    except Exception as error:  # noqa: BLE001
        traceback.print_exc()
        if JSON_MODE:
            print(json.dumps({"error": f"{type(error).__name__}: {error}", "exit": INTERNAL_ERROR}))
        return INTERNAL_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
