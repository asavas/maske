"""Test helpers: config builder, stub upstream servers, a running gateway."""

from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from maske.config import hash_key, parse_config
from maske.core import Gateway
from maske.policy import PolicyStore
from maske.recognizers import tckn_is_valid
from maske.server import make_server
from maske.storage import Storage

APP_KEY = "test-app-key"
HR_KEY = "test-hr-key"
ADMIN_KEY = "test-admin-key"

POLICY = """
version = "test-1"
min_confidence = 0.5
local_fallback_model = "local"
local_embedding_model = "local-embed"

[defaults]
external = "mask"
local = "allow"

[rules.TCKN]
external = "route_local"

[rules.UNSCANNED]
external = "block"

[notice]
enabled = false

[apps.hr.rules.TCKN]
external = "block"
"""


def last_user_text(body: dict) -> str:
    for m in reversed(body.get("messages", [])):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            return "".join(p.get("text", "") for p in c if p.get("type") == "text")
    return ""


def valid_tckns_in(text: str) -> list[str]:
    """Find valid TCKNs even when separators split their digits."""
    found = []
    digits_only = re.sub(r"(?<=\d) (?=\d)", "", text)
    for source in (text, digits_only):
        for match in re.finditer(r"\d{11,}", source):
            run = match.group(0)
            for index in range(len(run) - 10):
                candidate = run[index:index + 11]
                if tckn_is_valid(candidate):
                    found.append(candidate)
    return found


# --------------------------------------------------------------------------- stub upstreams


