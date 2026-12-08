"""The rollout-harness command: run Harbor jobs with these agents, check a machine, and fetch a harness's build.

    rollout-harness run -c <job configuration>.yaml [options] <task-dir>... [-- <harbor run flags>]
    rollout-harness check [-c <job configuration>.yaml ...] [--require VERSION]
    rollout-harness fetch <claude|codex|agy> <version> [--platform PLATFORM]
    rollout-harness version

`run` turns a dataset's job configuration into the job file for one run and starts `harbor run` in the environment that
holds this package, so that the configuration's `import_path` agents load with no PYTHONPATH. It sets only what varies
between runs: the tasks, the job's name and folder, attempts and concurrency, and the options below. Everything else is
the configuration's.
"""

from __future__ import annotations

import argparse
import datetime
import importlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from rollout_harness import HARBOR, __version__

VAR = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")
VERSIONED = re.compile(r"-v[0-9]+$")
SHELL_VARS = {"_", "SHLVL", "PWD", "OLDPWD"}


class Refusal(Exception):
    """A problem with the run's inputs, reported without a traceback."""


def say(message: str) -> None:
    print(message, file=sys.stderr)


# The environment ---------------------------------------------------------------------------------------------------


def repo_root(start: Path) -> Path:
    """The git repository that holds `start`, or `start` itself outside one."""
    found = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(found.stdout.strip()) if found.returncode == 0 and found.stdout.strip() else start


def default_env_file(start: Path) -> Path | None:
    """The nearest `.env.local` from `start` up to its repository's root, or, in a git worktree, the main checkout's."""
    root = repo_root(start)
    for folder in (start, *start.parents):
        if (folder / ".env.local").is_file():
            return folder / ".env.local"
        if folder == root:
            break
    common = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True
    )
    if common.returncode == 0 and common.stdout.strip():
        shared = Path(common.stdout.strip()).parent / ".env.local"
        if shared.is_file():
            return shared
    return None


def load_env_file(path: Path) -> list[str]:
    """Load a secrets file as bash's `set -a; source` would, into this process's environment. Returns the names set."""
    script = 'set -a; source "$1" >/dev/null; set +a; env -0'
    loaded = subprocess.run(["bash", "-c", script, "bash", str(path)], capture_output=True, env=dict(os.environ))
    if loaded.returncode != 0:
        raise Refusal(f"{path}: bash could not load it ({loaded.stderr.decode(errors='replace').strip()[:200]})")
    names = []
    for entry in loaded.stdout.split(b"\0"):
        if b"=" not in entry:
            continue
        name, value = entry.decode(errors="replace").split("=", 1)
        if name in SHELL_VARS or os.environ.get(name) == value:
            continue
        os.environ[name] = value
        names.append(name)
    return names


def expand(text: str, *, missing: set[str] | None = None) -> str:
    """Substitute ${VAR} and ${VAR:-default} from the environment; a VAR unset with no default is added to `missing`."""

    def one(match: re.Match) -> str:
        name, default = match.group(1), match.group(2)
        if name in os.environ:
            return os.environ[name]
        if default is not None:
            return default
        if missing is not None:
            missing.add(name)
        return match.group(0)

    return VAR.sub(one, text)


def host_of(value: str) -> str:
    """A hostname from a host or a URL, such as an endpoint's base URL."""
    return urlsplit(value).hostname or value if "://" in value else value


def unset_references(value) -> set[str]:
    """The ${VAR}s, without a default, that `value` names and the environment does not set."""
    missing: set[str] = set()
    expand(yaml.safe_dump(value), missing=missing)
    return missing


# The job file ------------------------------------------------------------------------------------------------------


def load_configs(paths: list[Path]) -> dict:
    """The first configuration, with the agents of any others appended. Relative Compose overlays are made absolute."""
    combined: dict | None = None
    for path in paths:
        cfg = yaml.safe_load(path.read_text()) or {}
        env = cfg.get("environment") or {}
        if env.get("extra_docker_compose"):
            env["extra_docker_compose"] = [str((path.parent / o).resolve()) for o in env["extra_docker_compose"]]
        if combined is None:
            combined = cfg
        else:
            combined.setdefault("agents", []).extend(cfg.get("agents") or [])
    assert combined is not None
    return combined


