"""The report of a round: Harbor's job folders turned into a dataset's acceptance numbers.

For each task and model: avg@k over valid runs, pass@k (any valid run at or above tau), the invalid runs and why, the
runs scored but needing review, and the first failing step of each run. For each task, a table of its checks with each
model's pass counts. For the dataset: each model's mean avg@k, pass@k rate and invalid-run rate, the gap between two
models, and the dataset's own thresholds checked.

What counts as an invalid run is the dataset's to say, from a fixed set of rules ([report] invalid). The per-check
results come from a CTRF report, ctrf.json, from a grader's verdict.json (groups or checks), and from the flat 0/1
entries of reward.json.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from collections import defaultdict
from pathlib import Path

from rollout_harness.errors import Refusal

SCORED_EXCEPTIONS = {"AgentTimeoutError"}  # scored when the verifier still produced a reward
RULES = {
    "environment": re.compile(r"Environment|Build|Docker|Image|Port|Dependenc|AgentSetup|Install", re.I),
    "compose": re.compile(r"Compose", re.I),
    "credentials": re.compile(r"MissingModelCredential|UnsupportedModelParameters|AgentAuthentication|ModelNotFound",
                              re.I),
}
VERIFIER_EXCEPTION = re.compile(r"Verifier|Reward", re.I)
PROVIDER_REFUSAL = re.compile(r"DataInspectionFailed|data_inspection_failed")
# Harbor 0.25.0 holds a reward invalid unless the agent ended the run itself (ErrorPolicy.reward_valid), and
# result.json does not record that judgement, so it is read here from the exception's type.
HARBOR_INVALID = {
    "sandbox": frozenset({
        "AddTestsDirError", "AgentSetupTimeoutError", "DownloadVerifierDirError", "EnvironmentStartTimeoutError",
        "GKEExecStreamClosedError", "GKEPodNotFoundError", "HealthcheckError", "MemoryLimitExceededError",
        "RuntimeRequestError", "SSHAccessError", "SandboxBuildFailedError", "SandboxLikelyOutOfMemoryError",
    }),
    "provider": frozenset({
        "APIConnectionError", "APIError", "APIResponseValidationError", "AgentAuthenticationError",
        "ApiConnectionClosedError", "ApiConnectionError", "ApiError", "ApiInternalServerError",
        "ApiOverloadedError", "ApiProviderResourceNotFoundError", "ApiRateLimitError", "ApiResponseStalledError",
        "ApiUsageLimitError", "AuthenticationError", "BadRequestError", "BudgetExceededError",
        "InternalServerError", "ModelNotFoundError", "NetworkConnectionError", "NotFoundError",
        "PermissionDeniedError", "RateLimitError", "ServiceUnavailableError", "Timeout", "UnknownApiError",
        "UnprocessableEntityError", "UnsupportedParamsError",
    }),
    "harbor": frozenset({
        "DspyImportError", "MissingExtraError", "RegradeError", "ServiceOperationsUnsupportedError", "VercelScopeError",
    }),
    "cancelled": frozenset({"CancelledError"}),
}
INVALID_RULES = ("environment", "compose", "credentials", "verifier", "harbor-error-policy", "provider-refusal",
                 "other-model")
DEFAULT_RULES = ("environment", "verifier")
# reward.json keys that summarise a run rather than score one item
SUMMARY_KEYS = {"reward", "pass", "scoresValid", "passed_workflows", "total_workflows", "substeps_passed",
                "substeps_total", "verified_items", "total_items", "n_catastrophic", "error", "judge_ran",
                "excluded_workflows", "injection_workflows", "judge_steps", "groups_passed", "groups_total",
                "all_passed", "gate_pass", "grader_error", "items_passed", "items_total", "gross",
                "rmse_score", "global_score"}
AGENT_LOGS = ("claude-code.txt", "codex.txt", "antigravity-cli.txt")
CHECK_KINDS = {"avg-at-most", "pass-at-least", "share-at-least", "share-at-most", "gap-at-least", "invalid-at-most"}


def as_printed(x: float) -> float:
    """Thresholds are compared at the three decimals the report prints, since rewards arrive rounded."""
    return round(x, 3)


def natural(s: str) -> list:
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)]


def tail_text(path: Path, n: int = 65536) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - n))
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


# One trial ----------------------------------------------------------------------------------------------------------


def item_results(rewards: dict, verdict: dict, ctrf: dict | None) -> dict[str, int]:
    """Per-check 0/1 outcomes of one run, from wherever the task's grader records them: a CTRF report, ctrf.json, when
    it lists checks, which then speaks for the run alone; else a verdict.json and reward.json."""
    items: dict[str, int] = {}
    for test in ((ctrf or {}).get("results") or {}).get("tests") or []:
        if isinstance(test, dict) and test.get("name") and test.get("status") in ("passed", "failed"):
            items[str(test["name"])] = int(test["status"] == "passed")
    if items:
        return items
    groups = verdict.get("groups")
    if isinstance(groups, dict):
        items.update({str(k): int(bool(v)) for k, v in groups.items()})
    for c in verdict.get("checks") or []:
        if isinstance(c, dict) and "id" in c:
            items[str(c["id"])] = int(bool(c.get("ok")))
    parts = {str(p["id"]) for p in verdict.get("parts_config") or [] if isinstance(p, dict) and "id" in p}
    if parts:
        parts.add("rest")
    for k, v in rewards.items():
        if k in SUMMARY_KEYS or k in parts or isinstance(v, bool) or not isinstance(v, (int, float)) or v not in (0, 1):
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9_.-]*$", k):
            items.setdefault(k, int(v))
    return items


def scaffold_error_text(trial_dir: Path, exc_msg: str) -> str:
    """The harness's own error text and the end of Harbor's exception, not the agent's tool output."""
    log = ""
    for name in AGENT_LOGS:
        if (trial_dir / "agent" / name).is_file():
            log = tail_text(trial_dir / "agent" / name)
            break
    at = log.rfind("API Error:")
    return (log[at:at + 1200] if at >= 0 else "") + tail_text(trial_dir / "exception.txt", 4096) + (exc_msg or "")[-2000:]


