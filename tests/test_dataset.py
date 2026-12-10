"""Offline tests of runs from a dataset file: profiles, names, snapshots, neutral names, records, regrade and status."""

import json
import os
from pathlib import Path

import pytest
import yaml

from conftest import make_task, run_json
from rollout_harness import cli, dataset as dataset_mod, tasks as tasks_mod
from rollout_harness.errors import Refusal


def dry(capsys, *argv):
    code, data = run_json(capsys, "run", "--dry-run", *argv)
    assert code == 0, data
    return data


# The dataset file ---------------------------------------------------------------------------------------------------


def test_unknown_settings_are_refused(dataset):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace("[defaults]\n", "[defaults]\nsnapshots = true\n"))
    with pytest.raises(Refusal, match="unknown setting snapshots"):
        dataset_mod.load(path)


def test_an_endpoint_the_harness_cannot_reach_is_refused(dataset):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text() + '\n[profiles.bad]\nharness = "codex"\nmodel = "x"\nendpoint = "dashscope"\n')
    with pytest.raises(Refusal, match="not one codex reaches"):
        dataset_mod.load(path)


def test_profiles_by_name_or_model(dataset):
    ds = dataset_mod.load(dataset / "rollouts.toml")
    assert ds.profile("qwen").name == "qwen"
    assert ds.profile("qwen3.8-max-0902").name == "qwen"
    with pytest.raises(Refusal, match="no model profile"):
        ds.profile("gemini")


@pytest.mark.parametrize("endpoint,host,variable", [
    ("anthropic", "api.anthropic.com", "ANTHROPIC_API_KEY"),
    ("bedrock", "bedrock-runtime.${AWS_REGION}.amazonaws.com", "AWS_BEARER_TOKEN_BEDROCK"),
    ("vertex", "aiplatform.googleapis.com", "ANTHROPIC_VERTEX_PROJECT_ID"),
    ("foundry", "${ANTHROPIC_FOUNDRY_RESOURCE}.services.ai.azure.com", "ANTHROPIC_FOUNDRY_API_KEY"),
])
def test_claude_code_endpoints(endpoint, host, variable):
    profile = dataset_mod.Profile(name="p", harness="claude-code", model="m", endpoint=endpoint)
    hosts, env, _ = dataset_mod.endpoint_settings(profile)
    assert hosts[0] == host and variable in env


def test_codex_on_azure_names_its_provider():
    profile = dataset_mod.Profile(name="p", harness="codex", model="openai/gpt", endpoint="azure",
                                  base_url="https://acct.cognitiveservices.azure.com/openai/v1")
    hosts, env, kwargs = dataset_mod.endpoint_settings(profile)
    assert hosts == ["https://acct.cognitiveservices.azure.com/openai/v1"]
    assert env == {"AZURE_OPENAI_API_KEY": "${AZURE_OPENAI_API_KEY}"}
    assert kwargs["config"]["model_providers"]["azure"]["env_key"] == "AZURE_OPENAI_API_KEY"


def test_the_dataset_file_is_found_upwards(dataset, monkeypatch):
    monkeypatch.chdir(dataset / "tasks" / "alpha")
    assert dataset_mod.find(Path.cwd()) == dataset / "rollouts.toml"


# The job file -------------------------------------------------------------------------------------------------------


def test_a_profile_becomes_the_job_files_agent(dataset, capsys):
    data = dry(capsys, "--model", "opus", "alpha")
    job = data["job"]
    agent = job["agents"][0]
    assert agent["model_name"] == "anthropic/claude-opus-5-5"
    assert agent["kwargs"] == {"version": "2.1.329", "reasoning_effort": "max"}
    assert agent["override_setup_timeout_sec"] == 1200.0
    assert agent["extra_allowed_hosts"] == ["api.anthropic.com"]
    assert agent["env"]["ANTHROPIC_API_KEY"] == "${ANTHROPIC_API_KEY}"  # named, never its value
    assert agent["env"]["CLAUDE_CODE_EFFORT_LEVEL"] == "max"
    assert job["n_attempts"] == 1 and job["n_concurrent_trials"] == 1
    assert job["environment"] == {"type": "docker", "kwargs": {"sandbox_timeout_secs": 28800}}
    assert job["tasks"] == [{"path": str(dataset / "tasks" / "alpha")}]
    assert job["job_name"].startswith("calib-opus-")
    assert "dummy" not in data["text"]


