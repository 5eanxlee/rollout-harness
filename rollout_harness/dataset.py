"""The dataset file, rollouts.toml: what a dataset pins, the model profiles it runs, its defaults and its report rules.

A dataset keeps one such file at its root. Nothing in it is a secret: keys are named by their variables, and their
values stay in the dataset's secrets file. Reading the file checks every key, so a misspelt setting is refused rather
than ignored.
"""

from __future__ import annotations

import copy
import os
import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from rollout_harness.errors import Refusal

FILE_NAME = "rollouts.toml"

# harness -> the agent that copies it into the container, and the key of its version in [pins]
HARNESSES = {
    "claude-code": "rollout_harness.claude_code:ClaudeCode",
    "codex": "rollout_harness.codex:Codex",
    "antigravity": "rollout_harness.antigravity:AntigravityCli",
}
# The endpoints each harness can reach, with the hosts the agent's run opens, the variables it is given and any
# agent options. Values in ${...} are read from the environment by Harbor when the trial starts, or by this tool
# where Harbor needs them literal (allowed hosts, Codex's provider address).
ENDPOINTS = {
    "claude-code": ("anthropic", "dashscope", "bedrock", "vertex", "foundry", "custom", "none"),
    "codex": ("openai", "azure", "custom", "none"),
    "antigravity": ("gemini", "custom", "none"),
}
DEFAULT_ENDPOINT = {"claude-code": "anthropic", "codex": "openai", "antigravity": "gemini"}

TOP = {"pins", "dataset", "defaults", "job", "profiles", "report", "monitor"}
DATASET_KEYS = {"name", "family", "tasks", "jobs-dir", "secrets", "exceptions", "neutral-words"}
DEFAULT_KEYS = {
    "k", "concurrent", "setup-timeout", "max-turns", "kind", "require-task-version", "snapshot", "neutral-names",
    "sandbox-lifetime", "monitor", "live", "live-profiles", "live-max-k", "locked", "gpu-tasks-alone",
}
PROFILE_KEYS = {
    "harness", "model", "effort", "endpoint", "key", "base-url", "agent", "pythonpath", "disallowed-tools",
    "max-turns", "hosts", "env", "kwargs", "host-env", "unset-env", "setup-timeout", "compose", "stage", "files",
}
REPORT_KEYS = {"tau", "leading", "baseline", "invalid", "checks"}
MONITOR_KEYS = {
    "enrol", "url-variable", "token-variable", "token-via", "label-variable", "off-variable", "off-value",
    "collector", "startup-hook", "tested-with", "config", "config-variable", "config-keys", "folders", "service",
    "upload-command", "status",
}
CONFIG_KEYS = ("url", "token", "label", "folders")
# A job's kind starts its default name, so that runs of one kind sort and group together: calibration, quality
# assurance, or any other run.
KINDS = {"calib", "qa", "run"}
LOCKABLE = {"k", "concurrent", "max-turns", "setup-timeout", "live", "effort"}


@dataclass
class Defaults:
    k: int | None = None
    concurrent: int | str | None = "k"
    setup_timeout: float | None = None
    max_turns: int | str | None = None
    kind: str = "calib"
    require_task_version: bool | list[str] = False
    snapshot: bool = False
    neutral_names: bool = False
    sandbox_lifetime: int | str | None = None
    monitor: bool | str = True
    live: bool = False
    live_profiles: list[str] | None = None
    live_max_k: int | None = None
    locked: list[str] = field(default_factory=list)
    gpu_tasks_alone: bool = False