def review_label(trial_dir: Path, exc_type: str, exc_msg: str) -> str:
    """One or two sentences naming why a scored run stopped abnormally, from its own logs."""
    text = scaffold_error_text(trial_dir, exc_msg)
    m = re.search(r"API Error: (\d{3})", text)
    code = m.group(1) if m else None
    if "data_inspection_failed" in text:
        return ("The model provider's content filter refused the agent's context (400 data_inspection_failed), "
                "so the agent stopped early; scored with the verifier's reward.")
    if code == "429" or "rate_limit" in text:
        return "The model API rate-limited the agent (429) until it stopped; scored with the verifier's reward."
    if (code or "").startswith("5") or "overloaded" in text:
        return (f"The model API returned a server error ({code or 'overloaded'}) and the agent stopped; "
                "scored with the verifier's reward.")
    if re.search(r"prompt is too long|context (length|window)", text, re.I):
        return "The agent's context exceeded the model's limit and it stopped; scored with the verifier's reward."
    if code:
        return f"The model API returned an error ({code}) and the agent stopped; scored with the verifier's reward."
    first = (exc_msg or "").strip().splitlines()[0][:120] if (exc_msg or "").strip() else "no message"
    return f"Harbor recorded {exc_type} ({first}); scored with the verifier's reward."