def select_agents(cfg: dict, patterns: list[str]) -> dict:
    """Keep the agents that any pattern names, by part of their model_name, name or import_path."""
    if not patterns:
        return cfg
    agents = cfg.get("agents") or []
    kept = []
    for pattern in patterns:
        found = [
            a for a in agents
            if any(pattern in str(a.get(key) or "") for key in ("model_name", "name", "import_path"))
        ]
        if not found:
            raise Refusal(f"no agent in the configuration matches {pattern!r}")
        kept.extend(a for a in found if a not in kept)
    cfg["agents"] = kept
    return cfg


def same_domain(host: str, allowed: str) -> bool:
    """Whether two hosts share their last two labels, such as a workspace host and its provider's public names."""
    tail = lambda h: ".".join(h.lstrip("*.").split(".")[-2:])  # noqa: E731
    return tail(host) == tail(allowed)


def literal_hosts(cfg: dict, agent_hosts: list[str]) -> dict:
    """Make every allowlisted host literal, since Harbor checks hosts before it expands ${VAR}s.

    A ${VAR} that holds a URL gives its hostname. Each extra host given for agents is added by name to every agent that
    already allows a host in its domain, so that a wildcard's provider host is allowed even where the sandbox enforces
    names exactly.
    """
    missing: set[str] = set()
    extra = []
    for given in agent_hosts:
        value = expand(given)
        if VAR.search(value):
            say(f"note: --agent-host {given} is unset here, so no host is added for it")
        elif value:
            extra.append(host_of(value))

    def fix(hosts: list[str]) -> list[str]:
        return [host_of(expand(str(h), missing=missing)) for h in hosts]

    env = cfg.get("environment") or {}
    if env.get("extra_allowed_hosts"):
        env["extra_allowed_hosts"] = fix(env["extra_allowed_hosts"])
    for agent in cfg.get("agents") or []:
        hosts = fix(agent.get("extra_allowed_hosts") or [])
        for host in extra:
            if hosts and host not in hosts and any(same_domain(host, h) for h in hosts):
                hosts.append(host)
        if hosts:
            agent["extra_allowed_hosts"] = hosts
        else:
            agent.pop("extra_allowed_hosts", None)
    if missing:
        raise Refusal(f"the configuration's allowed hosts name unset variables: {', '.join(sorted(missing))}")
    return cfg


def task_name(task: Path) -> str:
    with open(task / "task.toml", "rb") as handle:
        return str((tomllib.load(handle).get("task") or {}).get("name") or "")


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
        # ${VAR:-}, as a verifier's judge key is read: optional to Harbor, but a run without it is usually invalid
        empty = sorted({m.group(1) for m in VAR.finditer(text) if m.group(2) == "" and m.group(1) not in os.environ})
        if empty:
            say(f"warning: {task.name}: task.toml reads {', '.join(empty)} from the environment, unset here, so empty")


def build_job(cfg: dict, args: argparse.Namespace, tasks: list[Path], name: str, jobs_dir: Path) -> dict:
    """Set on the configuration only what this run decides."""
    cfg["job_name"] = name
    cfg["jobs_dir"] = str(jobs_dir)
    cfg.pop("orchestrator", None)  # concurrency is top-level since Harbor 0.23
    cfg.pop("datasets", None)
    cfg["tasks"] = [{"path": str(t)} for t in tasks]
    if args.k is not None:
        cfg["n_attempts"] = args.k
    concurrent = args.concurrent if args.concurrent is not None else args.k
    if concurrent is not None:
        cfg["n_concurrent_trials"] = concurrent
    if args.live:
        cfg.setdefault("environment", {}).setdefault("kwargs", {})["auto_mounting"] = True
    for agent in cfg.get("agents") or []:
        if args.setup_timeout is not None:
            agent["override_setup_timeout_sec"] = float(args.setup_timeout)
        if args.max_turns is not None:
            agent.setdefault("kwargs", {})["max_turns"] = None if args.max_turns == "none" else int(args.max_turns)
    return cfg


