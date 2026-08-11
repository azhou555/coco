import tempfile
import unittest
from pathlib import Path

from coco import tools


class TestReadFile(unittest.TestCase):
    def test_reads_existing_file(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.txt").write_text("hello")
            self.assertEqual(tools.read_file(root, "a.txt"), "hello")


class TestEditFile(unittest.TestCase):
    def test_replaces_unique_match(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.py").write_text("x = 1\ny = 2\n")
            tools.edit_file(root, "a.py", "x = 1", "x = 100")
            self.assertEqual((Path(root) / "a.py").read_text(), "x = 100\ny = 2\n")

    def test_rejects_no_match(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.py").write_text("x = 1\n")
            with self.assertRaises(ValueError):
                tools.edit_file(root, "a.py", "not present", "x = 2")

    def test_rejects_ambiguous_match(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.py").write_text("x = 1\nx = 1\n")
            with self.assertRaises(ValueError):
                tools.edit_file(root, "a.py", "x = 1", "x = 2")


class TestCreateFile(unittest.TestCase):
    def test_creates_new_file(self):
        with tempfile.TemporaryDirectory() as root:
            tools.create_file(root, "sub/new.txt", "content")
            self.assertEqual((Path(root) / "sub" / "new.txt").read_text(), "content")

    def test_refuses_to_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.txt").write_text("original")
            with self.assertRaises(FileExistsError):
                tools.create_file(root, "a.txt", "clobbered")
            self.assertEqual((Path(root) / "a.txt").read_text(), "original")


class TestListDir(unittest.TestCase):
    def test_lists_sorted_names(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "b.txt").write_text("")
            (Path(root) / "a.txt").write_text("")
            self.assertEqual(tools.list_dir(root, "."), ["a.txt", "b.txt"])


class TestGrep(unittest.TestCase):
    def test_finds_matching_line(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.txt").write_text("needle\nhaystack\n")
            output = tools.grep(root, "needle", ".")
            self.assertIn("needle", output)

    def test_no_match_returns_empty(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "a.txt").write_text("haystack\n")
            self.assertEqual(tools.grep(root, "needle", "."), "")


class TestRunShell(unittest.TestCase):
    def test_captures_stdout_and_returncode(self):
        with tempfile.TemporaryDirectory() as root:
            result = tools.run_shell(root, "echo hi")
            self.assertEqual(result["returncode"], 0)
            self.assertEqual(result["output"].strip(), "hi")

    def test_captures_nonzero_returncode(self):
        with tempfile.TemporaryDirectory() as root:
            result = tools.run_shell(root, "exit 3")
            self.assertEqual(result["returncode"], 3)

    def test_runs_in_sandbox_root_as_cwd(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "marker.txt").write_text("")
            result = tools.run_shell(root, "ls")
            self.assertIn("marker.txt", result["output"])


if __name__ == "__main__":
    unittest.main()