@dataclass
class Monitor:
    """A rollout monitor whose collector is installed with Harbor, in Harbor's own environment: how a machine is
    enrolled, how a run is kept off it, and what `check` looks at to tell whether the collector is ready. Every
    setting is optional; a check runs only when its setting is given."""

    enrol: str | None = None             # a bash script; $1 is the monitor's address, $2 the machine's label
    url_variable: str | None = None      # the variable that holds the monitor's address
    token_variable: str | None = None    # the variable that holds the enrolment token
    token_via: str = "variable"          # how the script receives the token: "variable" or "stdin"
    label_variable: str | None = None    # the variable that names the machine on the monitor
    off_variable: str | None = None      # the variable that keeps a run off the monitor ...
    off_value: str = "off"               # ... when it holds this value
    collector: str | None = None         # the collector's package, in Harbor's environment
    startup_hook: str | None = None      # a file in Harbor's site-packages that attaches the collector to each job
    tested_with: str | None = None       # module:attribute, the Harbor releases the collector supports
    config: str | None = None            # the collector's configuration file (TOML)
    config_variable: str | None = None   # a variable that names another configuration file
    config_keys: dict[str, str] = field(default_factory=lambda: {k: k for k in CONFIG_KEYS})
    folders: list[str] = field(default_factory=list)   # the folders it uploads from, when its configuration names none
    service: str | None = None           # a systemd unit that uploads finished trials
    upload_command: str | None = None    # the command that uploads a job afterwards
    status: str | None = None            # a command that reports anything else; it exits 0 when all is well

    def as_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict | None) -> "Monitor | None":
        if not data:
            return None
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Profile:
    """One model as a dataset runs it: its harness, endpoint, effort and agent settings."""

    name: str
    harness: str
    model: str
    effort: str | None = None
    endpoint: str = ""
    key: str | None = None
    base_url: str | None = None
    agent: str | None = None
    pythonpath: list[str] = field(default_factory=list)
    disallowed_tools: list[str] | None = None
    max_turns: int | None = None
    setup_timeout: float | None = None
    hosts: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    kwargs: dict = field(default_factory=dict)
    host_env: dict[str, str] = field(default_factory=dict)
    unset_env: list[str] = field(default_factory=list)
    compose: list[str] = field(default_factory=list)
    stage: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)

    @property
    def import_path(self) -> str:
        return self.agent or HARNESSES[self.harness]

    @property
    def model_id(self) -> str:
        """The model's name without its provider, as Harbor's records give it."""
        return self.model.split("/")[-1]


@dataclass
class Dataset:
    path: Path
    root: Path
    name: str
    family: str | None
    pins: dict[str, str]
    task_dirs: list[str]
    jobs_dir: str
    secrets: str | None
    exceptions: str | None
    neutral_words: list[str]
    defaults: Defaults
    job: dict
    profiles: dict[str, Profile]
    report: dict
    monitor: Monitor | None = None

    def profile(self, name: str) -> Profile:
        if name in self.profiles:
            return self.profiles[name]
        found = [p for p in self.profiles.values() if name in (p.model, p.model_id)]
        if len(found) == 1:
            return found[0]
        raise Refusal(f"{self.path}: no model profile {name!r}; the profiles are {', '.join(self.profiles) or 'none'}")

    def resolve(self, value: str | None) -> Path | None:
        """A path the file gives, from the dataset's root."""
        return None if value is None else (self.root / Path(value).expanduser()).resolve()


def find(start: Path, given: str | None = None) -> Path | None:
    """The dataset file: the one given, else ROLLOUTS_FILE, else the nearest rollouts.toml from `start` upwards."""
    named = given or os.environ.get("ROLLOUTS_FILE")
    if named:
        path = Path(named).expanduser().resolve()
        if path.is_dir():
            path = path / FILE_NAME
        if not path.is_file():
            raise Refusal(f"no dataset file at {path}")
        return path
    for folder in (start, *start.parents):
        if (folder / FILE_NAME).is_file():
            return folder / FILE_NAME
    return None


def _unknown(where: str, table: dict, allowed: set[str]) -> None:
    extra = sorted(set(table) - allowed)
    if extra:
        raise Refusal(f"{where}: unknown setting{'s' if len(extra) > 1 else ''} {', '.join(extra)}; "
                      f"the settings are {', '.join(sorted(allowed))}")


def _table(where: str, value, kind=dict):
    if not isinstance(value, kind):
        raise Refusal(f"{where}: expected a {'table' if kind is dict else kind.__name__}")
    return value


def _positive(where: str, value, *, allow=()) -> int | str | None:
    if value is None or value in allow:
        return value
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Refusal(f"{where}: expected a whole number of 1 or more{' or ' + ', '.join(map(repr, allow)) if allow else ''}")
    return value