# The machine -------------------------------------------------------------------------------------------------------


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


def check_harbor() -> list[str]:
    found = harbor_version()
    supported = ".".join(HARBOR.split(".")[:2])
    if found is None:
        return [f"Harbor is not installed beside rollout-harness ({sys.executable})"]
    if not (found == supported or found.startswith(supported + ".")):
        return [f"Harbor {found} is installed, but these agents are built for Harbor {HARBOR}"]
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


def setup_hosts(cfg: dict) -> list[str]:
    return list(((cfg.get("environment") or {}).get("extra_allowed_hosts")) or [])


# Commands ----------------------------------------------------------------------------------------------------------


def cmd_run(args: argparse.Namespace) -> int:
    configs = [Path(c).expanduser().resolve() for c in args.config]
    for config in configs:
        if not config.is_file():
            raise Refusal(f"no configuration at {config}")
    tasks = [Path(t).expanduser().resolve() for t in args.tasks]
    if not tasks:
        raise Refusal("no tasks given")
    for value, flag in ((args.k, "--k"), (args.concurrent, "--concurrent")):
        if value is not None and value < 1:
            raise Refusal(f"{flag} takes a positive integer")
    if args.max_turns is not None and args.max_turns != "none" and not args.max_turns.isdigit():
        raise Refusal("--max-turns takes a number or none")

    problems = check_required(args.require) + check_harbor()
    if problems:
        raise Refusal("; ".join(problems))

    env_file = Path(args.env_file).expanduser() if args.env_file else (
        None if args.no_env_file else default_env_file(configs[0].parent))
    if env_file is not None:
        if not env_file.is_file():
            raise Refusal(f"no secrets file at {env_file}")
        load_env_file(env_file)

    cfg = load_configs(configs)
    cfg = select_agents(cfg, args.agent)
    cfg = literal_hosts(cfg, args.agent_host)
    missing = unset_references({k: v for k, v in cfg.items() if k != "tasks"})
    if missing:
        source = f" (from {env_file})" if env_file else ""
        raise Refusal(f"the configuration names unset variables{source}: {', '.join(sorted(missing))}")
    problems = check_agents(cfg)
    if problems:
        raise Refusal("; ".join(problems))
    hosts = setup_hosts(cfg)
    if hosts:
        say(f"warning: the configuration opens {', '.join(hosts)} outside the agent's run (environment.extra_allowed_hosts)")
    check_tasks(tasks, args.require_version)

    name = args.name or cfg.get("job_name") or f"run-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    jobs_dir = Path(args.jobs_dir or cfg.get("jobs_dir") or "~/runs/jobs").expanduser().resolve()
    job = build_job(cfg, args, tasks, name, jobs_dir)
    if args.job_file:
        job_file = Path(args.job_file).expanduser().resolve()
        job_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        handle, raw = tempfile.mkstemp(prefix=f"{name}.", suffix=".yaml")
        os.close(handle)
        job_file = Path(raw)
    job_file.write_text(yaml.safe_dump(job, sort_keys=False))

    agents = ", ".join(str(a.get("model_name") or a.get("name") or a.get("import_path")) for a in job.get("agents") or [])
    say(
        f"job {name}: {len(tasks)} task(s), k={job.get('n_attempts', 'default')}, "
        f"{job.get('n_concurrent_trials', 'default')} at once, {agents}; from {', '.join(map(str, configs))}; "
        f"job file {job_file}"
    )
    harbor = harbor_executable()
    if harbor is None:
        raise Refusal("no harbor command found beside rollout-harness or on PATH")
    command = [harbor, "run", "-y", "-c", str(job_file), *args.harbor_args]
    if args.dry_run:
        command.append("--dry-run")
    finished = subprocess.run(command)
    if not args.dry_run:
        say(f"job directory: {jobs_dir / name}")
    return finished.returncode