def test_effort_flag_reaches_kwargs_env_and_name(dataset, capsys):
    data = dry(capsys, "--model", "opus", "--effort", "high", "alpha")
    agent = data["job"]["agents"][0]
    assert agent["kwargs"]["reasoning_effort"] == "high" and agent["env"]["CLAUDE_CODE_EFFORT_LEVEL"] == "high"
    assert data["job"]["job_name"].startswith("calib-opus-high-")


def test_dashscope_workspace_host_is_added_by_name(dataset, capsys):
    data = dry(capsys, "--model", "qwen", "alpha")
    assert data["job"]["agents"][0]["extra_allowed_hosts"] == [
        "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "*.maas.aliyuncs.com",
        "ws-1.cn-beijing.maas.aliyuncs.com"]


def test_without_secrets_hosts_stay_variables_in_a_dry_run(dataset, capsys):
    data = dry(capsys, "--model", "qwen", "--no-env-file", "alpha")
    assert data["job"]["agents"][0]["extra_allowed_hosts"][-1] == "${DASHSCOPE_ANTHROPIC_BASE_URL}"


def test_round_kind_and_name(dataset, capsys):
    data = dry(capsys, "--model", "qwen", "--kind", "qa", "--round", "r2", "alpha")
    assert data["job"]["job_name"].startswith("qa-r2-qwen-")
    data = dry(capsys, "--model", "qwen", "--name", "my-job", "alpha")
    assert data["job"]["job_name"] == "my-job"
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--name", "bad/name", "alpha")
    assert code == 2


def test_tasks_by_folder_or_by_id(dataset, capsys):
    by_id = dry(capsys, "--model", "qwen", "beta", "gamma")
    by_path = dry(capsys, "--model", "qwen", "tasks/beta", str(dataset / "released" / "gamma"))
    assert by_id["job"]["tasks"] == by_path["job"]["tasks"]


def test_version_is_required_only_where_the_dataset_says(dataset, capsys):
    make_task(dataset, "tasks", "delta", "org/delta")
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "delta")
    assert code == 2 and "no version" in data["error"]
    dry(capsys, "--model", "qwen", "gamma")  # released: no version needed


def test_exceptions_replace_the_profile_for_their_task(dataset, capsys):
    own = dataset / "records" / "beta" / "config.yaml"
    own.parent.mkdir(parents=True)
    own.write_text(yaml.safe_dump({"environment": {"type": "docker"}, "agents": [
        {"import_path": "json:loads", "model_name": "qwen3.8-max-0902", "kwargs": {"version": "2.1.283"}},
        {"import_path": "json:loads", "model_name": "anthropic/claude-opus-5-5", "kwargs": {"version": "2.1.283"}}]}))
    data = dry(capsys, "--model", "qwen", "beta")
    assert [a["model_name"] for a in data["job"]["agents"]] == ["qwen3.8-max-0902"]
    assert data["job"]["agents"][0]["kwargs"]["version"] == "2.1.283"
    assert data["job"]["agents"][0]["override_setup_timeout_sec"] == 1200.0
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "alpha", "beta")
    assert code == 2 and "run them one at a time" in data["error"]


def test_k_is_required_where_the_dataset_has_no_default(dataset, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace("k = 1\n", ""))
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "alpha")
    assert code == 2 and "--k is required" in data["error"]


def test_locked_settings_and_live_rules(dataset, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace(
        "monitor = true\n", 'monitor = true\nlocked = ["max-turns"]\nlive-profiles = ["qwen"]\nlive-max-k = 7\n'))
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--max-turns", "9", "alpha")
    assert code == 2 and "not a run setting" in data["error"]
    code, data = run_json(capsys, "run", "--dry-run", "--model", "opus", "--live", "alpha")
    assert code == 2 and "--live is for qwen alone" in data["error"]
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--live", "--k", "8", "alpha")
    assert code == 2
    data = dry(capsys, "--model", "qwen", "--live", "--k", "2", "alpha")
    assert data["job"]["environment"]["kwargs"]["auto_mounting"] is True


