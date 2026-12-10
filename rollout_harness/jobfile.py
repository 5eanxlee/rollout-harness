"""Building a Harbor job file: from job configurations or model profiles, with the secrets named and never written.

Everything here makes an ordinary Harbor job file, which `harbor run -c <file>` runs as it stands. Variables stay
`${VAR}` references, which Harbor expands from its own environment when a trial starts, except where Harbor needs a
literal value before it expands anything: the allowed hosts.
"""

from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from rollout_harness.errors import Refusal

VAR = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")
SHELL_VARS = {"_", "SHLVL", "PWD", "OLDPWD"}


def say(message: str) -> None:
    print(message, file=sys.stderr)


# Secrets ------------------------------------------------------------------------------------------------------------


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
    """Load a secrets file as bash's `set -a; source` would, into this process's environment. Returns the names set.

    The values are never printed or written anywhere by this tool."""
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


def expand(text: str, *, missing: set[str] | None = None, env=None) -> str:
    """Substitute ${VAR} and ${VAR:-default} from the environment (this process's, or `env`); a VAR unset with no
    default is added to `missing`."""
    source = os.environ if env is None else env

    def one(match: re.Match) -> str:
        name, default = match.group(1), match.group(2)
        if name in source:
            return source[name]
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


def references(value) -> set[str]:
    """Every variable that `value` names as ${VAR} or ${VAR:-default}."""
    return {m.group(1) for m in VAR.finditer(yaml.safe_dump(value))}


# Job configurations -------------------------------------------------------------------------------------------------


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


def literal_hosts(cfg: dict, agent_hosts: list[str], *, keep_unset: bool = False) -> dict:
    """Make every allowlisted host literal, since Harbor checks hosts before it expands ${VAR}s.

    A ${VAR} that holds a URL gives its hostname. Each extra host given for agents is added by name to every agent that
    already allows a host in its domain, so that a wildcard's provider host is allowed even where the sandbox enforces
    names exactly. With keep_unset, a host whose variable is unset stays a ${VAR}, for a job file that is only shown.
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
        out = []
        for h in hosts:
            value = expand(str(h), missing=missing)
            value = value if VAR.search(value) else host_of(value)
            if value not in out:
                out.append(value)
        return out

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
    if missing and not keep_unset:
        raise Refusal(f"the configuration's allowed hosts name unset variables: {', '.join(sorted(missing))}")
    return cfg


def expand_codex_providers(cfg: dict, *, keep_unset: bool = False) -> None:
    """Codex reads its provider's address from its own configuration, which Harbor passes on unexpanded."""
    for agent in cfg.get("agents") or []:
        providers = (((agent.get("kwargs") or {}).get("config") or {}).get("model_providers") or {})
        for provider in providers.values():
            if isinstance(provider, dict) and isinstance(provider.get("base_url"), str):
                missing: set[str] = set()
                value = expand(provider["base_url"], missing=missing)
                if missing and not keep_unset:
                    raise Refusal(f"a Codex provider's base_url names unset variables: {', '.join(sorted(missing))}")
                provider["base_url"] = value


def setup_hosts(cfg: dict) -> list[str]:
    return list(((cfg.get("environment") or {}).get("extra_allowed_hosts")) or [])


def apply_run(cfg: dict, *, name: str, jobs_dir: Path, tasks: list[Path], k: int | None, concurrent: int | None,
              live: bool, setup_timeout: float | None, max_turns: str | int | None,
              sandbox_lifetime: int | None = None) -> dict:
    """Set on the configuration only what this run decides."""
    cfg["job_name"] = name
    cfg["jobs_dir"] = str(jobs_dir)
    cfg.pop("orchestrator", None)  # concurrency is top-level since Harbor 0.23
    cfg.pop("datasets", None)
    if k is not None:
        cfg["n_attempts"] = k
    if concurrent is not None:
        cfg["n_concurrent_trials"] = concurrent
    if sandbox_lifetime is not None:
        cfg.setdefault("environment", {}).setdefault("kwargs", {})["sandbox_timeout_secs"] = sandbox_lifetime
    if live:
        cfg.setdefault("environment", {}).setdefault("kwargs", {})["auto_mounting"] = True
    for agent in cfg.get("agents") or []:
        if setup_timeout is not None:
            agent["override_setup_timeout_sec"] = float(setup_timeout)
        if max_turns is not None:
            agent.setdefault("kwargs", {})["max_turns"] = None if str(max_turns) == "none" else int(max_turns)
    cfg["tasks"] = [{"path": str(t)} for t in tasks]
    return cfg


def ordered(job: dict) -> dict:
    """The job file's keys in a readable order: the run's own settings first, then the configuration's."""
    first = ("job_name", "jobs_dir", "n_attempts", "n_concurrent_trials")
    last = ("environment", "verifier", "retry", "agents", "tasks")
    out = {k: job[k] for k in first if k in job}
    out.update({k: v for k, v in job.items() if k not in first and k not in last})
    out.update({k: job[k] for k in last if k in job})
    return out


def dump(job: dict) -> str:
    return yaml.safe_dump(job, sort_keys=False, width=1000)


def copy_job(job: dict) -> dict:
    return copy.deepcopy(job)