def classify_run(trial_dir: Path, exc: dict | None, reward: float | None, grader_error, rules: set[str]
                 ) -> tuple[str | None, str | None]:
    """(invalid reason, review label) by the dataset's rules; other Harbor exceptions are scored and flagged."""
    exc_type = (exc or {}).get("exception_type") or ""
    if exc:
        for rule in ("environment", "compose", "credentials"):
            if rule in rules and RULES[rule].search(exc_type):
                return f"environment:{exc_type}", None
        if VERIFIER_EXCEPTION.search(exc_type):
            return f"verifier:{exc_type}", None
        if "harbor-error-policy" in rules:
            for failed, types in HARBOR_INVALID.items():
                if exc_type in types:
                    return f"{failed}:{exc_type}", None
    if "provider-refusal" in rules and PROVIDER_REFUSAL.search(
        scaffold_error_text(trial_dir, (exc or {}).get("exception_message") or "")
    ):
        return "provider: the model's provider refused a request (DataInspectionFailed)", None
    if grader_error:
        return f"verifier:{grader_error}", None
    if exc and exc_type in SCORED_EXCEPTIONS:
        return (None, None) if reward is not None else ("verifier:no reward", None)
    if exc:
        return None, review_label(trial_dir, exc_type or "an exception", exc.get("exception_message") or "")
    if reward is None:
        return "verifier:no reward", None
    return None, None


def verifier_file_rewards(trial_dir: Path, r: dict) -> dict:
    """The verifier's own reward file, for a run whose verifier finished but whose reward Harbor did not record."""
    if not (r.get("verifier") or {}).get("finished_at"):
        return {}
    data = read_json(trial_dir / "verifier" / "reward.json")
    if isinstance(data, dict) and data:
        return data
    try:
        return {"reward": float((trial_dir / "verifier" / "reward.txt").read_text().strip())}
    except (OSError, ValueError):
        return {}


def steps_by_model(trial_dir: Path) -> dict[str, int]:
    """Main-chain agent steps by the model that made them, from the ATIF trajectory; subagents left out."""
    data = read_json(trial_dir / "agent" / "trajectory.json")
    counts: dict[str, int] = defaultdict(int)
    for s in (data or {}).get("steps") or []:
        if s.get("source") != "agent" or (s.get("extra") or {}).get("is_sidechain"):
            continue
        name = s.get("model_name") or "?"
        if name not in ("<synthetic>", "?"):
            counts[name] += 1
    return dict(counts)


def other_models(served: dict[str, int], model: str) -> dict[str, int]:
    same = re.compile(re.escape(model) + r"(-\d{8})?")
    return {m: n for m, n in served.items() if not same.fullmatch(m)}


def trial_dirs(job_dir: Path) -> list[Path]:
    return sorted(p.parent for p in job_dir.glob("*/result.json"))


