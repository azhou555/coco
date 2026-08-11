import http.client
import unittest
from unittest.mock import patch

from coco import model


class TestModel(unittest.TestCase):
    def test_retries_and_raises_on_persistent_connection_error(self):
        # RemoteDisconnected arrives as a raw OSError subclass, not urllib.error.URLError —
        # must still be retried and eventually surfaced as ModelUnavailableError, not raised raw.
        with patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected()) as mock_open:
            with self.assertRaises(model.ModelUnavailableError):
                model.call_model("fake-model", [], [])
            self.assertEqual(mock_open.call_count, model.MAX_ATTEMPTS)


if __name__ == "__main__":
    unittest.main()