def load(path: Path) -> Dataset:
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise Refusal(f"{path}: cannot be read ({error})") from None
    _unknown(str(path), data, TOP)
    pins = {str(k): str(v) for k, v in _table(f"{path}: [pins]", data.get("pins") or {}).items()}

    ds = _table(f"{path}: [dataset]", data.get("dataset") or {})
    _unknown(f"{path}: [dataset]", ds, DATASET_KEYS)
    tasks = ds.get("tasks", ["tasks"])
    tasks = [tasks] if isinstance(tasks, str) else list(_table(f"{path}: dataset.tasks", tasks, list))

    raw = _table(f"{path}: [defaults]", data.get("defaults") or {})
    _unknown(f"{path}: [defaults]", raw, DEFAULT_KEYS)
    defaults = Defaults(
        k=_positive("defaults.k", raw.get("k")),
        concurrent=_positive("defaults.concurrent", raw.get("concurrent", "k"), allow=("k",)),
        setup_timeout=raw.get("setup-timeout"),
        max_turns=raw.get("max-turns"),
        kind=str(raw.get("kind", "calib")),
        require_task_version=raw.get("require-task-version", False),
        snapshot=bool(raw.get("snapshot", False)),
        neutral_names=bool(raw.get("neutral-names", False)),
        sandbox_lifetime=raw.get("sandbox-lifetime"),
        monitor=raw.get("monitor", True),
        live=bool(raw.get("live", False)),
        live_profiles=raw.get("live-profiles"),
        live_max_k=_positive("defaults.live-max-k", raw.get("live-max-k")),
        locked=list(raw.get("locked") or []),
        gpu_tasks_alone=bool(raw.get("gpu-tasks-alone", False)),
    )
    bad = sorted(set(defaults.locked) - LOCKABLE)
    if bad:
        raise Refusal(f"{path}: defaults.locked names {', '.join(bad)}; it can lock {', '.join(sorted(LOCKABLE))}")
    if defaults.kind not in KINDS:
        raise Refusal(f"{path}: defaults.kind is {defaults.kind!r}; the kinds are {', '.join(sorted(KINDS))}")
    if defaults.monitor not in (True, False, "required"):
        raise Refusal(f"{path}: defaults.monitor takes true, false or \"required\"")
    monitor = _monitor(path, data["monitor"]) if "monitor" in data else None
    if defaults.monitor == "required" and monitor is None:
        raise Refusal(f"{path}: defaults.monitor is \"required\", but the file has no [monitor] table")
    if defaults.sandbox_lifetime not in (None, "tasks") and not (
        isinstance(defaults.sandbox_lifetime, int) and defaults.sandbox_lifetime > 0
    ):
        raise Refusal(f"{path}: defaults.sandbox-lifetime takes a number of seconds or \"tasks\"")
    rtv = defaults.require_task_version
    if not isinstance(rtv, bool) and not (isinstance(rtv, list) and all(isinstance(x, str) for x in rtv)):
        raise Refusal(f"{path}: defaults.require-task-version takes true, false or a list of task folders")

    profiles = {}
    for name, table in _table(f"{path}: [profiles]", data.get("profiles") or {}).items():
        profiles[name] = _profile(path, name, _table(f"{path}: [profiles.{name}]", table))
    report = _table(f"{path}: [report]", data.get("report") or {})
    _unknown(f"{path}: [report]", report, REPORT_KEYS)
    for name in defaults.live_profiles or []:
        if name not in profiles:
            raise Refusal(f"{path}: defaults.live-profiles names {name!r}, which is not a profile")
    for name in ("leading", "baseline"):
        if report.get(name) and report[name] not in profiles:
            raise Refusal(f"{path}: report.{name} names {report[name]!r}, which is not a profile")

    return Dataset(
        path=path,
        root=path.parent,
        name=str(ds.get("name") or path.parent.name),
        family=ds.get("family"),
        pins=pins,
        task_dirs=tasks,
        jobs_dir=str(ds.get("jobs-dir", "~/runs/jobs")),
        secrets=ds.get("secrets", ".env.local"),
        exceptions=ds.get("exceptions"),
        neutral_words=list(ds.get("neutral-words") or []),
        defaults=defaults,
        job=_table(f"{path}: [job]", data.get("job") or {}),
        profiles=profiles,
        report=report,
        monitor=monitor,
    )


NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _monitor(path: Path, table) -> Monitor:
    where = f"{path}: [monitor]"
    table = _table(where, table)
    _unknown(where, table, MONITOR_KEYS)
    for key, value in table.items():
        if key == "config-keys":
            _table(f"{path}: monitor.config-keys", value)
        elif key == "folders":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise Refusal(f"{path}: monitor.folders takes a list of folders")
        elif not isinstance(value, str) or not value:
            raise Refusal(f"{path}: monitor.{key} takes a text that is not empty")
        if key.endswith("-variable") and not NAME.match(value):
            raise Refusal(f"{path}: monitor.{key} is {value!r}, which is not a variable's name")
    if table.get("token-via", "variable") not in ("variable", "stdin"):
        raise Refusal(f"{path}: monitor.token-via takes \"variable\" or \"stdin\"")
    keys = dict(table.get("config-keys") or {})
    _unknown(f"{path}: monitor.config-keys", keys, set(CONFIG_KEYS))
    if not all(isinstance(v, str) and v for v in keys.values()):
        raise Refusal(f"{path}: monitor.config-keys takes the name of a key for each entry")
    tested = table.get("tested-with")
    if tested and ":" not in tested:
        raise Refusal(f"{path}: monitor.tested-with takes module:attribute")
    return Monitor(
        enrol=table.get("enrol"),
        url_variable=table.get("url-variable"),
        token_variable=table.get("token-variable"),
        token_via=table.get("token-via", "variable"),
        label_variable=table.get("label-variable"),
        off_variable=table.get("off-variable"),
        off_value=table.get("off-value", "off"),
        collector=table.get("collector"),
        startup_hook=table.get("startup-hook"),
        tested_with=tested,
        config=table.get("config"),
        config_variable=table.get("config-variable"),
        config_keys={k: str(keys.get(k, k)) for k in CONFIG_KEYS},
        folders=list(table.get("folders") or []),
        service=table.get("service"),
        upload_command=table.get("upload-command"),
        status=table.get("status"),
    )


def _profile(path: Path, name: str, table: dict) -> Profile:
    where = f"{path}: [profiles.{name}]"
    _unknown(where, table, PROFILE_KEYS)
    harness = table.get("harness", "claude-code")
    if harness not in HARNESSES:
        raise Refusal(f"{where}: harness {harness!r}; the harnesses are {', '.join(HARNESSES)}")
    if not table.get("model"):
        raise Refusal(f"{where}: no model")
    endpoint = table.get("endpoint", DEFAULT_ENDPOINT[harness])
    if endpoint not in ENDPOINTS[harness]:
        raise Refusal(f"{where}: endpoint {endpoint!r} is not one {harness} reaches; "
                      f"its endpoints are {', '.join(ENDPOINTS[harness])}")
    if endpoint in ("azure", "custom") and not table.get("base-url"):
        raise Refusal(f"{where}: the {endpoint} endpoint needs base-url")
    tools = table.get("disallowed-tools")
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",") if t.strip()]
    pythonpath = table.get("pythonpath") or []
    if endpoint == "none" and table.get("key"):
        raise Refusal(f"{where}: the none endpoint takes no key; name the variables in env or host-env")
    return Profile(
        name=name,
        harness=harness,
        model=str(table["model"]),
        effort=table.get("effort"),
        endpoint=endpoint,
        key=table.get("key"),
        base_url=table.get("base-url"),
        agent=table.get("agent"),
        pythonpath=[pythonpath] if isinstance(pythonpath, str) else list(pythonpath),
        disallowed_tools=tools,
        max_turns=table.get("max-turns"),
        setup_timeout=table.get("setup-timeout"),
        hosts=list(table.get("hosts") or []),
        env={str(k): str(v) for k, v in (table.get("env") or {}).items()},
        kwargs=dict(table.get("kwargs") or {}),
        host_env={str(k): str(v) for k, v in (table.get("host-env") or {}).items()},
        unset_env=list(table.get("unset-env") or []),
        compose=_list(table.get("compose")),
        stage=_list(table.get("stage")),
        files=_list(table.get("files")),
    )


def _list(value) -> list[str]:
    return [value] if isinstance(value, str) else [str(v) for v in (value or [])]


# The agent ------------------------------------------------------------------------------------------------------


def _host(url: str) -> str:
    return urlsplit(url).hostname or url if "://" in url else url