def load_trials(job_dirs: list[Path], rules: set[str], leading: set[str] = frozenset()) -> list[dict]:
    trials = []
    for jd in job_dirs:
        for td in trial_dirs(jd):
            r = read_json(td / "result.json")
            if not isinstance(r, dict):
                continue
            agent_cfg = (r.get("config") or {}).get("agent") or {}
            model = ((r.get("agent_info") or {}).get("model_info") or {}).get("name") or agent_cfg.get("model_name") or "?"
            model = model.split("/")[-1]
            effort = (agent_cfg.get("kwargs") or {}).get("reasoning_effort")
            task = (r.get("task_name") or "?").split("/")[-1]
            reward = None
            vr = (r.get("verifier_result") or {}).get("rewards") or verifier_file_rewards(td, r)
            if "reward" in vr:
                reward = float(vr["reward"])
            exc = r.get("exception_info")
            verdict: dict = {}
            for p in (td / "verifier" / "verdict.json", td / "verifier" / "logs" / "verdict.json"):
                if p.exists():
                    verdict = read_json(p) or {}
                    break
            ctrf = read_json(td / "verifier" / "ctrf.json")
            details = read_json(td / "verifier" / "reward-details.json") or {}
            grader_error = verdict.get("error")
            if not grader_error and isinstance(details, dict) and details.get("outcome") == "fault":
                grader_error = f"fault ({str(details.get('reason') or '')[:160]})"
            exc_type = (exc or {}).get("exception_type")
            scored_exc = exc_type in SCORED_EXCEPTIONS and reward is not None
            invalid, review = classify_run(td, exc, reward, grader_error, rules)
            served = steps_by_model(td) if "other-model" in rules else {}
            others = other_models(served, model)
            if "other-model" in rules and model in leading and others and not invalid:
                made = ", ".join(f"{m} made {n}" for m, n in sorted(others.items()))
                invalid = f"provider: another model served the leading model's run ({made} of {sum(served.values())} " \
                          "main-chain steps)"
                review = None
            if review and reward is None:
                reward = 0.0
                review += " No reward was recorded, so it counts as 0."
            first_failed = verdict.get("first_failed_step")
            if not first_failed and isinstance(details, dict):
                failed = (details.get("checks") or {}).get("failed") or []
                first_failed = failed[0] if failed else None
            j = verdict.get("judge") or {}
            if j.get("counted") and not j.get("pass"):
                failed_items = [it["id"] for it in j.get("items", []) if it.get("label") == "FAIL"]
                tag = "J:" + (",".join(failed_items) if failed_items else
                              ("injection" if j.get("injection") else j.get("status", "fail")))
                first_failed = f"{first_failed} {tag}" if first_failed else tag
            if scored_exc:
                first_failed = f"agent timeout; {first_failed}" if first_failed else "agent timeout"
            if review:
                first_failed = f"needs review; {first_failed}" if first_failed else "needs review"
            trials.append({
                "job": jd.name, "trial": td.name, "task": task, "model": model, "effort": effort, "reward": reward,
                "invalid": invalid, "review": review, "first_failed": first_failed,
                "failed_invariants": verdict.get("failed_invariants") or [],
                "catastrophic": verdict.get("catastrophicMinima") or [],
                "cost_usd": (r.get("agent_result") or {}).get("cost_usd"),
                "items": item_results(vr, verdict, ctrf),
                "served_by_others": others,
            })
    # A model run at more than one effort is reported as one variant for each.
    efforts = defaultdict(set)
    for t in trials:
        efforts[t["model"]].add(t["effort"])
    for t in trials:
        t["variant"] = f"{t['model']}@{t['effort']}" if len(efforts[t["model"]]) > 1 else t["model"]
    return trials


# The round ----------------------------------------------------------------------------------------------------------


def summarize(trials: list[dict], tau: float) -> dict[tuple[str, str], dict]:
    by = defaultdict(list)
    for t in trials:
        by[(t["task"], t["variant"])].append(t)
    per = {}
    for (task, model), ts in sorted(by.items()):
        valid = [t for t in ts if not t["invalid"]]
        rewards = [t["reward"] for t in valid]
        per[(task, model)] = {
            "n": len(ts), "n_valid": len(valid), "n_invalid": len(ts) - len(valid),
            "n_review": sum(1 for t in valid if t["review"]),
            "avg": statistics.fmean(rewards) if rewards else None,
            "pass": int(any(r >= tau for r in rewards)) if rewards else None,
            "rewards": rewards,
            "first_failed": [
                t["first_failed"] or ("inv:" + ",".join(t["failed_invariants"]) if t["failed_invariants"] else None)
                or (",".join(t["catastrophic"]) or None) for t in valid
            ],
            "invalid_reasons": [t["invalid"] for t in ts if t["invalid"]],
            "cost": sum(t["cost_usd"] or 0 for t in ts),
        }
    return per


