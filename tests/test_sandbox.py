import tempfile
import unittest
from pathlib import Path

from coco import sandbox


class TestSandbox(unittest.TestCase):
    def test_resolves_inside_root(self):
        with tempfile.TemporaryDirectory() as root:
            resolved_root = str(sandbox.resolve(root, "."))
            path = sandbox.resolve(root, "sub/file.txt")
            self.assertTrue(str(path).startswith(resolved_root))

    def test_blocks_escape(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(sandbox.SandboxEscapeError):
                sandbox.resolve(root, "../../etc/passwd")

    def test_blocks_symlink_escape(self):
        # A ".." check alone isn't enough — a symlink inside root pointing outside it is a
        # separate escape path, and Path.resolve() follows symlinks by design.
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            secret = Path(outside) / "secret.txt"
            secret.write_text("nope")
            link = Path(root) / "escape_link"
            link.symlink_to(outside)

            with self.assertRaises(sandbox.SandboxEscapeError):
                sandbox.resolve(root, "escape_link/secret.txt")


if __name__ == "__main__":
    unittest.main()
