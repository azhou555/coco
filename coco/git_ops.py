"""Commit-on-success, reset-on-failure (DESIGN.md §4). Sandbox is disposable, so a failed
step's changes are simply discarded rather than preserved in history.
"""
import subprocess
from pathlib import Path


def _git(sandbox_root: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", sandbox_root, *args], capture_output=True, text=True)


def ensure_repo(sandbox_root: str) -> None:
    if _git(sandbox_root, "rev-parse", "--git-dir").returncode != 0:
        _git(sandbox_root, "init")
    # .mem/ is session memory, not a deliverable — keep `git clean` (used on step failure,
    # see reset_to_last_commit) from deleting it, since it's untracked by design. This has to
    # be committed immediately, not just written to disk: until it's tracked, .gitignore
    # itself is untracked and `git clean -fd` deletes it (and therefore its own protection)
    # on the very first failed attempt, before any step has ever succeeded.
    gitignore = Path(sandbox_root) / ".gitignore"
    existing = gitignore.read_text().splitlines() if gitignore.exists() else []
    if ".mem/" not in existing:
        with gitignore.open("a") as f:
            f.write(".mem/\n")
        _git(sandbox_root, "add", ".gitignore")
        _git(sandbox_root, "commit", "-m", "chore: coco bootstrap (.gitignore)")


def commit_step(sandbox_root: str, step_description: str) -> str:
    _git(sandbox_root, "add", "-A")
    _git(sandbox_root, "commit", "-m", f"coco: {step_description}")
    return _git(sandbox_root, "rev-parse", "HEAD").stdout.strip()


def reset_to_last_commit(sandbox_root: str) -> None:
    _git(sandbox_root, "reset", "--hard", "HEAD")
    _git(sandbox_root, "clean", "-fd")


def completed_step_count(sandbox_root: str) -> int:
    """Number of steps already committed — the resume index (DESIGN.md §1)."""
    log = _git(sandbox_root, "log", "--format=%s")
    if log.returncode != 0:
        return 0  # no commits yet
    return sum(1 for line in log.stdout.splitlines() if line.startswith("coco: "))
