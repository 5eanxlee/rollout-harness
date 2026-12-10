"""Starting Harbor on a written job file, here or detached, and reading back how a job stands.

Each run leaves its records beside Harbor's job folder, in the jobs folder:

    <name>.job.yaml   the Harbor job file, which `harbor run -y -c <name>.job.yaml` runs again as it stands
    <name>.run.json   what the run was: dataset, profiles, versions, tasks, round, family, machine, git state
    <name>.tasks/     the job's snapshot of its tasks, where the dataset keeps them
    <name>.log        Harbor's output, for a run started on another machine
    <name>.pid        the process that runs Harbor there
    <name>.exit       Harbor's exit status, once it has ended

The run's record names the variables Harbor needs and the settings of its environment, never their values.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from rollout_harness.jobfile import expand
from rollout_harness.machine import harbor_executable


def record_paths(jobs_dir: Path, name: str) -> dict[str, Path]:
    return {kind: jobs_dir / f"{name}{suffix}" for kind, suffix in (
        ("job", ".job.yaml"), ("record", ".run.json"), ("snapshot", ".tasks"), ("log", ".log"), ("pid", ".pid"),
        ("exit", ".exit"), ("files", ".files"))}


def harbor_env(record: dict, base: dict[str, str] | None = None, secrets: dict[str, str] | None = None
               ) -> dict[str, str]:
    """Harbor's environment for a run: this one, with the secrets sent for it, the profile's host variables (which a
    Compose overlay reads), the variables it removes, PYTHONPATH for a dataset's own agents, and the variable that
    keeps a run off the monitor."""
    env = dict(os.environ if base is None else base)
    env.update(secrets or {})
    for name, template in (record.get("host_env") or {}).items():
        env[name] = expand(template, env=env)
    for name in record.get("unset_env") or []:
        env.pop(name, None)
    paths = list(record.get("pythonpath") or [])
    if paths:
        env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    switch = record.get("monitor_switch") or {}
    if switch.get("variable"):
        if record.get("monitor") is False:
            env[switch["variable"]] = switch.get("off", "off")
        elif record.get("monitor_forced"):
            env.pop(switch["variable"], None)
    return env


def harbor_command(job_file: Path, extra: list[str] | None = None) -> list[str]:
    harbor = harbor_executable()
    if harbor is None:
        from rollout_harness.errors import NotReady

        raise NotReady("no harbor command found beside rollout-harness or on PATH")
    # -y: a task whose [verifier.env] reads host variables makes Harbor ask before it runs, which needs a terminal
    return [harbor, "run", "-y", "-c", str(job_file), *(extra or [])]


def start_detached(record_file: Path, env: dict[str, str]) -> int:
    """Start Harbor on the record's job file in a session of its own, which outlives this process and the SSH
    connection that started it. Returns the pid of the process that waits for Harbor and writes its exit status."""
    record = json.loads(record_file.read_text())
    paths = record_paths(Path(record["jobs_dir"]), record["name"])
    log = open(paths["log"], "ab")
    # this package's own copy runs the waiting process, wherever it is installed
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from rollout_harness.launch import run_detached; "
            "from pathlib import Path; sys.exit(run_detached(Path(sys.argv[2])))")
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(Path(__file__).resolve().parents[1]), str(record_file)],
        env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    )
    paths["pid"].write_text(f"{proc.pid}\n")
    return proc.pid


def run_detached(record_file: Path) -> int:
    """The process that start_detached starts: run Harbor, then write its exit status beside the job."""
    record = json.loads(record_file.read_text())
    paths = record_paths(Path(record["jobs_dir"]), record["name"])
    paths["exit"].unlink(missing_ok=True)
    code = subprocess.run(harbor_command(paths["job"], record.get("harbor_args"))).returncode
    paths["exit"].write_text(f"{code}\n")
    return code


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def job_status(jobs_dir: Path, name: str) -> dict:
    """How a job stands, from its records and Harbor's folder."""
    paths = record_paths(jobs_dir, name)
    record = {}
    if paths["record"].is_file():
        try:
            record = json.loads(paths["record"].read_text())
        except ValueError:
            record = {}
    folder = jobs_dir / (record.get("job_folder") or name)
    expected = None
    if paths["job"].is_file():
        try:
            job = yaml.safe_load(paths["job"].read_text()) or {}
            if job.get("tasks"):
                expected = len(job["tasks"]) * int(job.get("n_attempts") or 1) * max(1, len(job.get("agents") or []))
        except (OSError, yaml.YAMLError):
            pass
    finished = len(list(folder.glob("*/result.json"))) if folder.is_dir() else 0
    pid = None
    if paths["pid"].is_file():
        try:
            pid = int(paths["pid"].read_text().split()[0])
        except (ValueError, IndexError):
            pid = None
    code = None
    if paths["exit"].is_file():
        try:
            code = int(paths["exit"].read_text().split()[0])
        except (ValueError, IndexError):
            code = None
    if code is not None:
        state = "finished" if code == 0 else "failed"
    elif pid is not None and alive(pid):
        state = "running"
    elif pid is not None:
        state = "stopped"
    elif (folder / "result.json").is_file():
        state = "finished"
    elif folder.is_dir():
        state = "started"
    else:
        state = "not started"
    return {
        "name": name, "state": state, "exit": code, "pid": pid, "trials_finished": finished,
        "trials_expected": expected, "job_dir": str(folder), "job_folder": folder.name,
        "profiles": record.get("profiles"), "started_at": record.get("started_at"), "host": record.get("host"),
        "records": [p.name for p in (paths["job"], paths["record"], paths["snapshot"], paths["log"], paths["exit"])
                    if p.exists()],
    }


def list_jobs(jobs_dir: Path) -> list[str]:
    """The jobs this tool started in a jobs folder, newest first."""
    if not jobs_dir.is_dir():
        return []
    records = sorted(jobs_dir.glob("*.run.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [p.name[: -len(".run.json")] for p in records]