def cmd_check(args: argparse.Namespace) -> int:
    print(f"rollout-harness {__version__} ({Path(__file__).parent})")
    print(f"python {sys.executable}")
    print(f"harbor {harbor_version() or 'not installed'} (built for {HARBOR}), command {harbor_executable() or 'not found'}")
    from rollout_harness._releases import cache_root

    print(f"cache {cache_root()}")
    problems = check_required(args.require) + check_harbor()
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
            print(f"warning: {config} opens {', '.join(hosts)} outside the agent's run")
    for problem in problems:
        print(f"problem: {problem}")
    print("ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def cmd_fetch(args: argparse.Namespace) -> int:
    from rollout_harness import _releases as r

    fetchers = {
        "claude": (r.fetch_claude, "linux-x64", None),
        "codex": (r.fetch_codex, "linux-x64", "codex.tgz"),
        "agy": (r.fetch_antigravity, "linux_amd64", None),
    }
    fetch, platform, filename = fetchers[args.harness]
    platform = args.platform or platform
    path = r.cached(args.harness, args.version, platform, lambda: fetch(args.version, platform), filename=filename)
    print(path)
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="rollout-harness", description=__doc__.split("\n\n")[0])
    sub = top.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a Harbor job from a dataset's job configuration")
    run.add_argument("tasks", nargs="*", help="task folders")
    run.add_argument("-c", "--config", action="append", required=True,
                     help="a job configuration; a second one adds its agents")
    run.add_argument("--agent", action="append", default=[],
                     help="keep the agents whose model_name, name or import_path contains this (repeatable)")
    run.add_argument("--k", type=int, help="attempts of each task (default: the configuration's)")
    run.add_argument("--concurrent", type=int, help="trials at once (default: --k)")
    run.add_argument("--name", help="the job's name (default: run-<date>-<time>)")
    run.add_argument("--jobs-dir", help="where jobs are written (default: the configuration's, or ~/runs/jobs)")
    run.add_argument("--env-file", help="secrets file to load (default: the repository's .env.local, if any)")
    run.add_argument("--no-env-file", action="store_true", help="load no secrets file")
    run.add_argument("--agent-host", action="append", default=[],
                     help="a host, URL or ${VAR} to allow by name for agents that allow its domain (repeatable)")
    run.add_argument("--live", action="store_true", help="mount the trial's folders, for the rollout monitor's live view")
    run.add_argument("--max-turns", help="replace the agents' turn limit (a number, or none)")
    run.add_argument("--setup-timeout", type=float, help="seconds allowed for each agent's setup")
    run.add_argument("--require-version", action="store_true",
                     help="refuse a task whose name carries no version (<org>/<task-id>-v<n>)")
    run.add_argument("--require", metavar="VERSION", help="refuse to run unless this rollout-harness version is installed")
    run.add_argument("--job-file", help="where to write the job file (default: a temporary file)")
    run.add_argument("--dry-run", action="store_true", help="write the job file and have Harbor validate it, running nothing")
    run.set_defaults(func=cmd_run)

    check = sub.add_parser("check", help="check this machine, and any job configurations given")
    check.add_argument("-c", "--config", action="append", default=[], help="a job configuration to check")
    check.add_argument("--require", metavar="VERSION", help="the rollout-harness version a dataset pins")
    check.set_defaults(func=cmd_check)

    fetch = sub.add_parser("fetch", help="fetch a harness's build into the host's cache and print its path")
    fetch.add_argument("harness", choices=["claude", "codex", "agy"])
    fetch.add_argument("version")
    fetch.add_argument("--platform", help="the build's platform (default: linux-x64, or linux_amd64 for agy)")
    fetch.set_defaults(func=cmd_fetch)

    version = sub.add_parser("version", help="print the installed version")
    version.set_defaults(func=lambda _args: print(__version__) or 0)
    return top


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    harbor_args: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, harbor_args = argv[:cut], argv[cut + 1:]
    args = parser().parse_args(argv)
    args.harbor_args = harbor_args
    try:
        return int(args.func(args) or 0)
    except Refusal as refusal:
        say(f"rollout-harness: {refusal}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
