"""Host sandbox_root stand-in (DESIGN.md §3) — real container exec is a Phase 2 deferral."""
from pathlib import Path


class SandboxEscapeError(Exception):
    pass


def resolve(sandbox_root: str, relative_path: str) -> Path:
    """Resolve relative_path inside sandbox_root, refusing any escape via '..' or symlinks."""
    root = Path(sandbox_root).resolve()
    candidate = (root / relative_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise SandboxEscapeError(f"{relative_path!r} escapes sandbox_root {sandbox_root!r}")
    return candidate