def test_sandbox_lifetime_from_the_tasks(dataset, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace("require-task-version", 'sandbox-lifetime = "tasks"\nrequire-task-version'))
    data = dry(capsys, "--model", "qwen", "alpha", "beta")
    assert data["job"]["environment"]["kwargs"]["sandbox_timeout_secs"] == 3600 + 600 + 3600


def test_a_gpu_task_runs_alone_where_the_dataset_asks(dataset, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace("monitor = true\n", "monitor = true\ngpu-tasks-alone = true\n"))
    make_task(dataset, "tasks", "gpu", "org/gpu-v1", "[environment]\ngpus = 1\n")
    data = dry(capsys, "--model", "qwen", "--k", "4", "gpu")
    assert data["job"]["n_concurrent_trials"] == 1


def test_a_proxied_profile_carries_its_overlay_and_host_variables(dataset, capsys):
    data = dry(capsys, "--model", "gated", "alpha")
    job, record = data["job"], data["record"]
    assert job["environment"]["extra_docker_compose"] == [str(dataset / "infra" / "proxy.yaml")]
    assert "env" not in job["agents"][0] or "ANTHROPIC_API_KEY" not in job["agents"][0]["env"]
    assert record["host_env"]["PROXY_API_KEY"] == "${ANTHROPIC_API_KEY}"
    assert record["host_env"]["PROXY_HOSTS"] == str(dataset / "jobs") + "/hosts"
    assert record["unset_env"] == ["ANTHROPIC_API_KEY"] and record["pythonpath"] == [str(dataset / "infra")]
    assert "PYTHONPATH=" in data["text"].splitlines()[2]


# Snapshots and neutral names ----------------------------------------------------------------------------------------


def test_neutral_names_hide_the_task_from_every_mounted_path(dataset, capsys):
    data = dry(capsys, "--model", "qwen", "--neutral-names", "--family", "swe", "alpha", "beta")
    job = data["job"]
    assert job["job_name"].startswith("j") and len(job["job_name"]) == 13
    assert [Path(t["path"]).name for t in job["tasks"]] == ["t1", "t2"]
    assert all(Path(t["path"]).parent.name == "swe" for t in job["tasks"])
    assert "alpha" not in job["job_name"] and all("alpha" not in t["path"] for t in job["tasks"])


def test_a_jobs_folder_that_names_a_task_is_refused(dataset, capsys):
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--neutral-names", "--jobs-dir",
                          str(dataset / "runs-of-beta"), "alpha")
    assert code == 2 and "'beta'" in data["error"]
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--neutral-names", "--jobs-dir",
                          str(dataset / "ACME"), "alpha")
    assert code == 2


def test_neutral_folder_is_derived_from_the_jobs_folder_and_the_name(tmp_path):
    import hashlib

    expected = "j" + hashlib.sha256(f"{os.path.realpath(tmp_path)}\0calib-qwen-1".encode()).hexdigest()[:12]
    assert tasks_mod.neutral_folder(tmp_path, "calib-qwen-1") == expected


def test_snapshot_is_written_once_and_reused(dataset):
    ds = dataset_mod.load(dataset / "rollouts.toml")
    found = [tasks_mod.resolve(t, ds.root, ds.task_dirs) for t in ("alpha", "beta")]
    folder = dataset / "jobs" / "j1.tasks"
    places, written = tasks_mod.write_snapshot(folder, found, True)
    assert written and [p.name for p in places] == ["t1", "t2"]
    index = json.loads((folder / "tasks.json").read_text())
    assert [r["task"] for r in index] == ["alpha", "beta"] and all(len(r["sha256"]) == 64 for r in index)
    (dataset / "tasks" / "alpha" / "instruction.md").write_text("changed\n")
    again, written = tasks_mod.write_snapshot(folder, found, True)
    assert not written and again == places
    assert (places[0] / "instruction.md").read_text() == "Do the thing.\n"  # never rewritten
    with pytest.raises(Refusal, match="never added to"):
        tasks_mod.planned_snapshot(folder, found + [tasks_mod.resolve("gamma", ds.root, ds.task_dirs)], True)


