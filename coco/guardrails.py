"""First-match-wins guardrail policy table (DESIGN.md §8)."""
import re

from . import sandbox

ALLOW, BLOCK, REVIEW = "ALLOW", "BLOCK", "REVIEW"

_MUTATING_TOOLS = {"edit_file", "create_file"}

_TEST_PATH = re.compile(r"(^|/)(test_|tests/|_test\.)")
_CI_CONFIG_PATH = re.compile(
    r"(^|/)(\.github/workflows/|Dockerfile|\.circleci/|Makefile|pyproject\.toml|"
    r"requirements.*\.txt|.*\.ya?ml)$"
)
_SHELL_DELETE = re.compile(r"\brm\b")
_DENYLISTED_SHELL = re.compile(
    r"\b(curl|wget|nc|ssh|sudo|apt-get install|pip install|npm install|brew install|docker)\b"
)


def evaluate(sandbox_root: str, action: dict) -> tuple[str, str]:
    """action: {"tool", "path"?, "diff_lines"?, "command"?}. Returns (verdict, rule_name)."""
    path = action.get("path")
    if path is not None:
        try:
            sandbox.resolve(sandbox_root, path)
        except sandbox.SandboxEscapeError:
            return BLOCK, "Sandbox escape"
        # These two rules are about edits, not reads — read_file/grep/list_dir on a test or
        # CI path is normal agent behavior and shouldn't need a human in the loop.
        if action.get("tool") in _MUTATING_TOOLS:
            if _TEST_PATH.search(path):
                return REVIEW, "Test file edits"
            if _CI_CONFIG_PATH.search(path):
                return REVIEW, "CI/config file edits"

    command = action.get("command")
    if command is not None:
        if _SHELL_DELETE.search(command):
            return REVIEW, "Shell deletes"
        if _DENYLISTED_SHELL.search(command):
            return BLOCK, "Denylisted shell"

    if action.get("diff_lines", 0) > 150:
        return REVIEW, "Diffs >150 lines"

    return ALLOW, "no rule matched"
