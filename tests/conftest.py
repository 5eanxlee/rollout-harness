"""Shared fixtures: a scratch home, a fake Harbor that records what it was given, and a small dataset."""

import json
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from rollout_harness import cli

SECRET_NAMES = ("ANTHROPIC_API_KEY", "DASHSCOPE_API_KEY", "DASHSCOPE_ANTHROPIC_BASE_URL", "AZURE_OPENAI_API_KEY",
                "JUDGE_KEY", "WORKSPACE_URL", "TALLY_REPORTING", "TALLY_URL", "TALLY_TOKEN", "TALLY_LABEL",
                "ROLLOUTS_FILE", "PROXY_API_KEY", "ROLLOUT_HARNESS_SSH", "ROLLOUT_HARNESS_REMOTE_TOOL", "PYTHONPATH")

FAKE_HARBOR = textwrap.dedent("""\
    #!{python}
    import json, os, shutil, sys
    out = {out!r}
    args = sys.argv[1:]
    job = args[args.index('-c') + 1]
    shutil.copy(job, os.path.join(out, 'seen.yaml'))
    open(os.path.join(out, 'argv.txt'), 'w').write(' '.join(args))
    names = ['ANTHROPIC_API_KEY', 'DASHSCOPE_API_KEY', 'TALLY_REPORTING', 'PYTHONPATH', 'PROXY_API_KEY',
             'PROXY_HOSTS', 'PROXY_UPSTREAM', 'ANTHROPIC_BASE_URL', 'JUDGE_KEY']
    json.dump({{n: os.environ.get(n) for n in names}}, open(os.path.join(out, 'env.json'), 'w'))
    sys.exit(int(os.environ.get('FAKE_HARBOR_EXIT', '0')))
""")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Every test has its own home, no secrets in its environment, and Harbor counted as installed."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in SECRET_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TALLY_CONFIG", str(home / "no-collector.toml"))
    monkeypatch.setattr(cli, "check_harbor", lambda: [])
    monkeypatch.setattr(cli, "harbor_version", lambda: "0.25.0")
    return home


@pytest.fixture
def harbor(tmp_path, monkeypatch):
    """A fake harbor command; returns the folder where it leaves the job file, its arguments and its environment."""
    seen = tmp_path / "harbor-saw"
    seen.mkdir()
    path = tmp_path / "bin" / "harbor"
    path.parent.mkdir()
    path.write_text(FAKE_HARBOR.format(python=sys.executable, out=str(seen)))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ROLLOUT_HARNESS_HARBOR", str(path))
    return seen


DATASET = """\
[pins]
harbor = "0.25.0"
tool = "{tool}"
claude-code = "2.1.329"
codex = "0.175.0"

[dataset]
name = "demo"
tasks = ["tasks", "released"]
jobs-dir = "jobs"
secrets = ".env.local"
exceptions = "records/{{task}}/config.yaml"
neutral-words = ["acme"]

[defaults]
k = 1
setup-timeout = 1200
require-task-version = ["tasks"]
monitor = true

[job.environment]
type = "docker"
[job.environment.kwargs]
sandbox_timeout_secs = 28800

[profiles.opus]
model = "anthropic/claude-opus-5-5"
effort = "max"
agent = "json:loads"
env = {{ CLAUDE_CODE_SUBAGENT_MODEL = "claude-opus-5-5", CLAUDE_CODE_EFFORT_LEVEL = "{{effort}}", CLAUDE_CODE_FORK_SUBAGENT = "0", CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS = "28800000" }}

[profiles.qwen]
model = "qwen3.8-max-0902"
effort = "max"
endpoint = "dashscope"
agent = "json:loads"

[profiles.gated]
model = "anthropic/claude-opus-5-5"
effort = "max"
endpoint = "none"
agent = "json:loads"
hosts = ["api.anthropic.com"]
pythonpath = ["infra"]
compose = ["infra/proxy.yaml"]
stage = ["infra/hosts"]
host-env = {{ PROXY_UPSTREAM = "https://api.anthropic.com", PROXY_API_KEY = "${{ANTHROPIC_API_KEY}}", PROXY_HOSTS = "{{jobs_dir}}/hosts" }}
unset-env = ["ANTHROPIC_API_KEY"]

[report]
tau = 1.0
leading = "opus"
baseline = "qwen"
invalid = ["environment", "verifier"]

# A made-up rollout monitor, "tally", whose collector is installed with Harbor
[monitor]
enrol = 'echo "enrol $1 ${{2:-unnamed}}"; [ -n "$TALLY_TOKEN" ] && echo "$1 ${{2:-unnamed}}" > "$HOME/enrolled"'
url-variable = "TALLY_URL"
token-variable = "TALLY_TOKEN"
label-variable = "TALLY_LABEL"
off-variable = "TALLY_REPORTING"
collector = "tally-collector"
startup-hook = "tally_attach.pth"
tested-with = "tally_attach:HARBOR_RELEASES"
config = "~/.config/tally/collector.toml"
config-variable = "TALLY_CONFIG"
config-keys = {{ label = "host", folders = "roots" }}
folders = ["~/runs/jobs"]
service = "tally-upload"
upload-command = "tally upload"
"""


def make_task(root: Path, where: str, task_id: str, name: str, extra: str = "") -> Path:
    task = root / where / task_id
    task.mkdir(parents=True)
    (task / "task.toml").write_text(f'[task]\nname = "{name}"\n[agent]\ntimeout_sec = 3600\n{extra}')
    (task / "instruction.md").write_text("Do the thing.\n")
    return task


@pytest.fixture
def dataset(tmp_path, monkeypatch):
    """A dataset with a rollouts.toml, two tasks still being built and one released, and a secrets file of dummy values."""
    root = tmp_path / "ds"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "rollouts.toml").write_text(DATASET.format(tool=cli.__version__))
    make_task(root, "tasks", "alpha", "org/alpha-v2", '[verifier.env]\nJUDGE = "${JUDGE_KEY:-}"\n')
    make_task(root, "tasks", "beta", "org/beta-v1")
    make_task(root, "released", "gamma", "org/gamma")
    (root / "infra").mkdir()
    (root / "infra" / "proxy.yaml").write_text("services: {}\n")
    (root / "infra" / "hosts").write_text("127.0.0.2 api.anthropic.com\n")
    (root / ".env.local").write_text(
        "DASHSCOPE_ANTHROPIC_BASE_URL=https://ws-1.cn-beijing.maas.aliyuncs.com/apps/anthropic\n"
        "DASHSCOPE_API_KEY=dummy-dashscope\nexport ANTHROPIC_API_KEY='dummy anthropic'\n"
    )
    monkeypatch.chdir(root)
    return root


def run_json(capsys, *argv) -> tuple[int, dict | list | None]:
    code = cli.main([*argv, "--json"])
    text = capsys.readouterr().out.strip()
    return code, (json.loads(text.splitlines()[-1]) if text else None)