class _StubBase(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    received: list  # set per server

    def log_message(self, *args):
        pass

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        self.received.append({"path": self.path, "headers": dict(self.headers), "body": body})
        return body

    def _json(self, obj: dict, status: int = 200) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _sse_start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True


class OpenAIStub(_StubBase):
    """OpenAI-compatible upstream that echoes the last user message."""

    def do_POST(self):
        body = self._body()
        model = body.get("model")
        status = {"fail": 500, "rate-limit": 429, "bad-request": 400}.get(model)
        if model == "fail-twice" and sum(r["body"].get("model") == model for r in self.received) <= 2:
            status = 500
        if model == "rate-limit-once" and sum(r["body"].get("model") == model for r in self.received) == 1:
            status = 429
        if status:
            self._json({"error": {"message": f"upstream failure {status}"}}, status=status)
            return
        if self.path.endswith("/embeddings"):
            inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
            self._json({"object": "list", "model": body["model"],
                        "data": [{"object": "embedding", "index": i, "embedding": [0.1, 0.2]} for i in range(len(inputs))],
                        "usage": {"prompt_tokens": 3, "total_tokens": 3}})
            return
        text = "Echo: " + last_user_text(body)
        if not body.get("stream"):
            self._json({"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                     "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
            return
        self._sse_start()
        for i in range(0, len(text), 4):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": body["model"],
                     "choices": [{"index": 0, "delta": {"content": text[i:i + 4]}, "finish_reason": None}]}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        end = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": body["model"],
               "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
        if body["model"] == "usage-on-choice":
            end["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(end).encode() + b"\n\n")
        else:
            self.wfile.write(b"data: " + json.dumps(end).encode() + b"\n\n")
            if (body.get("stream_options") or {}).get("include_usage"):
                usage_chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": body["model"],
                               "choices": [], "usage": usage}
                self.wfile.write(b"data: " + json.dumps(usage_chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class AnthropicStub(_StubBase):
    """Messages API upstream that echoes the last user message."""

    def do_POST(self):
        body = self._body()
        text = "Echo: " + last_user_text(body)
        message = {"id": "msg_test", "type": "message", "role": "assistant", "model": body["model"],
                   "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
                   "usage": {"input_tokens": 11, "output_tokens": 4}}
        if not body.get("stream"):
            self._json(message)
            return
        self._sse_start()

        def event(name, data):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())

        start = {**message, "content": [], "stop_reason": None, "usage": {"input_tokens": 11, "output_tokens": 1}}
        event("message_start", {"type": "message_start", "message": start})
        event("content_block_start", {"type": "content_block_start", "index": 0,
                                      "content_block": {"type": "text", "text": ""}})
        for i in range(0, len(text), 3):
            event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                          "delta": {"type": "text_delta", "text": text[i:i + 3]}})
        event("content_block_stop", {"type": "content_block_stop", "index": 0})
        event("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                "usage": {"output_tokens": 4}})
        event("message_stop", {"type": "message_stop"})


def start_stub(handler_cls) -> tuple[ThreadingHTTPServer, list, str]:
    received: list = []
    cls = type("Stub", (handler_cls,), {"received": received})
    server = ThreadingHTTPServer(("127.0.0.1", 0), cls)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, received, f"http://127.0.0.1:{server.server_address[1]}"


# --------------------------------------------------------------------------- gateway under test


class GatewayFixture:
    """A configured gateway (mock + stub upstreams) with a running HTTP server."""

    def __init__(self, policy_text: str = POLICY, with_anthropic: bool = False, store_content: str = "masked",
                 anthropic_options: dict | None = None, openai_headers: dict | None = None,
                 openai_headers_env: dict | None = None, extra_providers: dict | None = None,
                 extra_models: dict | None = None, model_overrides: dict | None = None, storage=None,
                 telemetry=None, extensions=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.policy_path = os.path.join(self.tmp.name, "policy.toml")
        with open(self.policy_path, "w") as f:
            f.write(policy_text)
        self.openai, self.openai_received, openai_url = start_stub(OpenAIStub)
        self.stubs = [self.openai]
        raw = {
            "storage": {"path": os.path.join(self.tmp.name, "log.sqlite3"), "retention_days": 30,
                        "store_content": store_content},
            "policy": {"path": self.policy_path},
            "admin": {"key_sha256": hash_key(ADMIN_KEY)},
            "providers": {
                "mock": {"type": "mock"},
                "ext": {"type": "openai_compatible", "base_url": openai_url + "/v1",
                        **({"headers": openai_headers} if openai_headers is not None else {}),
                        **({"headers_env": openai_headers_env} if openai_headers_env is not None else {})},
            },
            "models": {
                "local": {"provider": "mock", "upstream_model": "echo", "location": "local"},
                "local-embed": {"provider": "mock", "upstream_model": "echo-embed", "location": "local",
                                "kind": "embeddings"},
                "external": {"provider": "ext", "upstream_model": "ext-model", "location": "external"},
                "external-embed": {"provider": "ext", "upstream_model": "ext-embed", "location": "external",
                                   "kind": "embeddings"},
                "broken": {"provider": "ext", "upstream_model": "fail", "location": "external"},
            },
            "apps": {
                "app": {"key_sha256": hash_key(APP_KEY), "allowed_models": ["*"]},
                "hr": {"key_sha256": hash_key(HR_KEY), "allowed_models": ["external", "local"]},
            },
        }
        for name in (extra_providers or {}):
            if name in raw["providers"]:
                raise ValueError(f"extra provider {name!r} conflicts with a fixture provider")
        for name in (extra_models or {}):
            if name in raw["models"]:
                raise ValueError(f"extra model {name!r} conflicts with a fixture model")
        for name, options in (model_overrides or {}).items():
            if name not in raw["models"]:
                raise ValueError(f"model override {name!r} does not match a fixture model")
            raw["models"][name].update(options)
        raw["providers"].update(extra_providers or {})
        raw["models"].update(extra_models or {})
        if with_anthropic:
            self.anthropic, self.anthropic_received, anthropic_url = start_stub(AnthropicStub)
            self.stubs.append(self.anthropic)
            raw["providers"]["claude"] = {"type": "anthropic", "base_url": anthropic_url, "max_retries": 0,
                                          **(anthropic_options or {})}
            raw["models"]["claude"] = {"provider": "claude", "upstream_model": "claude-opus-5-5",
                                       "location": "external"}
            os.environ.setdefault("ANTHROPIC_API_KEY", "test-key-not-real")
        self.config = parse_config(raw, base_dir=self.tmp.name)
        self.storage = storage if storage is not None else Storage(self.config.db_path, self.config.retention_days)
        self.gateway = Gateway(self.config, PolicyStore(self.policy_path, self.config.model_locations), self.storage,
                               telemetry=telemetry, extensions=extensions)
        self.mock = self.gateway.providers["mock"]
        self.server = make_server(self.gateway, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def request(self, method: str, path: str, body: dict | None = None, key: str | None = APP_KEY,
                headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/json"}
        if key:
            h["Authorization"] = f"Bearer {key}"
        h.update(headers or {})
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def chat(self, content: str, model: str = "external", key: str = APP_KEY, stream: bool = False, **extra):
        body = {"model": model, "messages": [{"role": "user", "content": content}], "stream": stream, **extra}
        status, headers, data = self.request("POST", "/v1/chat/completions", body, key)
        if stream:
            return status, headers, data.decode()
        return status, headers, json.loads(data)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        for stub in self.stubs:
            stub.shutdown()
            stub.server_close()
        self.gateway.close()
        self.tmp.cleanup()


def stream_text(sse: str) -> str:
    out = []
    for line in sse.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            obj = json.loads(line[6:])
            for choice in obj.get("choices", []):
                out.append((choice.get("delta") or {}).get("content") or "")
    return "".join(out)