def endpoint_settings(profile: Profile) -> tuple[list[str], dict[str, str], dict]:
    """The hosts, variables and agent options of the profile's endpoint, before the profile's own."""
    e, key, url = profile.endpoint, profile.key, profile.base_url
    if e == "none":  # the profile gives its hosts and variables itself, as an agent behind a gateway does
        return [], {}, {}
    if profile.harness == "claude-code":
        if e == "anthropic":
            return ["api.anthropic.com"], {"ANTHROPIC_API_KEY": f"${{{key or 'ANTHROPIC_API_KEY'}}}"}, {}
        if e == "dashscope":
            url = url or "${DASHSCOPE_ANTHROPIC_BASE_URL}"
            # Model Studio's public names; the workspace's own host is added by name from its base URL
            hosts = ["dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "*.maas.aliyuncs.com", url]
            return hosts, {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_API_KEY": f"${{{key or 'DASHSCOPE_API_KEY'}}}"}, {}
        if e == "bedrock":
            env = {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "${AWS_REGION}",
                   "AWS_BEARER_TOKEN_BEDROCK": f"${{{key or 'AWS_BEARER_TOKEN_BEDROCK'}}}"}
            return ["bedrock-runtime.${AWS_REGION}.amazonaws.com"], env, {}
        if e == "vertex":
            env = {"CLAUDE_CODE_USE_VERTEX": "1", "CLOUD_ML_REGION": "${CLOUD_ML_REGION}",
                   "ANTHROPIC_VERTEX_PROJECT_ID": "${ANTHROPIC_VERTEX_PROJECT_ID}"}
            return ["aiplatform.googleapis.com", "oauth2.googleapis.com"], env, {}
        if e == "foundry":
            env = {"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_RESOURCE": "${ANTHROPIC_FOUNDRY_RESOURCE}",
                   "ANTHROPIC_FOUNDRY_API_KEY": f"${{{key or 'ANTHROPIC_FOUNDRY_API_KEY'}}}"}
            return ["${ANTHROPIC_FOUNDRY_RESOURCE}.services.ai.azure.com"], env, {}
        # custom: an Anthropic-compatible endpoint at base-url
        return [url], {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_API_KEY": f"${{{key or 'ANTHROPIC_API_KEY'}}}"}, {}
    if profile.harness == "codex":
        if e == "openai":
            return ["api.openai.com"], {"OPENAI_API_KEY": f"${{{key or 'OPENAI_API_KEY'}}}"}, {}
        key = key or ("AZURE_OPENAI_API_KEY" if e == "azure" else "OPENAI_API_KEY")
        provider = {
            "name": "Azure OpenAI" if e == "azure" else "Custom",
            "base_url": url,
            "env_key": key,
            "wire_api": "responses",
            "supports_websockets": False,
        }
        config = {"model_provider": e, "model_providers": {e: provider}}
        return [url], {key: f"${{{key}}}"}, {"config": config}
    # antigravity
    if e == "gemini":
        return ["generativelanguage.googleapis.com"], {"GEMINI_API_KEY": f"${{{key or 'GEMINI_API_KEY'}}}"}, {}
    return [url], {"GEMINI_API_KEY": f"${{{key or 'GEMINI_API_KEY'}}}"}, {}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def fill(text: str, values: dict[str, str]) -> str:
    """Replace {effort}, {model} and {model_id} in a profile's text; ${VAR} is left for the environment."""
    out = text
    for name, value in values.items():
        out = out.replace("{" + name + "}", value)
    return out


def agent_config(dataset: Dataset, profile: Profile, effort: str | None = None, *, setup_timeout=None,
                 max_turns=None) -> dict:
    """The job file's agent for one profile, at the dataset's pinned harness version. setup_timeout and max_turns are
    the dataset's defaults, which the profile's own settings replace."""
    version = dataset.pins.get(profile.harness)
    if not version:
        raise Refusal(f"{dataset.path}: [pins] gives no {profile.harness} version, which the {profile.name} profile needs")
    effort = effort or profile.effort
    values = {"effort": effort or "", "model": profile.model, "model_id": profile.model_id}
    model = fill(profile.model, values)
    values.update(model=model, model_id=model.split("/")[-1])
    hosts, env, endpoint_kwargs = endpoint_settings(profile)
    kwargs: dict = {"version": version}
    if effort:
        kwargs["reasoning_effort"] = effort
    if profile.disallowed_tools:
        kwargs["disallowed_tools"] = ",".join(profile.disallowed_tools)
    turns = profile.max_turns if profile.max_turns is not None else max_turns
    if turns is not None:
        kwargs["max_turns"] = None if str(turns) == "none" else int(turns)
    # the profile's own options, then the endpoint's, which the profile's may amend
    kwargs.update({k: copy.deepcopy(v) for k, v in profile.kwargs.items() if k not in endpoint_kwargs})
    kwargs.update(_merge(endpoint_kwargs, {k: v for k, v in profile.kwargs.items() if k in endpoint_kwargs}))
    agent: dict = {"import_path": profile.import_path, "model_name": model}
    setup = profile.setup_timeout if profile.setup_timeout is not None else setup_timeout
    if setup is not None:
        agent["override_setup_timeout_sec"] = float(setup)
    agent["kwargs"] = kwargs
    hosts = list(dict.fromkeys([*hosts, *profile.hosts]))
    if hosts:
        agent["extra_allowed_hosts"] = hosts
    env = {k: fill(v, values) for k, v in {**env, **profile.env}.items()}
    if env:
        agent["env"] = env
    return agent
