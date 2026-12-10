"""Running on a named machine over SSH: send a run's files, start Harbor there detached, and bring its records back.

Nothing runs on the remote machine but this tool, at the dataset's pinned release, and the Harbor beside it. The job
file is built here, with the remote machine's paths, so `--dry-run` shows exactly what will run there. Secrets travel
on SSH's standard input, as NAME=value pairs ended by a zero byte, to a launcher that puts them in Harbor's environment
alone: they are never on a command line, and never written to the remote disk by this tool.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

from rollout_harness.errors import NotReady, Refusal

TOOL = "rollout-harness"


def ssh_base() -> list[str]:
    """The SSH command: ROLLOUT_HARNESS_SSH if set (split as a shell would), else ssh in batch mode."""
    given = os.environ.get("ROLLOUT_HARNESS_SSH")
    return shlex.split(given) if given else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]


def remote_tool(given: str | None) -> str:
    return given or os.environ.get("ROLLOUT_HARNESS_REMOTE_TOOL") or TOOL


def shell(host: str, script: str, *, stdin: bytes | None = None, capture: bool = True, timeout: float | None = 600
          ) -> subprocess.CompletedProcess:
    """Run a bash script on the host in a login shell, so that the tools uv installs are on PATH."""
    command = [*ssh_base(), host, "bash -lc " + shlex.quote(script)]
    try:
        return subprocess.run(command, input=stdin, capture_output=capture, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise NotReady(f"{host}: no answer within {timeout:.0f} s") from None
    except FileNotFoundError:
        raise NotReady(f"no ssh command ({command[0]})") from None


def tool_json(host: str, tool: str, args: list[str], *, stdin: bytes | None = None, timeout: float = 600) -> dict:
    """Run the tool on the host with --json and return what it printed."""
    done = shell(host, " ".join(shlex.quote(a) for a in [tool, *args]), stdin=stdin, timeout=timeout)
    out = done.stdout.decode(errors="replace").strip()
    if done.returncode == 255:
        raise NotReady(f"{host}: ssh failed ({done.stderr.decode(errors='replace').strip()[:300]})")
    try:
        return {"exit": done.returncode, "data": json.loads(out.splitlines()[-1]) if out else None,
                "stderr": done.stderr.decode(errors="replace")}
    except ValueError:
        raise NotReady(f"{host}: {tool} {args[0] if args else ''} did not answer in JSON (exit {done.returncode}): "
                       f"{(out or done.stderr.decode(errors='replace'))[-300:]}") from None


def probe(host: str, tool: str, jobs_dir: str, monitor: dict | None = None) -> dict:
    """The remote machine's home and jobs folder, this tool's release there, Harbor's version and the state of the
    collector that the dataset's [monitor] table, sent along, describes."""
    answer = tool_json(host, tool, ["check", "--json", "--jobs-dir", jobs_dir,
                                    "--monitor-settings", json.dumps(monitor)], timeout=120)
    data = answer["data"]
    if not isinstance(data, dict) or "version" not in data:
        hint = answer["stderr"].strip()[-300:]
        raise NotReady(f"{host}: {tool} is not installed or too old to run remotely ({hint or 'no answer'})")
    return data


def secret_stream(names: list[str]) -> bytes:
    """NAME=value pairs, each ended by a zero byte, for the variables of `names` that are set here."""
    return b"".join(f"{n}={os.environ[n]}".encode() + b"\0" for n in names if n in os.environ)


def read_secret_stream(data: bytes) -> dict[str, str]:
    out = {}
    for entry in data.split(b"\0"):
        if b"=" in entry:
            name, value = entry.decode(errors="replace").split("=", 1)
            out[name] = value
    return out


def pull(host: str, remote_jobs_dir: str, entries: list[str], local_jobs_dir: Path) -> list[str]:
    """Bring the named entries of the remote jobs folder back into the local one; returns those that existed."""
    quoted = " ".join(shlex.quote(e) for e in entries)
    script = (f"cd {shlex.quote(remote_jobs_dir)} || exit 3; set --; for e in {quoted}; do "
              '[ -e "$e" ] || [ -L "$e" ] && set -- "$@" "$e"; done; '
              '[ $# -gt 0 ] || exit 4; printf "%s\\n" "$@" >&2; tar -c -f - "$@"')
    local_jobs_dir.mkdir(parents=True, exist_ok=True)
    command = [*ssh_base(), host, "bash -lc " + shlex.quote(script)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        untar = subprocess.run(["tar", "-x", "-f", "-", "-C", str(local_jobs_dir)], stdin=proc.stdout,
                               capture_output=True)
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        code = proc.wait()
    if code == 3:
        raise Refusal(f"{host}: no jobs folder {remote_jobs_dir}")
    if code == 4:
        raise Refusal(f"{host}: none of {', '.join(entries)} is in {remote_jobs_dir}")
    if code != 0 or untar.returncode != 0:
        raise NotReady(f"{host}: copying the records back failed ({(err + untar.stderr.decode(errors='replace'))[-300:]})")
    return [line for line in err.splitlines() if line in entries]
