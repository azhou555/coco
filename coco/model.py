"""Model providers: local Ollama and OpenRouter (DESIGN.md §7's Phase 2 adapter layer, scoped to
two providers that both already speak OpenAI-style function-calling — no text-parsing fallback
needed). Both normalize to the same message shape: response["content"] is a string, each
response["tool_calls"][i]["function"]["arguments"] is a dict, never a raw JSON string.
"""
import json
import os
import urllib.request
from collections import namedtuple
from pathlib import Path

OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_URL = f"{OLLAMA_BASE_URL}/api/chat"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_URL = f"{OPENROUTER_BASE_URL}/chat/completions"
MAX_ATTEMPTS = 3  # DESIGN.md §7: 3 attempts before fall-back behavior

# User-level, not per-sandbox: which model you're talking to is a preference about you, not
# about any one project, so it's remembered the same way across every sandbox_root.
LAST_MODEL_PATH = Path.home() / ".config" / "coco" / "model.json"

ModelRef = namedtuple("ModelRef", ["provider", "id"])


class ModelUnavailableError(Exception):
    pass


def load_last_model() -> ModelRef | None:
    """The most recently picked-via-TUI model, or None if there isn't one (first run, or the
    file is missing/corrupt — treated as no-saved-model-at-all rather than raising)."""
    try:
        data = json.loads(LAST_MODEL_PATH.read_text())
        return ModelRef(data["provider"], data["id"])
    except (OSError, KeyError, json.JSONDecodeError):
        return None


def save_last_model(ref: ModelRef) -> None:
    try:
        LAST_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        LAST_MODEL_PATH.write_text(json.dumps({"provider": ref.provider, "id": ref.id}))
    except OSError:
        pass  # ponytail: best-effort — a session shouldn't fail just because $HOME is read-only


class ModelSelection:
    """Mutable current-model holder. call_model() calls it to resolve the live value, so the TUI
    can mutate .current mid-session and have the next call_model pick it up — no need to thread a
    fresh model_name through orchestrator.run/subloop.run_step on every switch."""

    def __init__(self, initial: ModelRef | None = None):
        self.current = initial

    def __call__(self) -> ModelRef | None:
        return self.current


def list_ollama_models() -> list[str]:
    """Names of models Ollama currently has pulled, via GET /api/tags."""
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        return sorted(m["name"] for m in data["models"])
    except (OSError, KeyError, json.JSONDecodeError) as e:
        raise ModelUnavailableError(f"could not list Ollama models: {e}") from e


def list_openrouter_models() -> list[dict]:
    """Tool-calling-capable models from OpenRouter's public catalog, via GET /api/v1/models —
    no API key needed just to browse. Filtered from ~400 to the ones that support function
    calling ("tools" in supported_parameters), since a plan/sub-loop step needs tool calls."""
    try:
        req = urllib.request.Request(f"{OPENROUTER_BASE_URL}/models")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        models = [
            {"id": m["id"], "name": m.get("name", m["id"])}
            for m in data["data"]
            if "tools" in m.get("supported_parameters", [])
        ]
        return sorted(models, key=lambda m: m["id"])
    except (OSError, KeyError, json.JSONDecodeError) as e:
        raise ModelUnavailableError(f"could not list OpenRouter models: {e}") from e


def _stream_ollama(resp, on_token) -> dict:
    message = {"role": "assistant", "content": ""}
    for line in resp:
        if not line.strip():
            continue
        chunk = json.loads(line)
        delta = chunk["message"]
        # Reasoning models (e.g. glm-4.7-flash) emit a long "thinking" phase with empty
        # content first — stream it too, or the log sits blank for exactly the duration this
        # feature exists to fix. It's shown but not fed back into the conversation as content.
        if delta.get("thinking"):
            on_token(delta["thinking"])
        if delta.get("content"):
            message["content"] += delta["content"]
            on_token(delta["content"])
        if delta.get("tool_calls"):
            message["tool_calls"] = delta["tool_calls"]
        if chunk.get("done"):
            break
    return message