def dataset_numbers(per: dict, tasks: list[str], models: list[str], at: float = 0.25) -> dict[str, dict]:
    ds = {}
    for model in models:
        rows = {t: per[(t, model)] for t in tasks if (t, model) in per}
        avgs = {t: r["avg"] for t, r in rows.items() if r["avg"] is not None}
        passes = [r["pass"] for r in rows.values() if r["pass"] is not None]
        n_all = sum(r["n"] for r in rows.values())
        n_inv = sum(r["n_invalid"] for r in rows.values())
        ds[model] = {
            "mean_avg": statistics.fmean(avgs.values()) if avgs else None,
            "pass_rate": statistics.fmean(passes) if passes else None,
            "invalid_rate": n_inv / n_all if n_all else 0.0,
            "n_trials": n_all,
            "n_invalid": n_inv,
            "n_review": sum(r["n_review"] for r in rows.values()),
            "n_tasks": len(avgs),
            "avgs": avgs,
            "passes": {t: r["pass"] for t, r in rows.items() if r["pass"] is not None},
            "cost": sum(r["cost"] for r in rows.values()),
        }
    return ds


def resolve_model(name: str | None, models: list[str], profiles: dict) -> str | None:
    """A report's model by profile name, model id or variant, as the round's trials name it."""
    if not name:
        return None
    if name in models:
        return name
    profile = profiles.get(name)
    if profile is not None:
        model_id = profile.model.split("/")[-1]
        for candidate in (model_id, f"{model_id}@{profile.effort}"):
            if candidate in models:
                return candidate
        return model_id
    return name


def check_thresholds(checks: list[dict], ds: dict, names: dict[str, str | None]) -> list[dict]:
    """The dataset's thresholds, each with whether it holds and the numbers behind it."""
    out = []
    for check in checks:
        kind = check.get("kind")
        if kind not in CHECK_KINDS:
            raise Refusal(f"report check of kind {kind!r}; the kinds are {', '.join(sorted(CHECK_KINDS))}")
        model = names.get(check.get("model")) or check.get("model")
        value = float(check.get("value", 0))
        label = check.get("name")
        row = {"kind": kind, "model": model, "value": value, "holds": None, "detail": ""}
        if kind == "gap-at-least":
            lead, base = names.get(check.get("leading")) or names.get("leading"), \
                names.get(check.get("baseline")) or names.get("baseline")
            a, b = (ds.get(lead) or {}).get("mean_avg"), (ds.get(base) or {}).get("mean_avg")
            row.update(model=f"{lead} - {base}")
            if a is not None and b is not None:
                gap = a - b
                row.update(holds=as_printed(gap) >= value, detail=f"{a:.3f} - {b:.3f} = {gap:.3f}")
            label = label or f"gap {lead} - {base} >= {value:g}"
        elif kind == "invalid-at-most":
            targets = [model] if model else list(ds)
            bad = {m: ds[m]["invalid_rate"] for m in targets if m in ds and ds[m]["invalid_rate"] > value}
            present = [m for m in targets if m in ds]
            if present:
                row.update(holds=not bad, detail=", ".join(f"{m} {ds[m]['invalid_rate']:.1%}" for m in present))
            label = label or f"invalid-run rate <= {value:.0%}{' for ' + model if model else ''}"
        else:
            d = ds.get(model)
            if not d or not d["n_tasks"]:
                out.append({**row, "name": label or f"{kind} {model} {value:g}", "detail": "no valid runs"})
                continue
            avgs, passes = d["avgs"], d["passes"]
            if kind == "avg-at-most":
                over = {t: a for t, a in avgs.items() if as_printed(a) > value}
                row.update(holds=not over, detail=f"{len(avgs) - len(over)}/{len(avgs)} tasks" + (
                    "; above: " + ", ".join(f"{t} {a:.3f}" for t, a in over.items()) if over else "")
                    + f"; mean {d['mean_avg']:.3f}")
                label = label or f"{model} avg@k <= {value:g} on every task"
            elif kind == "pass-at-least":
                under = [t for t, p in passes.items() if p < max(value, 1e-9)]
                row.update(holds=not under, detail=f"{len(passes) - len(under)}/{len(passes)} tasks" + (
                    "; not passed: " + ", ".join(under) if under else ""))
                label = label or f"{model} pass@k > 0 on every task"
            else:
                at = float(check.get("at", 0.25))
                if kind == "share-at-least":
                    share = statistics.fmean([1 if as_printed(a) >= at else 0 for a in avgs.values()])
                    row.update(holds=share >= value, detail=f"{share:.0%}")
                    label = label or f">= {value:.0%} of tasks with {model} avg@k >= {at:g}"
                else:
                    low = {t: a for t, a in avgs.items() if as_printed(a) <= at}
                    share = len(low) / len(avgs)
                    row.update(holds=share <= value, detail=f"{share:.0%}" + (
                        ": " + ", ".join(f"{t} {a:.3f}" for t, a in low.items()) if low else ""))
                    label = label or f"<= {value:.0%} of tasks with {model} avg@k <= {at:g}, zeros included"
        out.append({**row, "name": label})
    return out