def test_a_snapshot_indexed_by_task_id_alone_is_read(dataset):
    """A snapshot whose index names tasks by id alone, as a script of a dataset's own may write it, resumes as it is."""
    ds = dataset_mod.load(dataset / "rollouts.toml")
    alpha = tasks_mod.resolve("alpha", ds.root, ds.task_dirs)
    folder = dataset / "jobs" / "old.tasks"
    (folder / "swe" / "t1").mkdir(parents=True)
    (folder / "swe" / "t1" / "task.toml").write_text('[task]\nname = "org/alpha-v2"\n')
    (folder / "tasks.json").write_text(json.dumps([{"task": "alpha", "harbor": "swe/t1"}]))
    assert tasks_mod.planned_snapshot(folder, [alpha], True) == [folder / "swe" / "t1"]


# Real runs, with a fake Harbor ---------------------------------------------------------------------------------------


def test_a_run_writes_its_snapshot_records_and_harbor_environment(dataset, harbor, capsys):
    code, data = run_json(capsys, "run", "--model", "gated", "--name", "calib-x", "--neutral-names", "--no-monitor",
                          "alpha")
    assert code == 0, data
    jobs = dataset / "jobs"
    assert (jobs / "calib-x").is_symlink() and os.readlink(jobs / "calib-x").startswith("j")
    assert (jobs / "calib-x.tasks" / "t1" / "task.toml").is_file()
    assert (jobs / "hosts").read_text() == "127.0.0.2 api.anthropic.com\n" and oct((jobs / "hosts").stat().st_mode)[-3:] == "644"
    seen = yaml.safe_load((harbor / "seen.yaml").read_text())
    assert seen == yaml.safe_load((jobs / "calib-x.job.yaml").read_text())
    env = json.loads((harbor / "env.json").read_text())
    assert env["TALLY_REPORTING"] == "off"  # the monitor's off-variable keeps the run off it
    assert env["PROXY_API_KEY"] == "dummy anthropic" and env["ANTHROPIC_API_KEY"] is None  # held by the proxy
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(dataset / "infra")
    record = json.loads((jobs / "calib-x.run.json").read_text())
    assert record["exit"] == 0 and record["profiles"] == ["gated"] and record["dataset"]["commit"] is None
    for path in jobs.rglob("*"):
        if path.is_file():
            assert "dummy" not in path.read_text(errors="replace"), path
    assert (harbor / "argv.txt").read_text().startswith("run -y -c ")


def test_a_rerun_under_the_same_name_with_another_job_is_refused(dataset, harbor, capsys):
    assert run_json(capsys, "run", "--model", "qwen", "--name", "same", "alpha")[0] == 0
    code, data = run_json(capsys, "run", "--model", "qwen", "--name", "same", "--k", "3", "alpha")
    assert code == 2 and "another job file" in data["error"]