def _call_ollama(model_id: str, messages: list[dict], tools: list[dict], on_token) -> dict:
    payload = json.dumps(
        {"model": model_id, "messages": messages, "tools": tools, "stream": on_token is not None}
    ).encode()
    last_error = None
    for _ in range(MAX_ATTEMPTS):
        try:
            req = urllib.request.Request(
                OLLAMA_URL, data=payload, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                if on_token is None:
                    return json.loads(resp.read())["message"]
                # ponytail: a connection drop mid-stream retries the whole request below, which
                # can re-emit tokens for a partial turn into on_token. Rare and cosmetic only —
                # add de-dup if it ever proves confusing in practice.
                return _stream_ollama(resp, on_token)
        except (OSError, KeyError, json.JSONDecodeError) as e:
            # OSError covers both urllib.error.URLError (a subclass) and raw socket errors
            # (e.g. http.client.RemoteDisconnected) that arrive unwrapped.
            last_error = e
    raise ModelUnavailableError(f"model {model_id!r} unreachable after {MAX_ATTEMPTS} attempts: {last_error}")


def _parse_tool_call_arguments(tool_calls: list[dict]) -> None:
    """OpenRouter (OpenAI-shaped) sends function.arguments as a JSON string; every other part of
    coco (subloop._dispatch, in particular) expects a dict, matching what Ollama already sends."""
    for call in tool_calls:
        args = call["function"]["arguments"]
        if isinstance(args, str):
            call["function"]["arguments"] = json.loads(args) if args else {}


def _stream_openrouter(resp, on_token) -> dict:
    message = {"role": "assistant", "content": ""}
    tool_calls: dict[int, dict] = {}
    for line in resp:
        line = line.decode() if isinstance(line, bytes) else line
        line = line.strip()
        if not line.startswith("data: "):
            continue
        data = line[len("data: "):]
        if data == "[DONE]":
            break
        delta = json.loads(data)["choices"][0]["delta"]
        if delta.get("content"):
            message["content"] += delta["content"]
            on_token(delta["content"])
        for fragment in delta.get("tool_calls") or []:
            call = tool_calls.setdefault(
                fragment["index"], {"id": None, "function": {"name": "", "arguments": ""}}
            )
            if fragment.get("id"):
                call["id"] = fragment["id"]
            fn = fragment.get("function") or {}
            if fn.get("name"):
                call["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                call["function"]["arguments"] += fn["arguments"]
    if tool_calls:
        ordered = [tool_calls[i] for i in sorted(tool_calls)]
        _parse_tool_call_arguments(ordered)
        message["tool_calls"] = ordered
    return message


def _call_openrouter(model_id: str, messages: list[dict], tools: list[dict], on_token) -> dict:
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise ModelUnavailableError("OPENROUTER_API_KEY is not set")
    payload = json.dumps(
        {"model": model_id, "messages": messages, "tools": tools, "stream": on_token is not None}
    ).encode()
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    last_error = None
    for _ in range(MAX_ATTEMPTS):
        try:
            req = urllib.request.Request(OPENROUTER_URL, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                if on_token is None:
                    message = json.loads(resp.read())["choices"][0]["message"]
                    if message.get("tool_calls"):
                        _parse_tool_call_arguments(message["tool_calls"])
                    return message
                return _stream_openrouter(resp, on_token)
        except (OSError, KeyError, json.JSONDecodeError) as e:
            last_error = e
    raise ModelUnavailableError(f"model {model_id!r} unreachable after {MAX_ATTEMPTS} attempts: {last_error}")


def call_model(model, messages: list[dict], tools: list[dict], on_token=None) -> dict:
    """Returns the assistant message dict from the resolved provider's chat endpoint.

    model: a ModelRef, a bare model name string (implicitly ModelRef("ollama", name), for
    backward compatibility), or a zero-arg callable (e.g. ModelSelection) resolved fresh on
    every call — this is what lets a mid-session provider/model switch take effect immediately.
    on_token: if given, streams the response and calls on_token(text) for each content delta as
    it arrives instead of blocking silently until the full response is back.
    """
    ref = model() if callable(model) else model
    if isinstance(ref, str):
        ref = ModelRef("ollama", ref)
    if ref.provider == "ollama":
        return _call_ollama(ref.id, messages, tools, on_token)
    if ref.provider == "openrouter":
        return _call_openrouter(ref.id, messages, tools, on_token)
    raise ModelUnavailableError(f"unknown model provider {ref.provider!r}")
