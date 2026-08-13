import http.client
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coco import model


class TestLastModelPersistence(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._patcher = patch.object(model, "LAST_MODEL_PATH", Path(self._tmp.name) / "model.json")
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def test_load_returns_none_when_nothing_saved_yet(self):
        self.assertIsNone(model.load_last_model())

    def test_round_trips_through_save_and_load(self):
        ref = model.ModelRef("openrouter", "anthropic/claude-3.5-sonnet")
        model.save_last_model(ref)
        self.assertEqual(model.load_last_model(), ref)

    def test_load_treats_corrupt_file_as_no_saved_model(self):
        model.LAST_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        model.LAST_MODEL_PATH.write_text("not valid json")
        self.assertIsNone(model.load_last_model())

    def test_save_creates_missing_parent_directories(self):
        nested_path = Path(self._tmp.name) / "nested" / "model.json"
        with patch.object(model, "LAST_MODEL_PATH", nested_path):
            self.assertFalse(nested_path.parent.exists())
            model.save_last_model(model.ModelRef("ollama", "qwen3:8b"))
            self.assertTrue(nested_path.exists())


class TestModel(unittest.TestCase):
    def test_retries_and_raises_on_persistent_connection_error(self):
        # RemoteDisconnected arrives as a raw OSError subclass, not urllib.error.URLError —
        # must still be retried and eventually surfaced as ModelUnavailableError, not raised raw.
        with patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected()) as mock_open:
            with self.assertRaises(model.ModelUnavailableError):
                model.call_model("fake-model", [], [])
            self.assertEqual(mock_open.call_count, model.MAX_ATTEMPTS)

    def test_resolves_callable_model_at_call_time(self):
        # ModelSelection (or any zero-arg callable) is resolved fresh on every call, not frozen
        # at the first call — this is what makes mid-session model switching work.
        selection = model.ModelSelection("first")
        sent = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"message": {"role": "assistant", "content": "ok"}}).encode()

        def fake_urlopen(req, timeout=None):
            sent.append(json.loads(req.data)["model"])
            return FakeResp()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            model.call_model(selection, [], [])
            selection.current = "second"
            model.call_model(selection, [], [])

        self.assertEqual(sent, ["first", "second"])

    def test_bare_string_model_implies_ollama_provider(self):
        # Backward compatibility: every existing caller (orchestrator/subloop tests, --model
        # CLI flag) passes a plain string and expects Ollama, not a ModelRef.
        sent_urls = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"message": {"role": "assistant", "content": "ok"}}).encode()

        def fake_urlopen(req, timeout=None):
            sent_urls.append(req.full_url)
            return FakeResp()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            model.call_model("fake-model", [], [])

        self.assertEqual(sent_urls, [model.OLLAMA_URL])

    def test_model_ref_dispatches_to_the_right_provider(self):
        sent_urls = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(
                    {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
                ).encode()

        def fake_urlopen(req, timeout=None):
            sent_urls.append(req.full_url)
            return FakeResp()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test"}):
            model.call_model(model.ModelRef("openrouter", "openai/gpt-4o"), [], [])

        self.assertEqual(sent_urls, [model.OPENROUTER_URL])

    def test_unknown_provider_raises(self):
        with self.assertRaises(model.ModelUnavailableError):
            model.call_model(model.ModelRef("bogus", "x"), [], [])


class TestListOllamaModels(unittest.TestCase):
    def test_parses_and_sorts_model_names(self):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"models": [{"name": "b"}, {"name": "a"}]}).encode()

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            self.assertEqual(model.list_ollama_models(), ["a", "b"])

    def test_raises_model_unavailable_on_connection_failure(self):
        with patch("urllib.request.urlopen", side_effect=OSError("connection refused")):
            with self.assertRaises(model.ModelUnavailableError):
                model.list_ollama_models()


class TestListOpenRouterModels(unittest.TestCase):
    def test_filters_to_tool_calling_models_and_sorts_by_id(self):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"data": [
                    {"id": "z/no-tools", "name": "No Tools", "supported_parameters": ["temperature"]},
                    {"id": "b/has-tools", "name": "B", "supported_parameters": ["tools", "temperature"]},
                    {"id": "a/has-tools", "name": "A", "supported_parameters": ["tools"]},
                ]}).encode()

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            models = model.list_openrouter_models()

        self.assertEqual([m["id"] for m in models], ["a/has-tools", "b/has-tools"])

    def test_raises_model_unavailable_on_connection_failure(self):
        with patch("urllib.request.urlopen", side_effect=OSError("connection refused")):
            with self.assertRaises(model.ModelUnavailableError):
                model.list_openrouter_models()


