"""The tasks of a run: finding them, checking their names, snapshotting them, and keeping names neutral.

A snapshot is a copy of each task that a job runs, kept beside the job's folder, so that the job can be graded again
later with exactly the tasks it ran, whatever has changed in the dataset since. Neutral names keep every name that
Harbor shows inside the sandbox free of the task's own: Harbor mounts each trial's folders, whose host paths the
sandbox can read, and names each trial after its task's folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from rollout_harness.errors import Refusal

VERSIONED = re.compile(r"-v[1-9][0-9]*$")
INDEX = "tasks.json"
IGNORED = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache", ".DS_Store", ".ruff_cache")
LIFETIME_MARGIN_S = 3600


@dataclass
class Task:
    path: Path          # the task's folder in the dataset
    id: str             # the folder's name
    name: str           # [task] name in task.toml
    where: str | None   # the dataset's task folder that holds it, such as tasks or released
    toml: dict


def read_toml(path: Path) -> dict:
    try:
        with open(path / "task.toml", "rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        raise Refusal(f"{path}: no task.toml") from None
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise Refusal(f"{path}/task.toml cannot be read ({error})") from None


def resolve(given: str, root: Path | None, task_dirs: list[str]) -> Task:
    """A task named by its folder, or by its identifier under one of the dataset's task folders."""
    candidates = []
    plain = given.rstrip("/")
    path = Path(plain).expanduser()
    if path.is_dir():
        candidates.append(path.resolve())
    if root is not None and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", plain):
        candidates += [(root / d / plain).resolve() for d in task_dirs]
    for candidate in candidates:
        if (candidate / "task.toml").is_file():
            where = None
            if root is not None:
                for d in task_dirs:
                    if candidate.parent == (root / d).resolve():
                        where = d
                        break
            toml = read_toml(candidate)
            name = str((toml.get("task") or {}).get("name") or "")
            return Task(path=candidate, id=candidate.name, name=name, where=where, toml=toml)
    looked = ", ".join(str(c) for c in candidates) or plain
    raise Refusal(f"not a task: {given} (looked for task.toml in {looked})")


def check_names(tasks: list[Task], required: bool | list[str]) -> list[str]:
    """Refuse a task whose name carries no version where the dataset requires one; return warnings."""
    warnings = []
    seen: dict[str, Path] = {}
    for task in tasks:
        if task.path in seen.values():
            raise Refusal(f"{task.id} is given twice")
        if not task.name:
            raise Refusal(f"{task.path}/task.toml gives no [task] name")
        needs = required is True or (isinstance(required, list) and task.where in required)
        if not VERSIONED.search(task.name):
            if needs:
                raise Refusal(f"{task.id}: its task.toml names it {task.name!r}, with no version; a round runs under "
                              "the name of the version it measures, <org>/<task-id>-v<n>")
        elif not task.name.split("/")[-1].startswith(task.id):
            warnings.append(f"{task.id}: its task.toml names it {task.name!r}, which is not its folder's name")
        seen[task.name] = task.path
    return warnings


def asks_gpu(task: Task) -> bool:
    return bool((task.toml.get("environment") or {}).get("gpus")
                or ((task.toml.get("verifier") or {}).get("environment") or {}).get("gpus"))


def sandbox_lifetime(tasks: list[Task]) -> int:
    """The longest of the tasks' agent and verifier time limits together, and an hour."""
    longest = 0
    for task in tasks:
        agent = (task.toml.get("agent") or {}).get("timeout_sec")
        verifier = (task.toml.get("verifier") or {}).get("timeout_sec", 600.0)
        if agent is None:
            raise Refusal(f"{task.id}: task.toml gives no [agent] timeout_sec, so the sandbox's lifetime cannot be "
                          "taken from it; give sandbox-lifetime in seconds instead")
        longest = max(longest, int(float(agent) + float(verifier)))
    return longest + LIFETIME_MARGIN_S


# Neutral names ------------------------------------------------------------------------------------------------------


def neutral_folder(jobs_dir: Path, name: str) -> str:
    """The folder in which Harbor keeps a job under a neutral name: j and 12 hex digits, from the jobs folder's real
    path and the job's name, so that every start of the same job finds the same folder."""
    return neutral_folder_of(os.path.realpath(jobs_dir), name)


def neutral_folder_of(real_jobs_dir: str, name: str) -> str:
    """neutral_folder, from the jobs folder's real path as given, such as another machine's."""
    return "j" + hashlib.sha256(f"{real_jobs_dir}\0{name}".encode()).hexdigest()[:12]


def job_folder(jobs_dir: Path, name: str, neutral: bool) -> str:
    """The folder, in jobs_dir, in which Harbor keeps the job: its own name, or its neutral one, to which a link under
    its own name points. A job started earlier under its own name keeps that folder."""
    if not neutral:
        return name
    folder, own = jobs_dir / name, neutral_folder(jobs_dir, name)
    if folder.is_symlink():
        if os.readlink(folder) != own:
            raise Refusal(f"{folder} links to {os.readlink(folder)}, not to this job's folder, {own}")
        return own
    if folder.exists():
        return name
    return own


