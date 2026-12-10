"""Offline tests of the report: avg@k, pass@k, invalid runs by the dataset's rules, per-check tables and thresholds."""

import json
from pathlib import Path

import pytest

from conftest import run_json
from rollout_harness import report


def trial(job: Path, name: str, task: str, model: str, reward=None, exc=None, *, effort="max", ctrf=None,
          verdict=None, rewards=None, details=None, steps=None, log=None):
    folder = job / name
    (folder / "verifier").mkdir(parents=True)
    result = {
        "task_name": f"org/{task}",
        "config": {"agent": {"model_name": model, "kwargs": {"reasoning_effort": effort}}},
        "agent_result": {"cost_usd": 0.5},
        "verifier_result": {"rewards": rewards if rewards is not None else ({} if reward is None else {"reward": reward})},
        "exception_info": exc,
    }
    (folder / "result.json").write_text(json.dumps(result))
    if ctrf is not None:
        tests = [{"name": n, "status": "passed" if ok else "failed"} for n, ok in ctrf.items()]
        (folder / "verifier" / "ctrf.json").write_text(json.dumps({"results": {"tests": tests}}))
    if verdict is not None:
        (folder / "verifier" / "verdict.json").write_text(json.dumps(verdict))
    if details is not None:
        (folder / "verifier" / "reward-details.json").write_text(json.dumps(details))
    if steps is not None:
        (folder / "agent").mkdir(exist_ok=True)
        (folder / "agent" / "trajectory.json").write_text(json.dumps({"steps": [
            {"source": "agent", "model_name": m} for m in steps]}))
    if log is not None:
        (folder / "agent").mkdir(exist_ok=True)
        (folder / "agent" / "claude-code.txt").write_text(log)
    return folder


@pytest.fixture
def job(tmp_path):
    job = tmp_path / "jobs" / "calib-x"
    job.mkdir(parents=True)
    trial(job, "alpha__1", "alpha-v1", "anthropic/claude-opus-5-5", 1.0, ctrf={"build": True, "tests": True})
    trial(job, "alpha__2", "alpha-v1", "anthropic/claude-opus-5-5", 0.5, ctrf={"build": True, "tests": False})
    trial(job, "alpha__3", "alpha-v1", "qwen3.8-max-0902", 0.0, ctrf={"build": True, "tests": False})
    trial(job, "alpha__4", "alpha-v1", "qwen3.8-max-0902", None,
          {"exception_type": "DockerBuildError", "exception_message": "no space"})
    trial(job, "beta__1", "beta-v1", "anthropic/claude-opus-5-5", 1.0, verdict={"groups": {"g1": True, "g2": True}})
    trial(job, "beta__2", "beta-v1", "qwen3.8-max-0902", 0.25, verdict={"checks": [{"id": "g1", "ok": True},
                                                                                {"id": "g2", "ok": False}]})
    return job


def test_avg_and_pass_over_valid_runs(job):
    rep = report.build([job], tau=1.0)
    rows = {(r["task"], r["model"]): r for r in rep["per_task"]}
    opus = rows[("alpha-v1", "claude-opus-5-5")]
    assert opus["avg"] == 0.75 and opus["pass"] == 1 and opus["n_valid"] == 2
    qwen = rows[("alpha-v1", "qwen3.8-max-0902")]
    assert qwen["avg"] == 0.0 and qwen["n_invalid"] == 1 and qwen["invalid_reasons"] == ["environment:DockerBuildError"]
    assert rep["dataset"]["qwen3.8-max-0902"]["invalid_rate"] == pytest.approx(1 / 3)


def test_checks_come_from_ctrf_and_verdicts(job):
    rep = report.build([job], leading="claude-opus-5-5", baseline="qwen3.8-max-0902")
    tables = {t["task"]: t for t in rep["items"]}
    alpha = {r["item"]: r for r in tables["alpha-v1"]["rows"]}
    assert alpha["tests"]["counts"]["claude-opus-5-5"] == (1, 2)
    assert alpha["build"]["class"] == "both pass"
    beta = {r["item"]: r for r in tables["beta-v1"]["rows"]}
    assert beta["g2"]["counts"]["qwen3.8-max-0902"] == (0, 1) and beta["g2"]["class"] == "discriminates"


def test_flat_reward_keys_are_checks():
    items = report.item_results({"reward": 0.5, "compiles": 1, "fast": 0, "score": 0.3}, {}, None)
    assert items == {"compiles": 1, "fast": 0}