class TestStreamingOllama(unittest.TestCase):
    def test_streams_content_deltas_via_on_token_and_assembles_final_message(self):
        chunks = [
            {"message": {"role": "assistant", "content": "Hel"}, "done": False},
            {"message": {"role": "assistant", "content": "lo"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True},
        ]
        lines = [json.dumps(c).encode() for c in chunks]

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                return iter(lines)

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            received = []
            message = model.call_model("fake-model", [], [], on_token=received.append)

        self.assertEqual(received, ["Hel", "lo"])
        self.assertEqual(message["content"], "Hello")

    def test_streams_thinking_deltas_but_excludes_them_from_the_final_content(self):
        # Reasoning models emit a "thinking" phase with empty content first; it must still reach
        # on_token (so the log isn't blank for however long that phase takes) but must not be
        # folded into the accumulated message content fed back into the conversation.
        chunks = [
            {"message": {"role": "assistant", "content": "", "thinking": "pondering"}, "done": False},
            {"message": {"role": "assistant", "content": "answer"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True},
        ]
        lines = [json.dumps(c).encode() for c in chunks]

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                return iter(lines)

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            received = []
            message = model.call_model("fake-model", [], [], on_token=received.append)

        self.assertEqual(received, ["pondering", "answer"])
        self.assertEqual(message["content"], "answer")

    def test_streams_tool_calls_from_terminal_chunk(self):
        chunks = [
            {"message": {"role": "assistant", "content": ""}, "done": False},
            {
                "message": {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"function": {"name": "finish", "arguments": {}}}],
                },
                "done": False,
            },
            {"message": {"role": "assistant", "content": ""}, "done": True},
        ]
        lines = [json.dumps(c).encode() for c in chunks]

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                return iter(lines)

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            message = model.call_model("fake-model", [], [], on_token=lambda t: None)

        self.assertEqual(message["tool_calls"][0]["function"]["name"], "finish")


def _sse(chunks: list[dict]) -> list[bytes]:
    lines = [f"data: {json.dumps(c)}".encode() for c in chunks]
    lines.append(b"data: [DONE]")
    return lines


class TestOpenRouter(unittest.TestCase):
    def _fake_resp(self, lines):
        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                return iter(lines)

        return FakeResp()

    def test_missing_api_key_raises_without_retrying(self):
        with patch.dict("os.environ", {}, clear=True), \
             patch("urllib.request.urlopen") as mock_open:
            with self.assertRaises(model.ModelUnavailableError):
                model.call_model(model.ModelRef("openrouter", "openai/gpt-4o"), [], [])
            mock_open.assert_not_called()

    def test_non_streaming_parses_tool_call_arguments_from_string_to_dict(self):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"id": "call_1", "function": {
                        "name": "finish", "arguments": '{"notes": "done"}',
                    }}],
                }}]}).encode()

        with patch("urllib.request.urlopen", return_value=FakeResp()), \
             patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test"}):
            message = model.call_model(model.ModelRef("openrouter", "openai/gpt-4o"), [], [])

        self.assertEqual(message["tool_calls"][0]["function"]["arguments"], {"notes": "done"})

    def test_streams_content_deltas(self):
        chunks = [
            {"choices": [{"delta": {"role": "assistant", "content": "Hel"}}]},
            {"choices": [{"delta": {"content": "lo"}}]},
        ]
        with patch("urllib.request.urlopen", return_value=self._fake_resp(_sse(chunks))), \
             patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test"}):
            received = []
            message = model.call_model(
                model.ModelRef("openrouter", "openai/gpt-4o"), [], [], on_token=received.append
            )

        self.assertEqual(received, ["Hel", "lo"])
        self.assertEqual(message["content"], "Hello")

    def test_streams_and_reassembles_tool_call_argument_fragments_into_a_dict(self):
        # OpenAI-style streaming sends tool call arguments as string fragments across many
        # chunks, keyed by index — this is the one real format difference from Ollama, which
        # sends the whole tool_calls array (arguments already a dict) in a single chunk.
        chunks = [
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "call_1", "function": {"name": "edit_", "arguments": '{"pa'}},
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": "file", "arguments": 'th": "x.py"}'}},
            ]}}]},
        ]
        with patch("urllib.request.urlopen", return_value=self._fake_resp(_sse(chunks))), \
             patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test"}):
            message = model.call_model(
                model.ModelRef("openrouter", "openai/gpt-4o"), [], [], on_token=lambda t: None
            )

        call = message["tool_calls"][0]
        self.assertEqual(call["id"], "call_1")
        self.assertEqual(call["function"]["name"], "edit_file")
        self.assertEqual(call["function"]["arguments"], {"path": "x.py"})


if __name__ == "__main__":
    unittest.main()