def classify_item(base: float | None, lead: float | None) -> str:
    """What a check's pass rates mean for the gap between two models (rates over valid runs)."""
    if base is None or lead is None:
        return "-"
    if lead >= 0.75 and base <= 0.5:
        return "discriminates"
    if lead >= 0.75:
        return "both pass"
    if base > lead + 0.25:
        return "baseline > leading"
    return "too hard"


def item_tables(trials: list[dict], tasks: list[str], models: list[str], lead: str | None, base: str | None) -> list[dict]:
    tables = []
    for task in tasks:
        runs = {m: [t for t in trials if t["task"] == task and t["variant"] == m and not t["invalid"] and t["items"]]
                for m in models}
        ids = sorted({k for m in models for t in runs[m] for k in t["items"]}, key=natural)
        if not ids:
            continue
        rows = []
        for k in ids:
            counts = {m: (sum(t["items"].get(k, 0) for t in runs[m]), len(runs[m])) for m in models}

            def rate(m):
                p, n = counts.get(m, (0, 0))
                return p / n if n else None

            rows.append({"item": k, "counts": counts, "class": classify_item(rate(base), rate(lead))})
        tables.append({"task": task, "rows": rows,
                       "runs": {m: len(runs[m]) for m in models}})
    return tables


def build(job_dirs: list[Path], *, tau: float = 1.0, rules: list[str] | None = None, checks: list[dict] | None = None,
          leading: str | None = None, baseline: str | None = None, profiles: dict | None = None) -> dict:
    rules = list(rules or DEFAULT_RULES)
    unknown = sorted(set(rules) - set(INVALID_RULES))
    if unknown:
        raise Refusal(f"unknown invalid-run rule {', '.join(unknown)}; the rules are {', '.join(INVALID_RULES)}")
    profiles = profiles or {}
    lead_ids = set()
    if leading and leading in profiles:
        lead_ids.add(profiles[leading].model.split("/")[-1])
    elif leading:
        lead_ids.add(leading.split("@")[0])
    trials = load_trials(job_dirs, set(rules), lead_ids)
    per = summarize(trials, tau)
    tasks = sorted({k[0] for k in per})
    models = sorted({k[1] for k in per})
    lead = resolve_model(leading, models, profiles)
    base = resolve_model(baseline, models, profiles)
    ds = dataset_numbers(per, tasks, models)
    names = {"leading": lead, "baseline": base, **{p: resolve_model(p, models, profiles) for p in profiles}}
    results = check_thresholds(checks or [], ds, names)
    return {
        "tau": tau, "rules": rules, "jobs": [str(j) for j in job_dirs], "tasks": tasks, "models": models,
        "leading": lead, "baseline": base,
        "per_task": [{"task": t, "model": m, **v} for (t, m), v in per.items()],
        "dataset": ds, "checks": results, "items": item_tables(trials, tasks, models, lead, base),
        "trials": trials,
    }


