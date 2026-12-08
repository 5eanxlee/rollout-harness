#!/usr/bin/env bash
# Smoke-test the harness's agents on an x86_64 machine with Docker and Harbor 0.25.0:
#   smoke/run.sh <out-dir> <harness>... [-- <task>...]      harness: claude-code, codex, antigravity
# Each trial installs the harness from the host's cache with no network at setup, then meets the model's endpoint with
# a deliberately invalid key, so it ends in the endpoint's refusal and spends nothing. A pass is that refusal, with the
# harness's version reported and no package manager run at setup.
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="$(dirname "$here")${PYTHONPATH:+:$PYTHONPATH}"   # this checkout, ahead of any installed release
out="${1:?usage: smoke/run.sh <out-dir> <harness>... [-- <task>...]}"; shift
harnesses=(); while [[ $# -gt 0 && "$1" != "--" ]]; do harnesses+=("$1"); shift; done
[[ "${1:-}" == "--" ]] && shift
tasks=("$@"); [[ ${#tasks[@]} -gt 0 ]] || tasks=(probe-bare probe-debian probe-alpine probe-alpine-user)
for h in "${harnesses[@]}"; do
  for t in "${tasks[@]}"; do
    task="$t"; [[ -d "$task" ]] || task="$here/tasks/$t"
    echo "### $h $(basename "$task")"
    harbor run -c "$here/jobs/$h.yaml" -p "$task" --disable-verification -y -o "$out/$h/$(basename "$task")" -q 2>&1 | tail -1
  done
done
python3 - "$out" <<'PY'
import json, pathlib, re, sys
REFUSALS = ("Invalid API key", "invalid_api_key", "Incorrect API key", "API key not valid", "API_KEY_INVALID", "401")
for trial in sorted(pathlib.Path(sys.argv[1]).glob("*/*/*/*/")):
    harness, task = trial.parts[-4], trial.parts[-3]
    result = json.loads((trial / "result.json").read_text()) if (trial / "result.json").exists() else {}
    error = result.get("exception_info") or {}
    log = (trial / "trial.log").read_text(errors="replace") if (trial / "trial.log").exists() else ""
    agent_logs = " ".join(p.read_text(errors="replace") for p in (trial / "agent").glob("*.txt")) if (trial / "agent").is_dir() else ""
    setup = result.get("agent_setup") or {}
    INSTALLS = ("apt-get install", "apt-get update", "apk add", "npm install", "nvm install", "bootstrap.sh |", "install.sh |", "dnf install", "yum install")
    managers = [m for m in INSTALLS if m in log]
    refused = [s for s in REFUSALS if s in agent_logs or s in (error.get("exception_message") or "")]
    print(f"{harness:12} {task:18} {error.get('exception_type')} | refused={bool(refused)} | "
          f"setup {(setup.get('started_at') or '?')[11:19]}..{(setup.get('finished_at') or '?')[11:19]} | "
          f"package managers at setup: {managers or 'none'}")
    if not refused:
        print("    ", (error.get("exception_message") or "")[:300].replace("\n", " "))
PY
