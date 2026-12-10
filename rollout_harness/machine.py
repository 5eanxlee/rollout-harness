"""What this machine holds: Harbor beside the agents, the agents themselves, and a rollout monitor's collector."""

from __future__ import annotations

import importlib
import os
import shutil
import site
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from rollout_harness import HARBOR, __version__

OFF = ("off", "0", "false", "no")


def harbor_version() -> str | None:
    try:
        return metadata.version("harbor")
    except metadata.PackageNotFoundError:
        return None


def harbor_executable() -> str | None:
    """Harbor's command in the environment that holds this package, so that its agents import with no PYTHONPATH."""
    override = os.environ.get("ROLLOUT_HARNESS_HARBOR")
    if override:
        return override
    beside = Path(sys.executable).parent / "harbor"
    return str(beside) if beside.is_file() else shutil.which("harbor")


def check_harbor(pinned: str | None = None) -> list[str]:
    found = harbor_version()
    supported = ".".join(HARBOR.split(".")[:2])
    if found is None:
        return [f"Harbor is not installed beside rollout-harness ({sys.executable})"]
    if not (found == supported or found.startswith(supported + ".")):
        return [f"Harbor {found} is installed, but these agents are built for Harbor {HARBOR}"]
    if pinned and found != pinned:
        return [f"Harbor {found} is installed, but the dataset pins Harbor {pinned}"]
    return []


def check_required(required: str | None) -> list[str]:
    if required and __version__ != required:
        return [f"rollout-harness {__version__} is installed, but {required} is required"]
    return []


def check_agents(cfg: dict) -> list[str]:
    problems = []
    for agent in cfg.get("agents") or []:
        path = agent.get("import_path")
        if not path:
            continue
        module, _, attr = path.partition(":")
        try:
            getattr(importlib.import_module(module), attr)
        except Exception as error:  # noqa: BLE001
            problems.append(f"{path}: does not load here ({type(error).__name__}: {error})")
            continue
        if module.startswith("rollout_harness.") and not (agent.get("kwargs") or {}).get("version"):
            problems.append(f"{path}: no kwargs.version, which these agents require")
    return problems


# A rollout monitor's collector ----------------------------------------------------------------------------------------


def switched_off(monitor, env=None) -> bool:
    """Whether the monitor's off-variable keeps runs off it in this environment."""
    if monitor is None or not monitor.off_variable:
        return False
    value = str((os.environ if env is None else env).get(monitor.off_variable, "")).lower()
    return bool(value) and value in OFF + (monitor.off_value.lower(),)


def service_state(unit: str) -> str | None:
    """A systemd unit's state, as `systemctl is-active` gives it; None where there is no systemd."""
    if not (sys.platform.startswith("linux") and shutil.which("systemctl")):
        return None
    active = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
    return active.stdout.strip() or "unknown"


def collector_config_path(monitor) -> Path | None:
    given = (os.environ.get(monitor.config_variable) if monitor.config_variable else None) or monitor.config
    return Path(given).expanduser() if given else None


def collector(monitor, jobs_dir: Path | None = None, *, ignore_switch: bool = False) -> dict | None:
    """The collector's state on this machine, as facts and problems, by the checks the dataset's [monitor] table
    names; None when the dataset names no monitor. Never includes the token."""
    if monitor is None:
        return None
    state: dict = {"collector": monitor.collector, "installed": None, "startup_hook": None, "configured": None,
                   "url": None, "host": None, "switched_on": not switched_off(monitor), "sync_roots": [],
                   "sync_service": None, "tested_harbor": None, "problems": []}
    problems = state["problems"]
    if monitor.collector:
        try:
            state["installed"] = metadata.version(monitor.collector)
        except metadata.PackageNotFoundError:
            problems.append(f"the collector, {monitor.collector}, is not installed in Harbor's environment "
                            "(rollout-harness monitor enrol)")
            return state
    if monitor.startup_hook:
        state["startup_hook"] = any((Path(p) / monitor.startup_hook).exists() for p in site.getsitepackages())
        if not state["startup_hook"]:
            problems.append(f"the collector's startup hook, {monitor.startup_hook}, is missing, so jobs are not "
                            "reported")
    keys = monitor.config_keys
    data: dict = {}
    path = collector_config_path(monitor)
    if path is not None and path.is_file():
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            problems.append(f"{path} cannot be read")
    from_env = lambda name: os.environ.get(name) if name else None  # noqa: E731
    url = from_env(monitor.url_variable) or data.get(keys["url"]) or ""
    state["url"] = url or None
    state["host"] = from_env(monitor.label_variable) or data.get(keys["label"])
    if path is not None or monitor.url_variable or monitor.token_variable:
        token = from_env(monitor.token_variable) or data.get(keys["token"]) or ""
        state["configured"] = bool(url and (token or not (monitor.token_variable or path)))
        if not state["configured"]:
            where = path or ", ".join(v for v in (monitor.url_variable, monitor.token_variable) if v)
            problems.append(f"the collector has no monitor address or token ({where})")
    state["sync_roots"] = [str(Path(r).expanduser()) for r in data.get(keys["folders"], monitor.folders)]
    if monitor.tested_with:
        module, _, attribute = monitor.tested_with.partition(":")
        try:
            tested = getattr(importlib.import_module(module), attribute, ())
            state["tested_harbor"] = list(tested)
            found = harbor_version()
            if found and tested and not found.startswith(tuple(tested)):
                problems.append(f"the collector does not list Harbor {found} among the releases it supports")
        except Exception:  # noqa: BLE001
            pass
    if not state["switched_on"] and not ignore_switch:
        problems.append(f"{monitor.off_variable} is {os.environ.get(monitor.off_variable)} in this environment, "
                        "which keeps runs off the monitor")
    if monitor.service:
        state["sync_service"] = service_state(monitor.service)
        if state["sync_service"] not in (None, "active"):
            problems.append(f"the {monitor.service} service is {state['sync_service']}, so finished trials are not "
                            "uploaded")
    if jobs_dir is not None and state["sync_roots"]:
        real = os.path.realpath(jobs_dir)
        if not any(real == os.path.realpath(r) or real.startswith(os.path.realpath(r) + os.sep)
                   for r in state["sync_roots"]):
            problems.append(f"{jobs_dir} is outside the folders the collector uploads from "
                            f"({', '.join(state['sync_roots'])}), so its finished trials are not uploaded"
                            + (f"; upload them afterwards with {monitor.upload_command}" if monitor.upload_command
                               else ""))
    if monitor.status:
        env = dict(os.environ, **({"ROLLOUT_HARNESS_JOBS_DIR": str(jobs_dir)} if jobs_dir is not None else {}))
        try:
            done = subprocess.run(["bash", "-c", monitor.status], capture_output=True, text=True, env=env, timeout=120)
            if done.returncode != 0:
                lines = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
                problems.extend(lines[-5:] or [f"its status command exited {done.returncode}"])
        except subprocess.TimeoutExpired:
            problems.append("its status command gave no answer within 120 s")
    return state