def markdown(rep: dict) -> str:
    lines = [f"# Report  (tau = {rep['tau']}, {len(rep['trials'])} trials, {len(rep['tasks'])} tasks)", ""]
    lines += ["| Task | Model | valid/n | avg@k | pass@k | rewards | first failing step per run |",
              "|---|---|---|---|---|---|---|"]
    for row in rep["per_task"]:
        avg = "-" if row["avg"] is None else f"{row['avg']:.3f}"
        ps = "-" if row["pass"] is None else str(row["pass"])
        rw = " ".join(f"{r:.2f}" for r in row["rewards"])
        ff = ", ".join(str(x) for x in row["first_failed"] if x) or "-"
        lines.append(f"| {row['task']} | {row['model']} | {row['n_valid']}/{row['n']} | {avg} | {ps} | {rw} | {ff} |")
    lead, base, models = rep["leading"], rep["baseline"], rep["models"]
    for table in rep["items"]:
        lines += ["", f"## Checks: {table['task']}  (pass counts over valid runs)",
                  "| Check | " + " | ".join(models) + " | class |", "|---" * (len(models) + 2) + "|"]
        for row in table["rows"]:
            cells = [f"{p}/{n}" if n else "-" for p, n in (row["counts"][m] for m in models)]
            lines.append(f"| {row['item']} | " + " | ".join(cells) + f" | {row['class']} |")
        n_items = len(table["rows"])
        if lead in models and base in models and table["runs"].get(lead) and table["runs"].get(base):
            classes = defaultdict(list)
            for row in table["rows"]:
                classes[row["class"]].append(row["item"])
            b_runs, l_runs = table["runs"][base], table["runs"][lead]
            b_fail = n_items - sum(row["counts"][base][0] for row in table["rows"]) / b_runs
            l_perfect = math.prod(row["counts"][lead][0] / l_runs for row in table["rows"])
            lines.append(f"- {n_items} checks: {len(classes['discriminates'])} discriminate, "
                         f"{len(classes['both pass'])} both pass, {len(classes['too hard'])} too hard, "
                         f"{len(classes['baseline > leading'])} {base} > {lead}.")
            lines.append(f"- {base} fails {b_fail:.1f} checks on an average run; {lead}'s perfect-run probability "
                         f"from the check rates (independence): {l_perfect:.2f} per run.")
    lines += ["", "## Dataset"]
    for model, d in rep["dataset"].items():
        ma = "-" if d["mean_avg"] is None else f"{d['mean_avg']:.3f}"
        pr = "-" if d["pass_rate"] is None else f"{d['pass_rate']:.2f}"
        lines.append(f"- {model}: mean avg@k {ma} over {d['n_tasks']} tasks; pass@k rate {pr}; invalid runs "
                     f"{d['invalid_rate']:.1%} ({d['n_invalid']}/{d['n_trials']}); scored runs needing review "
                     f"{d['n_review']}; cost ${d['cost']:.2f}")
    if lead and base and lead in rep["dataset"] and base in rep["dataset"]:
        a, b = rep["dataset"][lead]["mean_avg"], rep["dataset"][base]["mean_avg"]
        if a is not None and b is not None:
            lines.append(f"- gap {lead} - {base} = {a:.3f} - {b:.3f} = {a - b:.3f}")
    if rep["checks"]:
        lines += ["", "## Thresholds"]
        for c in rep["checks"]:
            verdict = "-" if c["holds"] is None else ("yes" if c["holds"] else "NO")
            lines.append(f"- {c['name']}: {verdict} ({c['detail']})")
    inv = [t for t in rep["trials"] if t["invalid"]]
    if inv:
        lines += ["", f"## Invalid runs (excluded from avg@k; rules: {', '.join(rep['rules'])})"]
        lines += [f"- {t['task']} / {t['variant']} / {t['trial']}: {t['invalid']}" for t in inv]
    rev = [t for t in rep["trials"] if t["review"]]
    if rev:
        lines += ["", "## Needs review (scored in avg@k)"]
        lines += [f"- {t['task']} / {t['variant']} / {t['trial']} (reward {t['reward']:.2f}): {t['review']}" for t in rev]
    return "\n".join(lines) + "\n"
