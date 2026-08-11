"""Single hardcoded v1 model provider: local Ollama, native tool-calling only (DESIGN.md §7).
No parsed-from-text fallback — that's the adapter-layer problem explicitly deferred to Phase 2,
so this requires a tool-calling-capable model (e.g. qwen2.5, llama3.1).
"""
import json
import urllib.request

OLLAMA_URL = "http://localhost:11434/api/chat"
MAX_ATTEMPTS = 3  # DESIGN.md §7: 3 attempts before fall-back behavior


class ModelUnavailableError(Exception):
    pass


def call_model(model: str, messages: list[dict], tools: list[dict]) -> dict:
    """Returns the assistant message dict from Ollama's /api/chat response."""
    payload = json.dumps(
        {"model": model, "messages": messages, "tools": tools, "stream": False}
    ).encode()
    last_error = None
    for _ in range(MAX_ATTEMPTS):
        try:
            req = urllib.request.Request(
                OLLAMA_URL, data=payload, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read())["message"]
        except (OSError, KeyError, json.JSONDecodeError) as e:
            # OSError covers both urllib.error.URLError (a subclass) and raw socket errors
            # (e.g. http.client.RemoteDisconnected) that arrive unwrapped.
            last_error = e
    raise ModelUnavailableError(f"model {model!r} unreachable after {MAX_ATTEMPTS} attempts: {last_error}")
