import json
import tempfile
import unittest
from pathlib import Path

from coco.memory import SessionMemory


class TestMemory(unittest.TestCase):
    def test_records_tool_calls_as_jsonl(self):
        with tempfile.TemporaryDirectory() as root:
            mem = SessionMemory(root, "sess1")
            mem.record_tool_call("read_file", {"path": "a.py"}, "contents")
            lines = mem.trace_path.read_text().strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["name"], "read_file")

    def test_summary_has_expected_sections(self):
        with tempfile.TemporaryDirectory() as root:
            mem = SessionMemory(root, "sess1")
            mem.write_summary("step 2/5", ["used sqlite"], ["no network"], ["app.py"])
            text = mem.summary_path.read_text()
            self.assertIn("plan_state: step 2/5", text)
            self.assertIn("## Decisions", text)
            self.assertIn("- used sqlite", text)
            self.assertIn("## Files touched", text)


if __name__ == "__main__":
    unittest.main()
