"""Offline tests of --host: a fake ssh runs the remote side on this machine, in a home of its own."""

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest
import yaml

from conftest import run_json
from rollout_harness import remote

REMOTE_TOOL = """#!{python}
import sys
sys.path.insert(0, {repo!r})
import rollout_harness.cli as c, rollout_harness.machine as m
m.check_harbor = lambda *a: []
c.check_harbor = lambda: []
c.harbor_version = m.harbor_version = lambda: "0.25.0"
sys.exit(c.main(sys.argv[1:]))
"""


@pytest.fixture
def machine(tmp_path, monkeypatch, harbor):
    """A fake SSH host: commands run here, with HOME set to the host's own home."""
    there = tmp_path / "there"
    there.mkdir()
    ssh = tmp_path / "bin" / "ssh"
    # like ssh: start in the host's home; a login shell's profile is left out, so PATH stays the test's
    ssh.write_text(f'#!/bin/bash\nshift\ncd {there}\ncmd="$*"\nexec env HOME={there} bash -c "${{cmd/#bash -lc /bash -c }}"\n')
    ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
    tool = tmp_path / "bin" / "remote-tool"
    tool.write_text(REMOTE_TOOL.format(python=sys.executable, repo=str(Path(__file__).parents[1])))
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ROLLOUT_HARNESS_SSH", str(ssh))
    monkeypatch.setenv("ROLLOUT_HARNESS_REMOTE_TOOL", str(tool))
    return there


def wait_for(path: Path, seconds: float = 20) -> None:
    end = time.time() + seconds
    while not path.exists():
        assert time.time() < end, f"{path} never appeared"
        time.sleep(0.1)


def test_a_run_on_another_machine(dataset, machine, harbor, capsys):
    code, data = run_json(capsys, "run", "--model", "gated", "--name", "calib-h", "--neutral-names", "--host",
                          "rollouts-1", "alpha", "--no-monitor")
    assert code == 0, data
    jobs = Path(data["job_dir"]).parent
    assert str(jobs).startswith(str(machine))  # the remote machine's own jobs folder: <its home>/jobs
    wait_for(jobs / "calib-h.exit")
    assert (jobs / "calib-h.exit").read_text().strip() == "0"
    job = yaml.safe_load((jobs / "calib-h.job.yaml").read_text())
    assert job["tasks"] == [{"path": f"{jobs}/calib-h.tasks/t1"}]
    assert job["environment"]["extra_docker_compose"] == [f"{jobs}/calib-h.files/infra/proxy.yaml"]
    assert (jobs / "calib-h.tasks" / "t1" / "task.toml").is_file() and (jobs / "hosts").is_file()
    assert os.readlink(jobs / "calib-h") == job["job_name"]
    env = json.loads((harbor / "env.json").read_text())
    assert env["PROXY_API_KEY"] == "dummy anthropic"  # the secret arrived, on standard input
    assert env["PYTHONPATH"].split(os.pathsep)[0] == f"{jobs}/calib-h.files/infra"
    assert sorted(data["secrets_sent"]) == ["ANTHROPIC_API_KEY"]
    for path in machine.rglob("*"):  # nothing on the remote disk holds a secret
        if path.is_file():
            assert "dummy" not in path.read_text(errors="replace"), path

    code, rows = run_json(capsys, "status", "--host", "rollouts-1", "--jobs-dir", "jobs", "calib-h")
    assert code == 0 and rows[0]["state"] == "finished"
    into = dataset / "pulled"
    code, pulled = run_json(capsys, "pull", "--host", "rollouts-1", "--jobs-dir", "jobs", "--into", str(into),
                            "calib-h")
    assert code == 0 and "calib-h.run.json" in pulled[0]["entries"]
    assert (into / "calib-h.job.yaml").is_file() and (into / "calib-h").is_symlink()


