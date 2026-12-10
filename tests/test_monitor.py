"""Offline tests of the [monitor] table: a made-up collector, "tally", installed with Harbor, and the checks that each
of the table's settings turns on."""

import json
import sys
from pathlib import Path

import pytest

from conftest import run_json
from rollout_harness import dataset as dataset_mod, machine
from rollout_harness.errors import Refusal


@pytest.fixture
def tally(tmp_path, monkeypatch):
    """The collector installed: its package, its startup hook in site-packages, and the module that lists the Harbor
    releases it supports. Returns the folder that stands for Harbor's site-packages."""
    site = tmp_path / "site-packages"
    (site / "tally_collector-1.4.0.dist-info").mkdir(parents=True)
    (site / "tally_collector-1.4.0.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: tally-collector\nVersion: 1.4.0\n")
    (site / "tally_attach.pth").write_text("")
    (site / "tally_attach.py").write_text('HARBOR_RELEASES = ("0.25",)\n')
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.delitem(sys.modules, "tally_attach", raising=False)
    monkeypatch.setattr(machine.site, "getsitepackages", lambda: [str(site)])
    monkeypatch.setattr(machine, "harbor_version", lambda: "0.25.0")
    monkeypatch.setattr(machine, "service_state", lambda unit: "active")
    return site


def configure(home: Path, text: str) -> None:
    path = home / "no-collector.toml"  # the file TALLY_CONFIG names in every test
    path.write_text(text)


def test_a_ready_collector_has_no_problems(dataset, tally, isolated, capsys):
    configure(isolated, f'url = "http://monitor.example"\ntoken = "t"\nhost = "r1"\nroots = ["{dataset / "jobs"}"]\n')
    code, data = run_json(capsys, "check", "--monitor", "--jobs-dir", str(dataset / "jobs"))
    c = data["collector"]
    assert c["installed"] == "1.4.0" and c["startup_hook"] and c["configured"] and c["host"] == "r1"
    assert c["tested_harbor"] == ["0.25"] and c["sync_service"] == "active" and c["problems"] == []
    assert '"t"' not in json.dumps(data)  # the token itself is never shown


def test_each_setting_finds_its_own_problem(dataset, tally, isolated, monkeypatch):
    configure(isolated, 'url = "http://monitor.example"\n')
    (tally / "tally_attach.pth").unlink()
    (tally / "tally_attach.py").write_text('HARBOR_RELEASES = ("0.24",)\n')
    monkeypatch.setattr(machine, "service_state", lambda unit: "inactive")
    monkeypatch.setenv("TALLY_REPORTING", "off")
    monitor = dataset_mod.load(dataset / "rollouts.toml").monitor
    found = machine.collector(monitor, dataset / "elsewhere")["problems"]
    assert any("startup hook, tally_attach.pth" in p for p in found)
    assert any("no monitor address or token" in p for p in found)
    assert any("does not list Harbor 0.25.0" in p for p in found)
    assert any(p.startswith("TALLY_REPORTING is off") for p in found)
    assert any("tally-upload service is inactive" in p for p in found)
    assert any("outside the folders the collector uploads from" in p and "tally upload" in p for p in found)
    assert not any(p.startswith("TALLY_REPORTING") for p in
                   machine.collector(monitor, None, ignore_switch=True)["problems"])  # what --monitor asks for


def test_a_status_command_reports_anything_else(dataset, tally, isolated):
    configure(isolated, 'url = "http://monitor.example"\ntoken = "t"\n')
    monitor = dataset_mod.load(dataset / "rollouts.toml").monitor
    monitor.status = 'echo "the queue for $ROLLOUT_HARNESS_JOBS_DIR is full" >&2; exit 1'
    found = machine.collector(monitor, Path("/srv/jobs"))["problems"]
    assert found[-1] == "the queue for /srv/jobs is full"
    monitor.status = "true"
    assert machine.collector(monitor, None)["problems"] == []


def test_monitor_settings_are_checked_when_the_file_is_read(dataset):
    path = dataset / "rollouts.toml"
    text = path.read_text()
    path.write_text(text.replace("[monitor]\n", "[monitor]\nservices = \"x\"\n"))
    with pytest.raises(Refusal, match="unknown setting services"):
        dataset_mod.load(path)
    path.write_text(text.replace('off-variable = "TALLY_REPORTING"', 'off-variable = "TALLY REPORTING"'))
    with pytest.raises(Refusal, match="not a variable's name"):
        dataset_mod.load(path)
    path.write_text(text.replace("[monitor]\n", '[monitor]\ntoken-via = "argument"\n'))
    with pytest.raises(Refusal, match="token-via"):
        dataset_mod.load(path)


def test_without_a_monitor_table_nothing_is_monitored(dataset, harbor, capsys):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text().split("# A made-up rollout monitor")[0])
    code, data = run_json(capsys, "check")
    assert data["collector"] is None and not any("monitor" in w for w in data["warnings"])
    code, data = run_json(capsys, "monitor", "status")
    assert code == 2 and "no [monitor] table" in data["error"]
    code, data = run_json(capsys, "run", "--model", "qwen", "--name", "off", "--no-monitor", "alpha")
    assert code == 0 and json.loads((harbor / "env.json").read_text())["TALLY_REPORTING"] is None
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--no-monitor", "alpha")
    assert any("changes nothing" in w for w in data["warnings"]) and "TALLY_REPORTING" not in data["text"]
    path.write_text(path.read_text().replace("monitor = true", 'monitor = "required"'))
    with pytest.raises(Refusal, match="no \\[monitor\\] table"):
        dataset_mod.load(path)


def test_monitor_forces_a_run_onto_the_monitor(dataset, harbor, capsys, monkeypatch):
    monkeypatch.setenv("TALLY_REPORTING", "off")
    code, data = run_json(capsys, "run", "--model", "qwen", "--name", "on", "--monitor", "alpha")
    assert code == 0 and json.loads((harbor / "env.json").read_text())["TALLY_REPORTING"] is None
    code, data = run_json(capsys, "run", "--dry-run", "--model", "qwen", "--no-monitor", "alpha")
    assert "#   TALLY_REPORTING=off harbor run -y -c " in data["text"]