def test_a_failed_harbor_exits_4(dataset, harbor, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_HARBOR_EXIT", "1")
    code, data = run_json(capsys, "run", "--model", "qwen", "alpha")
    assert code == 4 and data["harbor_exit"] == 1


def test_pins_are_checked_before_a_run(dataset, harbor, capsys, monkeypatch):
    monkeypatch.setattr(cli, "harbor_version", lambda: "0.25.1")
    code, data = run_json(capsys, "run", "--model", "qwen", "alpha")
    assert code == 3 and "pins 0.25.0" in data["error"]


def test_a_run_that_must_be_on_the_monitor_needs_the_collector(dataset, harbor, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace("monitor = true", 'monitor = "required"'))
    code, data = run_json(capsys, "run", "--model", "qwen", "alpha")
    assert code == 3 and "must be on the monitor" in data["error"]


def test_regrade_uses_the_jobs_snapshot(dataset, harbor, capsys):
    assert run_json(capsys, "run", "--model", "qwen", "--name", "calib-r", "--snapshot", "alpha")[0] == 0
    job_dir = dataset / "jobs" / "calib-r"
    job_dir.mkdir()
    (job_dir / "config.json").write_text(json.dumps({"environment": {"type": "docker"}}))
    code, data = run_json(capsys, "regrade", "calib-r", "--name", "calib-r-regrade-1", "--dry-run")
    assert code == 0
    assert data["job"]["source_jobs"] == [{"action": "regrade", "type": "local", "path": str(job_dir)}]
    assert data["job"]["tasks"] == [{"path": str(dataset / "jobs" / "calib-r.tasks" / "alpha")}]
    code, data = run_json(capsys, "regrade", "calib-r", "--tasks", "current", "--dry-run")
    assert data["job"]["tasks"] == [{"path": str(dataset / "tasks" / "alpha")}]
    code, data = run_json(capsys, "regrade", "calib-r", "--name", "calib-r-regrade-2")
    assert code == 0 and yaml.safe_load((harbor / "seen.yaml").read_text())["source_jobs"][0]["action"] == "regrade"


def test_status_lists_this_tools_jobs(dataset, harbor, capsys):
    assert run_json(capsys, "run", "--model", "qwen", "--name", "calib-s", "alpha")[0] == 0
    code, rows = run_json(capsys, "status")
    assert code == 0 and rows[0]["name"] == "calib-s" and rows[0]["state"] == "finished"
    assert rows[0]["trials_expected"] == 1


# check, help and exit codes -----------------------------------------------------------------------------------------


def test_check_reports_pins_profiles_and_collector(dataset, capsys):
    code, data = run_json(capsys, "check")
    assert data["dataset"]["profiles"] == ["opus", "qwen", "gated"]
    assert data["collector"]["installed"] is None and data["warnings"]
    # without Harbor in the test environment, only the agents' own modules fail to load
    assert all(p.startswith("rollout_harness.") for p in data["problems"])
    assert code == (1 if data["problems"] else 0)
    code, data = run_json(capsys, "check", "--monitor")
    assert code == 1 and any("tally-collector, is not installed" in p for p in data["problems"])


def test_every_command_has_help(capsys):
    for command in ("run", "regrade", "report", "status", "pull", "check", "monitor", "fetch", "version"):
        with pytest.raises(SystemExit) as done:
            cli.main([command, "--help"])
        assert done.value.code == 0
        assert capsys.readouterr().out.strip()
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    assert "_launch" not in text and "exit status" in text


def test_refusals_answer_in_json(dataset, capsys):
    code, data = run_json(capsys, "run", "--model", "nobody", "alpha")
    assert code == 2 and data == {"error": data["error"], "exit": 2}


def test_validate_has_harbor_check_the_job_file_and_runs_nothing(dataset, harbor, capsys, monkeypatch):
    code, _ = run_json(capsys, "run", "--model", "qwen", "--name", "calib-v", "--snapshot", "alpha", "--validate")
    assert code == 0 and (harbor / "argv.txt").read_text().endswith("--dry-run")
    seen = yaml.safe_load((harbor / "seen.yaml").read_text())
    assert seen["tasks"] == [{"path": str(dataset / "tasks" / "alpha")}]  # the snapshot is not written yet
    assert not (dataset / "jobs" / "calib-v.job.yaml").exists() and not (dataset / "jobs" / "calib-v.tasks").exists()
    monkeypatch.setenv("FAKE_HARBOR_EXIT", "2")
    assert run_json(capsys, "run", "--model", "qwen", "alpha", "--validate")[0] == 4


def test_version_and_monitor_status_answer_in_json(dataset, capsys):
    code, data = run_json(capsys, "version")
    assert code == 0 and data == {"version": cli.__version__, "harbor": "0.25.0"}
    code, data = run_json(capsys, "monitor", "status")  # check --monitor: the collector's problems are problems
    assert code == 1 and data["collector"]["installed"] is None
    assert any(p.startswith("the monitor: ") for p in data["problems"])


def test_fetch_puts_a_build_in_the_cache_and_prints_its_path(tmp_path, monkeypatch, capsys):
    from rollout_harness import _releases

    monkeypatch.setenv("ROLLOUT_HARNESS_CACHE", str(tmp_path / "cache"))
    calls = []

    def fake(version, platform):
        calls.append((version, platform))
        return b"a build"

    monkeypatch.setattr(_releases, "fetch_claude", fake)
    code, data = run_json(capsys, "fetch", "claude", "2.1.329")
    assert code == 0 and calls == [("2.1.329", "linux-x64")] and Path(data["path"]).read_bytes() == b"a build"
    assert run_json(capsys, "fetch", "claude", "2.1.329")[1]["path"] == data["path"] and len(calls) == 1


def test_the_launch_command_stays_out_of_help_and_errors(capsys):
    with pytest.raises(SystemExit):
        cli.main(["nonsense"])
    assert "_launch" not in capsys.readouterr().err