def test_a_dry_run_on_another_machine_shows_its_paths(dataset, machine, capsys):
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--host", "rollouts-1", "alpha")
    assert code == 0
    assert data["job"]["jobs_dir"] == f"{machine}/jobs"
    assert data["job"]["tasks"][0]["path"].startswith(f"{machine}/jobs/")
    assert not (machine / "jobs").exists()  # nothing written there


def test_a_machine_with_another_release_is_refused(dataset, machine, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace('harbor = "0.25.0"', 'harbor = "0.25.9"'))
    code, data = run_json(capsys, "run", "--model", "qwen", "--host", "rollouts-1", "alpha")
    assert code == 3 and "rollouts-1" in data["error"]


def test_an_unreachable_machine_is_not_ready(dataset, tmp_path, monkeypatch, capsys):
    ssh = tmp_path / "bin2" / "ssh"
    ssh.parent.mkdir()
    ssh.write_text("#!/bin/bash\necho 'ssh: connect to host x: Connection timed out' >&2\nexit 255\n")
    ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ROLLOUT_HARNESS_SSH", str(ssh))
    code, data = run_json(capsys, "check", "--host", "nowhere")
    assert code == 3


def test_secrets_travel_as_nul_separated_pairs(monkeypatch):
    monkeypatch.setenv("A_KEY", "va=lue\nwith newline")
    data = remote.secret_stream(["A_KEY", "UNSET_ONE"])
    assert remote.read_secret_stream(data) == {"A_KEY": "va=lue\nwith newline"}


def test_monitor_enrol_runs_the_datasets_script_with_the_token_on_standard_input(dataset, machine, monkeypatch,
                                                                                capsys):
    monkeypatch.setenv("TALLY_TOKEN", "dummy-token")
    code, data = run_json(capsys, "monitor", "enrol", "--url", "http://monitor.example:8080", "--label", "r1",
                          "--host", "rollouts-1")
    assert code == 0 and data["exit"] == 0
    assert (machine / "enrolled").read_text() == "http://monitor.example:8080 r1\n"  # the token arrived there
    code, data = run_json(capsys, "monitor", "enrol", "--url", "http://monitor.example:8080", "--dry-run")
    assert code == 0 and "dummy-token" not in json.dumps(data)
    assert data["script"].startswith('IFS= read -r -d "" TALLY_TOKEN')
    monkeypatch.delenv("TALLY_TOKEN")
    (dataset / ".env.local").write_text("")
    code, data = run_json(capsys, "monitor", "enrol", "--url", "http://m")
    assert code == 2 and "TALLY_TOKEN" in data["error"]
    code, data = run_json(capsys, "monitor", "enrol")
    assert code == 2 and "TALLY_URL" in data["error"]


def test_monitor_enrol_can_give_the_token_on_the_scripts_standard_input(dataset, monkeypatch, capsys):
    path = dataset / "rollouts.toml"
    text = path.read_text()
    start = text.index("enrol = ")
    script = 'read -r token; [ "$token" = dummy-token ] && echo "$1" > "$HOME/enrolled"'
    path.write_text(text[:start] + f"enrol = '{script}'\ntoken-via = \"stdin\"\n" + text[text.index("\n", start) + 1:])
    monkeypatch.setenv("TALLY_TOKEN", "dummy-token")
    monkeypatch.setenv("TALLY_URL", "http://monitor.example:8080")
    code, data = run_json(capsys, "monitor", "enrol")
    assert code == 0 and (Path.home() / "enrolled").read_text() == "http://monitor.example:8080\n"


def test_check_on_another_machine_compares_its_releases_with_the_pins_here(dataset, machine, capsys):
    code, data = run_json(capsys, "check", "--host", "rollouts-1")
    assert data["version"] and data["harbor"] == "0.25.0"
    assert data["collector"]["collector"] == "tally-collector"  # the [monitor] table here, checked there
    assert not any("pins" in p for p in data["problems"])
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().replace('harbor = "0.25.0"', 'harbor = "0.26.0"'))
    code, data = run_json(capsys, "check", "--host", "rollouts-1")
    assert code == 1 and any("pins 0.26.0" in p for p in data["problems"])
