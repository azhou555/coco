"""Tool implementations (DESIGN.md §2), all confined to sandbox_root via coco.sandbox.resolve."""
import subprocess

from . import sandbox

DEFAULT_SHELL_TIMEOUT = 300  # seconds; extend/kill prompt on expiry, per DESIGN.md §2


def read_file(sandbox_root: str, path: str) -> str:
    return sandbox.resolve(sandbox_root, path).read_text()


def edit_file(sandbox_root: str, path: str, old_str: str, new_str: str) -> None:
    target = sandbox.resolve(sandbox_root, path)
    text = target.read_text()
    count = text.count(old_str)
    if count != 1:
        raise ValueError(f"old_str matched {count} times in {path!r}, must match exactly once")
    target.write_text(text.replace(old_str, new_str, 1))


def create_file(sandbox_root: str, path: str, content: str) -> None:
    target = sandbox.resolve(sandbox_root, path)
    if target.exists():
        raise FileExistsError(f"{path!r} already exists, use edit_file instead")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def list_dir(sandbox_root: str, path: str = ".") -> list[str]:
    target = sandbox.resolve(sandbox_root, path)
    return sorted(p.name for p in target.iterdir())


def grep(sandbox_root: str, pattern: str, path: str = ".") -> str:
    target = sandbox.resolve(sandbox_root, path)
    result = subprocess.run(
        ["grep", "-rn", pattern, str(target)], capture_output=True, text=True
    )
    return result.stdout


def run_shell(
    sandbox_root: str, command: str, timeout: int = DEFAULT_SHELL_TIMEOUT, extend=None
) -> dict:
    """extend: optional callable() -> bool, asked when the timeout expires (queue.py wires this
    to a stdin prompt). No real network denial here — that needs the container exec this scaffold
    defers to Phase 2 (DESIGN.md §3); this is host-stand-in only, not a security boundary.
    """
    proc = subprocess.Popen(
        command, shell=True, cwd=sandbox_root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    while True:
        try:
            out, _ = proc.communicate(timeout=timeout)
            return {"returncode": proc.returncode, "output": out}
        except subprocess.TimeoutExpired:
            if extend is not None and extend():
                continue
            proc.kill()
            out, _ = proc.communicate()
            return {"returncode": None, "output": out, "timed_out": True}