def leaks(text: str, words: list[str]) -> str | None:
    """The first of the words, as whole words in any case, that the text names; words may be regular expressions."""
    if not words:
        return None
    pattern = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(words) + r")(?![A-Za-z0-9])", re.IGNORECASE)
    found = pattern.search(text)
    return found.group(0) if found else None


def identifying_words(tasks: list[Task], root: Path | None, task_dirs: list[str], extra: list[str]) -> list[str]:
    """Every task's identifier in the dataset, the run's tasks' names, and the dataset's own words."""
    ids = {t.id for t in tasks} | {t.name.split("/")[-1] for t in tasks if t.name}
    if root is not None:
        for d in task_dirs:
            folder = root / d
            if folder.is_dir():
                ids |= {p.name for p in folder.iterdir() if (p / "task.toml").is_file()}
    return [re.escape(i) for i in sorted(ids, key=len, reverse=True)] + list(extra)


# Snapshots ----------------------------------------------------------------------------------------------------------


def tree_hash(folder: Path) -> str:
    """A hash of a folder's files, their paths and their modes, ignoring what the snapshot leaves out."""
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if any(part in ("__pycache__", ".pytest_cache", ".ruff_cache") for part in path.relative_to(folder).parts):
            continue
        if path.name == ".DS_Store" or path.suffix in (".pyc", ".pyo"):
            continue
        if path.is_symlink():
            digest.update(f"L {rel} {os.readlink(path)}\n".encode())
        elif path.is_file():
            digest.update(f"F {rel} {path.stat().st_mode & 0o111 != 0}\n".encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def snapshot_dirs(tasks: list[Task], neutral: bool, family: str | None = None) -> list[str]:
    """Each task's folder in a snapshot: its own name, or t1, t2, ... under neutral names, inside a folder named for the
    family when one is given, so that the task's path names its family as a dataset's own folders would."""
    names = [f"t{n}" if neutral else t.id for n, t in enumerate(tasks, 1)]
    if len(set(names)) != len(names):
        raise Refusal("two tasks share a folder name, which a snapshot cannot hold apart")
    return [f"{family}/{n}" if family else n for n in names]


def planned_snapshot(folder: Path, tasks: list[Task], neutral: bool, family: str | None = None) -> list[Path]:
    """Where each task is or would be in the snapshot, writing nothing. An existing snapshot is used as it is."""
    if folder.is_symlink():
        raise Refusal(f"{folder} is a symbolic link, and a snapshot is never read or written through one")
    if not folder.exists():
        return [folder / d for d in snapshot_dirs(tasks, neutral, family)]
    index = folder / INDEX
    if not index.is_file():
        raise Refusal(f"{folder} exists but holds no {INDEX}; name the job anew (--name)")
    rows = json.loads(index.read_text())
    by_source = {row["source"]: folder / row["harbor"] for row in rows if row.get("source")}
    by_id = {row["task"]: folder / row["harbor"] for row in rows if row.get("task")}
    found = [by_source.get(str(t.path)) or by_id.get(t.id) for t in tasks]
    missing = [t.id for t, p in zip(tasks, found) if p is None or not (p / "task.toml").is_file()]
    if missing:
        raise Refusal(f"{folder}, the snapshot an earlier start of this job wrote, holds no {', '.join(missing)}, and "
                      "a snapshot is never added to: name the job anew (--name)")
    return [p for p in found if p is not None]


def write_snapshot(folder: Path, tasks: list[Task], neutral: bool, family: str | None = None
                   ) -> tuple[list[Path], bool]:
    """Copy the tasks into the snapshot folder, or use the one an earlier start of the job wrote. Returns each task's
    folder in it and whether this call wrote it. The copy is made beside the folder and then renamed into place, so
    the folder never holds half a snapshot."""
    if folder.is_symlink() or folder.exists():
        return planned_snapshot(folder, tasks, neutral, family), False
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{folder.name}.", dir=folder.parent))
    try:
        staging.chmod(0o755)
        rows = []
        for task, name in zip(tasks, snapshot_dirs(tasks, neutral, family)):
            shutil.copytree(task.path, staging / name, symlinks=True, ignore=IGNORED)
            rows.append({"task": task.id, "name": task.name, "source": str(task.path), "harbor": name,
                         "sha256": tree_hash(staging / name)})
        (staging / INDEX).write_text(json.dumps(rows, indent=2) + "\n")
        try:
            os.rename(staging, folder)
        except OSError:
            if not folder.exists():
                raise
            return planned_snapshot(folder, tasks, neutral, family), False
        return [folder / row["harbor"] for row in rows], True
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
