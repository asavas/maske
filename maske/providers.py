"""Model providers. Every provider speaks the OpenAI chat-completions shape to the
gateway core, whatever the upstream API is.

- openai_compatible: any server with an OpenAI-style API (Ollama, vLLM, OpenAI, ...).
  Uses only the standard library.
- anthropic: Claude through the official `anthropic` Python SDK (optional dependency,
  imported only when such a provider is configured).
- mock: deterministic echo model for tests and demos; no network.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator

from .config import ProviderConfig


class UpstreamError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _completion_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex[:24]}"


def text_of(content) -> str:
    """Plain text of an OpenAI message content (string or list of parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")


class Provider:
    def __init__(self, config: ProviderConfig):
        self.config = config

    def chat(self, body: dict, upstream_model: str) -> dict:
        raise NotImplementedError

    def chat_stream(self, body: dict, upstream_model: str) -> Iterator[dict]:
        raise NotImplementedError

    def embeddings(self, body: dict, upstream_model: str) -> dict:
        raise UpstreamError(400, f"provider {self.config.name!r} does not offer embeddings")


# --------------------------------------------------------------------------- mock


class MockProvider(Provider):
    """Echoes the last user message. Keeps what it received so tests can inspect it."""

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self.received: list[dict] = []
        self.delay_s = float(config.options.get("delay_s", 0))

    def _reply(self, body: dict) -> str:
        self.received.append(body)
        if self.delay_s:
            time.sleep(self.delay_s)
        last_user = next((m for m in reversed(body.get("messages", [])) if m.get("role") == "user"), {})
        return "Echo: " + text_of(last_user.get("content"))

    def chat(self, body: dict, upstream_model: str) -> dict:
        text = self._reply(body)
        prompt_tokens = sum(len(text_of(m.get("content")).split()) for m in body.get("messages", []))
        return {
            "id": _completion_id(),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": upstream_model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": len(text.split()),
                      "total_tokens": prompt_tokens + len(text.split())},
        }

    def chat_stream(self, body: dict, upstream_model: str) -> Iterator[dict]:
        text = self._reply(body)
        cid, created = _completion_id(), int(time.time())
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": upstream_model}
        yield {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]}
        step = 5  # small chunks on purpose, so placeholders get split across chunks
        for i in range(0, len(text), step):
            yield {**base, "choices": [{"index": 0, "delta": {"content": text[i:i + step]}, "finish_reason": None}]}
        yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}

    def embeddings(self, body: dict, upstream_model: str) -> dict:
        self.received.append(body)
        inputs = body.get("input")
        inputs = [inputs] if isinstance(inputs, str) else list(inputs or [])
        data = []
        for i, text in enumerate(inputs):
            digest = hashlib.sha256(str(text).encode()).digest()
            data.append({"object": "embedding", "index": i, "embedding": [b / 255 for b in digest[:16]]})
        return {"object": "list", "data": data, "model": upstream_model,
                "usage": {"prompt_tokens": sum(len(str(t).split()) for t in inputs), "total_tokens": 0}}


# --------------------------------------------------------------------------- OpenAI-compatible


class OpenAICompatibleProvider(Provider):
    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        stream_include_usage = config.options.get("stream_include_usage", True)
        if not isinstance(stream_include_usage, bool):
            raise ValueError(f"provider {config.name!r}: stream_include_usage must be a boolean")
        self._stream_include_usage = stream_include_usage

    def _request(self, path: str, payload: dict) -> urllib.request.Request:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        headers.update(self.config.headers)
        for header, env_name in self.config.headers_env.items():
            value = os.environ.get(env_name, "")
            if not value:
                continue
            headers[header] = value
        if any(any(char in value for char in "\r\n\0") for value in headers.values()):
            raise UpstreamError(500, "configured upstream header value is invalid")
        return urllib.request.Request(
            self.config.base_url + path, data=json.dumps(payload).encode(), headers=headers, method="POST"
        )

    def _secret_values(self) -> list[str]:
        """Values that must never appear in an error message: the API key and env-sourced header values."""
        values = [self.config.api_key] + [os.environ.get(env, "") for env in self.config.headers_env.values()]
        return sorted({v for v in values if v}, key=len, reverse=True)

    def _open(self, req: urllib.request.Request):
        try:
            return urllib.request.urlopen(req, timeout=self.config.timeout_s)
        except urllib.error.HTTPError as exc:
            detail = exc.read(2000).decode("utf-8", "replace")
            exc.close()
            for value in self._secret_values():
                detail = detail.replace(value, "[redacted]")
            raise UpstreamError(exc.code, f"upstream {self.config.name}: HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise UpstreamError(502, f"upstream {self.config.name} unreachable: {exc}") from None

    def chat(self, body: dict, upstream_model: str) -> dict:
        payload = {**body, "model": upstream_model, "stream": False}
        with self._open(self._request("/chat/completions", payload)) as resp:
            return json.loads(resp.read())

    def chat_stream(self, body: dict, upstream_model: str) -> Iterator[dict]:
        stream_options = body.get("stream_options")
        if stream_options is not None and not isinstance(stream_options, dict):
            raise UpstreamError(400, "'stream_options' must be an object")
        payload = {**body, "model": upstream_model, "stream": True}
        if self._stream_include_usage:
            payload["stream_options"] = {**(stream_options or {}), "include_usage": True}
        resp = self._open(self._request("/chat/completions", payload))
        with resp:
            for raw in resp:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                yield json.loads(data)

    def embeddings(self, body: dict, upstream_model: str) -> dict:
        payload = {**body, "model": upstream_model}
        with self._open(self._request("/embeddings", payload)) as resp:
            return json.loads(resp.read())


# --------------------------------------------------------------------------- Anthropic

_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls",
           "refusal": "content_filter", "pause_turn": "stop", "model_context_window_exceeded": "length"}