def test_a_verifier_fault_is_invalid(tmp_path):
    job = tmp_path / "j"
    trial(job, "a__1", "a", "qwen3.8-max-0902", 0.0, details={"outcome": "fault", "reason": "grader crashed"})
    rep = report.build([job])
    assert rep["trials"][0]["invalid"].startswith("verifier:fault")


def test_rules_decide_what_is_invalid(tmp_path):
    job = tmp_path / "j"
    trial(job, "a__1", "a", "qwen3.8-max-0902", 0.0, {"exception_type": "ApiRateLimitError", "exception_message": ""})
    trial(job, "a__2", "a", "qwen3.8-max-0902", 0.0, None, log="API Error: 400 data_inspection_failed")
    trial(job, "a__3", "a", "claude-opus-5-5", 1.0, steps=["claude-opus-5-5", "claude-sonnet-5", "claude-sonnet-5"])
    plain = report.build([job])
    assert [t["invalid"] for t in plain["trials"]] == [None, None, None]
    assert plain["trials"][0]["review"]  # scored, flagged for review
    strict = report.build([job], rules=["environment", "verifier", "harbor-error-policy", "provider-refusal",
                                        "other-model"], leading="claude-opus-5-5")
    reasons = [t["invalid"] or "" for t in strict["trials"]]
    assert reasons[0].startswith("provider:ApiRateLimitError")
    assert "DataInspectionFailed" in reasons[1]
    assert "claude-sonnet-5 made 2" in reasons[2]
    with pytest.raises(Exception, match="unknown invalid-run rule"):
        report.build([job], rules=["nonsense"])


def test_agent_timeout_with_a_reward_is_scored(tmp_path):
    job = tmp_path / "j"
    trial(job, "a__1", "a", "qwen3.8-max-0902", 0.5, {"exception_type": "AgentTimeoutError", "exception_message": ""})
    rep = report.build([job])
    assert rep["trials"][0]["invalid"] is None and rep["per_task"][0]["avg"] == 0.5


def test_thresholds(job):
    checks = [
        {"kind": "avg-at-most", "model": "baseline", "value": 0.4},
        {"kind": "pass-at-least", "model": "leading", "value": 0},
        {"kind": "share-at-least", "model": "baseline", "value": 0.6, "at": 0.2},
        {"kind": "gap-at-least", "value": 0.3},
        {"kind": "invalid-at-most", "value": 0.2},
    ]
    rep = report.build([job], checks=checks, leading="claude-opus-5-5", baseline="qwen3.8-max-0902")
    holds = {c["kind"]: c["holds"] for c in rep["checks"]}
    assert holds == {"avg-at-most": True, "pass-at-least": True, "share-at-least": False, "gap-at-least": True,
                     "invalid-at-most": False}
    text = report.markdown(rep)
    assert "## Thresholds" in text and "## Invalid runs" in text and "## Checks: alpha-v1" in text


def test_report_command_reads_the_dataset_file(dataset, capsys, job):
    path = dataset / "rollouts.toml"
    path.write_text(path.read_text() + '\n[[report.checks]]\nkind = "invalid-at-most"\nvalue = 0.0\n')
    code, data = run_json(capsys, "report", str(job))
    assert code == 0 and data["leading"] == "claude-opus-5-5" and data["baseline"] == "qwen3.8-max-0902"
    assert data["checks"][0]["holds"] is False
    code, _ = run_json(capsys, "report", str(job), "--check")
    assert code == 1


def test_effort_variants_are_reported_apart(tmp_path):
    job = tmp_path / "j"
    trial(job, "a__1", "a", "claude-opus-5-5", 1.0, effort="max")
    trial(job, "a__2", "a", "claude-opus-5-5", 0.0, effort="low")
    rep = report.build([job])
    assert rep["models"] == ["claude-opus-5-5@low", "claude-opus-5-5@max"]


def test_ctrf_speaks_alone_when_it_lists_checks():
    ctrf = {"results": {"tests": [{"name": "f2p/merge", "status": "failed"}, {"name": "build", "status": "passed"}]}}
    items = report.item_results({"reward": 0.0, "f2p_merge": 0, "build_ok": 1}, {"groups": {"g": True}}, ctrf)
    assert items == {"f2p/merge": 0, "build": 1}
