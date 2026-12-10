"""Offline tests of runs from job configurations alone (-c without --model): the job file, secrets and refusals."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from rollout_harness import cli

QWEN = {
    "import_path": "json:loads",
    "model_name": "qwen3.8-max-0902",
    "kwargs": {"version": "2.1.329"},
    "extra_allowed_hosts": ["dashscope.aliyuncs.com", "*.maas.aliyuncs.com"],
    "env": {"ANTHROPIC_BASE_URL": "${DASHSCOPE_ANTHROPIC_BASE_URL}", "ANTHROPIC_API_KEY": "${DASHSCOPE_API_KEY}"},
}
OPUS = {
    "import_path": "json:loads",
    "model_name": "anthropic/claude-opus-5-5",
    "kwargs": {"version": "2.1.329"},
    "extra_allowed_hosts": ["api.anthropic.com"],
    "env": {"ANTHROPIC_API_KEY": "${ANTHROPIC_API_KEY}"},
}


@pytest.fixture
def clean_env():
    """The scratch home and clean environment come from conftest's isolated fixture."""


@pytest.fixture
def configs(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    infra = tmp_path / "configs"
    infra.mkdir(parents=True)
    (infra / "opus.yaml").write_text(yaml.safe_dump({"environment": {"type": "docker"}, "agents": [OPUS], "tasks": []}))
    (infra / "qwen.yaml").write_text(yaml.safe_dump({"environment": {"type": "docker"}, "agents": [QWEN], "tasks": []}))
    task = tmp_path / "tasks" / "demo"
    task.mkdir(parents=True)
    (task / "task.toml").write_text('[task]\nname = "org/demo-v2"\n[verifier.env]\nJUDGE = "${JUDGE_KEY:-}"\n')
    harbor = tmp_path / "harbor"
    harbor.write_text(f"#!{sys.executable}\nimport sys, shutil\nshutil.copy(sys.argv[sys.argv.index('-c') + 1], "
                      f"{str(tmp_path / 'seen.yaml')!r})\nopen({str(tmp_path / 'argv.txt')!r}, 'w').write(' '.join(sys.argv[1:]))\n")
    harbor.chmod(harbor.stat().st_mode | stat.S_IEXEC)
    (tmp_path / ".env.local").write_text(
        "DASHSCOPE_ANTHROPIC_BASE_URL=https://ws-1.cn-beijing.maas.aliyuncs.com/apps/anthropic\n"
        "DASHSCOPE_API_KEY=dummy\nexport ANTHROPIC_API_KEY='dummy two'\n"
    )
    return tmp_path


def run(dataset, monkeypatch, *argv):
    monkeypatch.setenv("ROLLOUT_HARNESS_HARBOR", str(dataset / "harbor"))
    monkeypatch.chdir(dataset)
    code = cli.main(["run", *argv])
    seen = dataset / "seen.yaml"
    return code, (yaml.safe_load(seen.read_text()) if seen.exists() else None)


def test_run_writes_the_job_for_one_agent(clean_env, configs, monkeypatch):
    code, job = run(
        configs, monkeypatch, "-c", "configs/qwen.yaml", "-c", "configs/opus.yaml", "--agent", "qwen",
        "--agent-host", "${DASHSCOPE_ANTHROPIC_BASE_URL}", "--k", "4", "--name", "calib", "--jobs-dir", str(configs / "jobs"),
        "--live", "--max-turns", "none", "--setup-timeout", "1200", "--env-file", str(configs / ".env.local"), "tasks/demo",
    )
    assert code == 0
    assert [a["model_name"] for a in job["agents"]] == ["qwen3.8-max-0902"]
    assert job["agents"][0]["extra_allowed_hosts"] == [
        "dashscope.aliyuncs.com", "*.maas.aliyuncs.com", "ws-1.cn-beijing.maas.aliyuncs.com"]
    assert job["agents"][0]["env"]["ANTHROPIC_API_KEY"] == "${DASHSCOPE_API_KEY}"  # Harbor expands secrets itself
    assert job["agents"][0]["kwargs"]["max_turns"] is None
    assert job["agents"][0]["override_setup_timeout_sec"] == 1200.0
    assert job["n_attempts"] == 4 and job["n_concurrent_trials"] == 4
    assert job["job_name"] == "calib" and job["jobs_dir"] == str(configs / "jobs")
    assert job["tasks"] == [{"path": str(configs / "tasks" / "demo")}]
    assert job["environment"]["kwargs"]["auto_mounting"] is True
    assert "dummy" not in (configs / "seen.yaml").read_text()


def test_run_leaves_unset_options_to_the_configuration(clean_env, configs, monkeypatch):
    code, job = run(configs, monkeypatch, "-c", "configs/opus.yaml", "tasks/demo", "--", "-k", "2")
    assert code == 0
    assert "n_attempts" not in job and "n_concurrent_trials" not in job
    assert "override_setup_timeout_sec" not in job["agents"][0]
    assert (configs / "argv.txt").read_text().endswith("-k 2")


def test_run_warns_of_an_empty_judge_key(clean_env, configs, monkeypatch, capsys):
    monkeypatch.delenv("JUDGE_KEY", raising=False)
    code, _ = run(configs, monkeypatch, "-c", "configs/opus.yaml", "tasks/demo")
    assert code == 0 and "reads JUDGE_KEY from the environment, unset here" in capsys.readouterr().err
    monkeypatch.setenv("JUDGE_KEY", "set")
    code, _ = run(configs, monkeypatch, "-c", "configs/opus.yaml", "tasks/demo")
    assert code == 0 and "JUDGE_KEY" not in capsys.readouterr().err


def test_run_refuses_unset_secrets(clean_env, configs, monkeypatch):
    code, job = run(configs, monkeypatch, "-c", "configs/opus.yaml", "--no-env-file", "tasks/demo")
    assert code == 2 and job is None


def test_run_refuses_unversioned_names_when_asked(clean_env, configs, monkeypatch):
    (configs / "tasks" / "demo" / "task.toml").write_text('[task]\nname = "org/demo"\n')
    code, job = run(configs, monkeypatch, "-c", "configs/opus.yaml", "--require-version", "tasks/demo")
    assert code == 2 and job is None


def test_run_refuses_another_harness_version(clean_env, configs, monkeypatch):
    code, job = run(configs, monkeypatch, "-c", "configs/opus.yaml", "--require", "0.0.1", "tasks/demo")
    assert code == 3 and job is None  # the machine holds another release: exit 3


def test_unknown_agent_is_refused():
    with pytest.raises(cli.Refusal):
        cli.select_agents({"agents": [OPUS]}, ["qwen"])


def test_hosts_from_urls_and_missing_variables(clean_env, monkeypatch):
    monkeypatch.setenv("WORKSPACE_URL", "https://ws-9.example.com/v1")
    cfg = cli.literal_hosts({"agents": [{"extra_allowed_hosts": ["${WORKSPACE_URL}"]}]}, [])
    assert cfg["agents"][0]["extra_allowed_hosts"] == ["ws-9.example.com"]
    with pytest.raises(cli.Refusal):
        cli.literal_hosts({"agents": [{"extra_allowed_hosts": ["${NOT_SET_ANYWHERE}"]}]}, [])


def test_extra_hosts_join_only_their_domain(clean_env):
    cfg = cli.literal_hosts({"agents": [dict(OPUS), dict(QWEN)]}, ["ws-1.maas.aliyuncs.com"])
    assert "ws-1.maas.aliyuncs.com" not in cfg["agents"][0]["extra_allowed_hosts"]
    assert "ws-1.maas.aliyuncs.com" in cfg["agents"][1]["extra_allowed_hosts"]


def test_env_file_is_loaded_as_bash_would(tmp_path, monkeypatch):
    monkeypatch.delenv("RH_TEST_A", raising=False)
    monkeypatch.delenv("RH_TEST_B", raising=False)
    env = tmp_path / ".env.local"
    env.write_text('RH_TEST_A="a value"\nexport RH_TEST_B=${RH_TEST_A}-b\n')
    names = cli.load_env_file(env)
    assert os.environ["RH_TEST_A"] == "a value" and os.environ["RH_TEST_B"] == "a value-b"
    assert {"RH_TEST_A", "RH_TEST_B"} <= set(names)


def test_compose_overlays_are_made_absolute(tmp_path):
    config = tmp_path / "infra" / "job.yaml"
    config.parent.mkdir()
    config.write_text(yaml.safe_dump({"environment": {"extra_docker_compose": ["sidecar.json"]}, "agents": []}))
    cfg = cli.load_configs([config])
    assert cfg["environment"]["extra_docker_compose"] == [str((tmp_path / "infra" / "sidecar.json").resolve())]


def test_version_command(capsys):
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == cli.__version__


def test_packaged_version_matches(tmp_path):
    text = (Path(__file__).parents[1] / "rollout_harness" / "__init__.py").read_text()
    assert f'__version__ = "{cli.__version__}"' in text


def test_run_keeps_the_job_file_and_a_record(clean_env, configs, monkeypatch):
    code, job = run(configs, monkeypatch, "-c", "configs/opus.yaml", "--name", "keep", "--jobs-dir",
                    str(configs / "jobs"), "--no-monitor", "tasks/demo")
    assert code == 0
    kept = configs / "jobs" / "keep.job.yaml"
    assert kept.read_text().startswith("# Harbor job file written by rollout-harness")
    assert yaml.safe_load(kept.read_text()) == job
    record = __import__("json").loads((configs / "jobs" / "keep.run.json").read_text())
    assert record["monitor"] is False and (configs / "jobs" / "keep.exit").read_text().strip() == "0"


def test_dry_run_prints_the_job_and_runs_nothing(clean_env, configs, monkeypatch, capsys):
    code, job = run(configs, monkeypatch, "-c", "configs/qwen.yaml", "--no-env-file", "--dry-run", "tasks/demo")
    printed = capsys.readouterr().out
    assert code == 0 and job is None  # Harbor never ran
    assert yaml.safe_load(printed)["agents"][0]["extra_allowed_hosts"][0] == "dashscope.aliyuncs.com"


def test_harbor_failure_exits_4(clean_env, configs, monkeypatch):
    monkeypatch.setenv("FAKE_EXIT", "1")
    harbor = configs / "harbor"
    harbor.write_text(harbor.read_text() + "sys.exit(1)\n")
    code, _ = run(configs, monkeypatch, "-c", "configs/opus.yaml", "tasks/demo")
    assert code == 4