def _anthropic_block(part: dict) -> dict:
    if part.get("type") == "text":
        return {"type": "text", "text": part.get("text", "")}
    if part.get("type") == "image_url":
        url = (part.get("image_url") or {}).get("url", "")
        if url.startswith("data:") and ";base64," in url:
            media_type, data = url[5:].split(";base64,", 1)
            return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
        return {"type": "image", "source": {"type": "url", "url": url}}
    raise UpstreamError(400, f"content part {part.get('type')!r} is not supported for this provider")


def to_anthropic_request(body: dict, upstream_model: str, options: dict, stream: bool) -> dict:
    """Translate an OpenAI chat-completions body to Messages API parameters."""
    if body.get("tools") or body.get("functions"):
        raise UpstreamError(400, "tool calling through the anthropic provider is not supported in the MVP")
    system_parts: list[str] = []
    messages: list[dict] = []
    for m in body.get("messages", []):
        role = m.get("role")
        if role in ("system", "developer"):
            system_parts.append(text_of(m.get("content")))
        elif role in ("user", "assistant"):
            content = m.get("content")
            if isinstance(content, list):
                blocks = [_anthropic_block(p) for p in content if isinstance(p, dict)]
            else:
                blocks = [{"type": "text", "text": content or ""}]
            messages.append({"role": role, "content": blocks})
        else:
            raise UpstreamError(400, f"message role {role!r} is not supported for this provider in the MVP")
    max_tokens = body.get("max_completion_tokens") or body.get("max_tokens")
    params: dict = {
        "model": upstream_model,
        "max_tokens": int(max_tokens or options.get("max_tokens", 64000 if stream else 16000)),
        "messages": messages,
    }
    if system_parts:
        params["system"] = "\n\n".join(p for p in system_parts if p)
    stop = body.get("stop")
    if stop:
        params["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
    if options.get("effort"):
        params["output_config"] = {"effort": options["effort"]}
    # temperature / top_p are not forwarded: current Claude models reject them.
    return params


class AnthropicProvider(Provider):
    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        try:
            import anthropic  # optional dependency
        except ImportError as exc:
            raise RuntimeError(
                f"provider {config.name!r} needs the 'anthropic' package: pip install anthropic"
            ) from exc
        self._sdk = anthropic
        kwargs = {"timeout": config.timeout_s, "max_retries": int(config.options.get("max_retries", 2))}
        if config.api_key:
            kwargs["api_key"] = config.api_key
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self._client = anthropic.Anthropic(**kwargs)
        self._fallbacks = config.options.get("fallbacks")  # e.g. "default"

    def _create(self, params: dict, stream: bool):
        try:
            if self._fallbacks:
                return self._client.beta.messages.create(
                    **params, betas=["server-side-fallback-2026-07-01"], fallbacks=self._fallbacks, stream=stream
                )
            return self._client.messages.create(**params, stream=stream)
        except self._sdk.APIStatusError as exc:
            raise UpstreamError(exc.status_code, f"upstream {self.config.name}: {exc.message}") from None
        except self._sdk.APIConnectionError as exc:
            raise UpstreamError(502, f"upstream {self.config.name} unreachable: {exc}") from None

    def chat(self, body: dict, upstream_model: str) -> dict:
        params = to_anthropic_request(body, upstream_model, self.config.options, stream=False)
        msg = self._create(params, stream=False)
        text = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
        usage = msg.usage
        return {
            "id": _completion_id(),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": msg.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                         "finish_reason": _FINISH.get(msg.stop_reason or "", "stop")}],
            "usage": {"prompt_tokens": usage.input_tokens, "completion_tokens": usage.output_tokens,
                      "total_tokens": usage.input_tokens + usage.output_tokens},
        }

    def chat_stream(self, body: dict, upstream_model: str) -> Iterator[dict]:
        params = to_anthropic_request(body, upstream_model, self.config.options, stream=True)
        events = self._create(params, stream=True)
        cid, created = _completion_id(), int(time.time())
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": upstream_model}
        prompt_tokens = completion_tokens = 0
        try:
            for event in events:
                etype = getattr(event, "type", None)
                if etype == "message_start":
                    base["model"] = event.message.model
                    prompt_tokens = event.message.usage.input_tokens or 0
                    yield {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                                                "finish_reason": None}]}
                elif etype == "content_block_delta" and getattr(event.delta, "type", None) == "text_delta":
                    yield {**base, "choices": [{"index": 0, "delta": {"content": event.delta.text},
                                                "finish_reason": None}]}
                elif etype == "message_delta":
                    completion_tokens = getattr(event.usage, "output_tokens", 0) or 0
                    reason = _FINISH.get(getattr(event.delta, "stop_reason", None) or "", "stop")
                    yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
                           "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                                     "total_tokens": prompt_tokens + completion_tokens}}
        except self._sdk.APIStatusError as exc:
            raise UpstreamError(exc.status_code, f"upstream {self.config.name}: {exc.message}") from None
        except self._sdk.APIConnectionError as exc:
            raise UpstreamError(502, f"upstream {self.config.name} unreachable: {exc}") from None


_TYPES = {"mock": MockProvider, "openai_compatible": OpenAICompatibleProvider, "anthropic": AnthropicProvider}


def build_providers(configs: dict[str, ProviderConfig]) -> dict[str, Provider]:
    return {name: _TYPES[c.type](c) for name, c in configs.items()}
