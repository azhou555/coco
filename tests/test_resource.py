import unittest

from coco.resource import SessionTracker, StuckLoopError, TurnCapError


class TestResource(unittest.TestCase):
    def test_stuck_loop_detected(self):
        tracker = SessionTracker()
        tracker.record_tool_call("read_file", {"path": "a.py"})
        tracker.record_tool_call("read_file", {"path": "a.py"})
        with self.assertRaises(StuckLoopError):
            tracker.record_tool_call("read_file", {"path": "a.py"})

    def test_varied_calls_do_not_trip_detector(self):
        tracker = SessionTracker()
        for i in range(10):
            tracker.record_tool_call("read_file", {"path": f"a{i}.py"})

    def test_hard_turn_cap(self):
        tracker = SessionTracker()
        with self.assertRaises(TurnCapError):
            for i in range(300):
                tracker.record_tool_call("read_file", {"path": f"a{i}.py"})


if __name__ == "__main__":
    unittest.main()
