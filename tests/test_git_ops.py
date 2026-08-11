import tempfile
import unittest
from pathlib import Path

from coco import git_ops


class TestGitOps(unittest.TestCase):
    def test_reset_does_not_delete_mem_dir(self):
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            mem_dir = Path(root) / ".mem" / "sessions"
            mem_dir.mkdir(parents=True)
            trace = mem_dir / "sess1.jsonl"
            trace.write_text('{"name": "read_file"}\n')

            (Path(root) / "scratch.txt").write_text("uncommitted junk")
            git_ops.reset_to_last_commit(root)

            self.assertTrue(trace.exists(), ".mem/ must survive git clean on step failure")
            self.assertFalse((Path(root) / "scratch.txt").exists())

    def test_mem_survives_repeated_resets_before_any_step_ever_succeeds(self):
        # Regression: a single reset looked fine even with an *uncommitted* .gitignore, because
        # git clean evaluates ignore rules from the file's on-disk content before deleting it —
        # so .mem/ survived reset #1, but .gitignore itself (untracked) was deleted in that same
        # pass. Reset #2 then had no ignore rule left and wiped .mem/ for good. This only shows
        # up with >=2 resets, which is exactly what a step's retry loop does before any commit.
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            mem_dir = Path(root) / ".mem" / "sessions"
            mem_dir.mkdir(parents=True)
            trace = mem_dir / "sess1.jsonl"
            trace.write_text('{"name": "read_file"}\n')

            for _ in range(3):
                (Path(root) / "scratch.txt").write_text("uncommitted junk")
                git_ops.reset_to_last_commit(root)

            self.assertTrue(trace.exists(), ".mem/ must survive repeated resets pre-first-commit")
            self.assertTrue((Path(root) / ".gitignore").exists())


if __name__ == "__main__":
    unittest.main()
