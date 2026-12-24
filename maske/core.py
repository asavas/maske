"""Request pipeline, independent of HTTP:

identity -> detection -> policy -> masking -> routing -> unmasking -> notice -> log
"""

from __future__ import annotations

import copy
import importlib
import json
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from .config import AppConfig, Config
from .extensions import ExtensionError, Rejection, RequestContext
from .masking import PLACEHOLDER_HINT, Masker, StreamUnmasker, mask_for_log
from .notice import notice
from .policy import BLOCK, UNSCANNED, PolicyStore
from .providers import Provider, UpstreamError, build_providers, text_of
from .recognizers import ENTITY_TYPES, Entity, detect, detect_with
from .storage import BaseStorage, iso, open_storage, utc_now
from .telemetry import Telemetry, open_telemetry

LOG_MIN_SCORE = 0.4  # logs are masked more aggressively than traffic


@dataclass
class GatewayResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: dict | None = None
    stream: Iterator[bytes] | None = None


def error_body(message: str, err_type: str, code: str | None = None) -> dict:
    return {"error": {"message": message, "type": err_type, "code": code}}


# --------------------------------------------------------------------------- text access


class _TextSlots:
    """Collects every text field of a request so it can be scanned and rewritten."""

    def __init__(self):
        self.slots: list[tuple[object, object]] = []  # (container, key)
        self.unscanned = False

    def add(self, container, key) -> None:
        if isinstance(container[key], str):
            self.slots.append((container, key))

    def texts(self) -> list[str]:
        return [c[k] for c, k in self.slots]


def _add_placeholder_hint(messages: list) -> None:
    """Append the placeholder hint to the first system/developer message.

    A separate system message placed before the application's own one changes the prompt the
    application tested (and some chat templates only honour one system message), so the hint
    goes at the end of the existing instructions; only when there are none is a system message
    inserted.
    """
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("system", "developer"):
            continue
        content = m.get("content")
        if isinstance(content, str):
            m["content"] = f"{content}\n\n{PLACEHOLDER_HINT}" if content else PLACEHOLDER_HINT
            return
        if isinstance(content, list):
            content.append({"type": "text", "text": PLACEHOLDER_HINT})
            return
        break
    messages.insert(0, {"role": "system", "content": PLACEHOLDER_HINT})


def _chat_slots(body: dict) -> _TextSlots:
    slots = _TextSlots()
    for m in body.get("messages", []):
        content = m.get("content")
        if isinstance(content, str):
            slots.add(m, "content")
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    slots.add(part, "text")
                elif isinstance(part, dict):
                    slots.unscanned = True
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            if "arguments" in fn:
                slots.add(fn, "arguments")
    return slots


def _embedding_slots(body: dict) -> _TextSlots:
    slots = _TextSlots()
    inp = body.get("input")
    if isinstance(inp, str):
        slots.add(body, "input")
    elif isinstance(inp, list):
        for i, item in enumerate(inp):
            if isinstance(item, str):
                slots.add(inp, i)
            else:
                slots.unscanned = True  # token arrays cannot be scanned
    return slots


# --------------------------------------------------------------------------- gateway


class Gateway:
    def __init__(self, config: Config, policy_store: PolicyStore | None = None,
                 storage: BaseStorage | None = None, providers: dict[str, Provider] | None = None,
                 telemetry: Telemetry | None = None, extensions: list[object] | None = None):
        self.config = config
        self.policies = policy_store or PolicyStore(config.policy_path, config.model_locations)
        self.storage = storage if storage is not None else open_storage(config)
        self.providers = providers if providers is not None else build_providers(config.providers)
        try:
            self.telemetry = telemetry if telemetry is not None else open_telemetry()
        except Exception:
            self.storage.close()
            raise
        try:
            if extensions is None:
                self._extensions = self._load_extensions(config)
            else:
                self._extensions = [
                    (getattr(extension, "name", type(extension).__name__), extension)
                    for extension in extensions
                ]
        except Exception as exc:
            cleanup_errors = []
            for resource in (self.storage, self.telemetry):
                try:
                    resource.close()
                except Exception as cleanup_error:
                    cleanup_errors.append(type(cleanup_error).__name__)
            if cleanup_errors:
                exc.add_note("extension startup cleanup failed: " + ", ".join(cleanup_errors))
            raise
        self._after_request_warned: set[int] = set()
        self._after_request_lock = threading.Lock()
        self._sleep = time.sleep

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _load_extensions(config: Config) -> list[tuple[str, object]]:
        extensions = []
        for item in config.extensions:
            try:
                module = importlib.import_module(item.module)
            except Exception as exc:
                raise ExtensionError(
                    f"could not import extension {item.name!r} module {item.module!r} "
                    f"({type(exc).__name__})"
                ) from exc
            factory = getattr(module, "create_extension", None)
            if not callable(factory):
                raise ExtensionError(
                    f"extension {item.name!r} module {item.module!r} has no create_extension factory"
                )
            try:
                extension = factory(item.name, dict(item.options), config)
            except Exception as exc:
                raise ExtensionError(
                    f"extension {item.name!r} factory failed ({type(exc).__name__})"
                ) from exc
            extensions.append((item.name, extension))
        return extensions

    def authenticate(self, token: str) -> AppConfig | None:
        for name, extension in self._extensions:
            try:
                hook = getattr(extension, "authenticate", None)
                if hook is None:
                    continue
                app = hook(token)
            except Exception as exc:
                raise ExtensionError(f"extension {name!r} authenticate failed") from exc
            if app is not None:
                return app
        return self.config.app_for_key(token)

    def _before_request(self, context: RequestContext, log_base: dict, headers: dict, t0: float):
        for name, extension in self._extensions:
            try:
                hook = getattr(extension, "before_request", None)
                if hook is None:
                    continue
                rejection = hook(context)
            except Exception:
                code = "extension_error"
                response = GatewayResponse(
                    503,
                    {**headers},
                    error_body("request failed in extension", "extension_error", code),
                )
            else:
                if rejection is None:
                    continue
                code = rejection.code
                response = GatewayResponse(
                    rejection.status,
                    {**headers, **rejection.headers},
                    error_body(rejection.message, rejection.type, rejection.code),
                )
            self._log(
                **log_base,
                status=response.status,
                error=f"rejected by extension {name}: {code}",
                latency_total_ms=_ms(t0),
                latency_gateway_ms=_ms(t0),
            )
            return response
        return None

    def _headers(self, request_id: str, decision: str, model: str | None, found: Counter) -> dict[str, str]:
        headers = {"X-Gateway-Request-Id": request_id, "X-Gateway-Decision": decision}
        if model:
            headers["X-Gateway-Model"] = model
        if found:
            headers["X-Gateway-Entities"] = ",".join(f"{k}={v}" for k, v in sorted(found.items()))
        return headers

    def _log(self, **record) -> None:
        if self.config.store_content == "none":
            record["request_masked"] = None
            record["response_masked"] = None
        record["_end_ns"] = time.time_ns()
        self.telemetry.record(record)
        stored = {key: value for key, value in record.items() if not key.startswith("_")}
        if isinstance(stored.get("attempts"), list):
            stored["attempts"] = [
                {key: value for key, value in attempt.items() if not key.startswith("_")}
                for attempt in stored["attempts"]
            ]
        self.storage.log(stored)
        for index, (name, extension) in enumerate(self._extensions):
            try:
                hook = getattr(extension, "after_request", None)
                if hook is None:
                    continue
                hook(stored)
            except Exception as exc:
                with self._after_request_lock:
                    if index in self._after_request_warned:
                        continue
                    self._after_request_warned.add(index)
                print(
                    f"warning: after_request failed for extension {name} ({type(exc).__name__})",
                    file=sys.stderr,
                    flush=True,
                )

    def _recognize(self, text: str) -> list[Entity]:
        """Collect ``recognize`` hook candidates for one text; fail closed on bad output."""
        extra: list[Entity] = []
        for name, extension in self._extensions:
            hook = getattr(extension, "recognize", None)
            if hook is None:
                continue
            try:
                items = hook(text)
            except Exception as exc:
                raise ExtensionError(f"extension {name!r} recognize failed") from exc
            if not isinstance(items, list):
                raise ExtensionError(f"extension {name!r} recognize returned a non-list")
            for item in items:
                if not isinstance(item, Entity) or item.type not in ENTITY_TYPES:
                    raise ExtensionError(f"extension {name!r} recognize returned an invalid entity")
            extra.extend(items)
        return extra

    def _log_mask(self, text: str, min_score: float = 0.5) -> str:
        """mask_for_log with extension recognizers; if a hook fails, nothing of the text is stored."""
        if not text:
            return text
        try:
            extra = self._recognize(text)
        except ExtensionError:
            return "[redacted]"
        return mask_for_log(text, min_score, extra)

    def _scan(self, slots: _TextSlots, thresholds: dict[str, float]):
        entities_per_slot = []
        found: Counter[str] = Counter()
        for text in slots.texts():
            ents = [e for e in detect_with(text, self._recognize(text))
                    if e.score >= thresholds.get(e.type, 0.5)]
            entities_per_slot.append(ents)
            found.update(e.type for e in ents)
        if slots.unscanned:
            found[UNSCANNED] += 1
        return entities_per_slot, found

    def _check_model(self, app: AppConfig, model, kind: str) -> GatewayResponse | None:
        if not isinstance(model, str) or model not in self.config.models:
            return GatewayResponse(404, body=error_body(f"model {model!r} is not configured", "invalid_request_error",
                                                       "model_not_found"))
        if self.config.models[model].kind != kind:
            return GatewayResponse(400, body=error_body(f"model {model!r} is not a {kind} model",
                                                       "invalid_request_error", "wrong_model_kind"))
        if not app.allows(model):
            return GatewayResponse(403, body=error_body(f"app {app.name!r} may not use model {model!r}",
                                                       "permission_error", "model_not_allowed"))
        return None

    def _run_models(self, model_name: str, operation, *, stream: bool = False):
        attempts: list[dict] = []
        last_error = None
        primary = self.config.models[model_name]
        for candidate_name in [model_name, *primary.fallbacks]:
            target = self.config.models[candidate_name]
            for retry in range(target.retries + 1):
                started = time.perf_counter()
                attempt_start_ns = time.time_ns()
                try:
                    result = operation(target)
                    if stream:
                        upstream = iter(result)
                        first = next(upstream, None)
                        result = (upstream, first)
                    attempts.append({"model": candidate_name, "status": 200, "error": None, "ms": _ms(started),
                                     "_start_ns": attempt_start_ns})
                    return target, result, attempts, None
                except UpstreamError as exc:
                    last_error = exc
                    retryable = exc.status == 429 or exc.status >= 500
                    attempts.append({
                        "model": candidate_name,
                        "status": exc.status,
                        "error": self._log_mask(exc.message, LOG_MIN_SCORE)[:300],
                        "ms": _ms(started),
                        "_start_ns": attempt_start_ns,
                    })
                    if not retryable:
                        return None, None, attempts, exc
                    if retry < target.retries:
                        backoff_ms = target.retry_backoff_ms * (retry + 1)
                        attempts[-1]["backoff_ms"] = backoff_ms
                        self._sleep(backoff_ms / 1000)
                    else:
                        break
        return None, None, attempts, last_error

    @staticmethod
    def _set_serving_model(headers: dict, target, requested_target: str) -> None:
        headers["X-Gateway-Model"] = target.name
        if target.name != requested_target:
            headers["X-Gateway-Fallback"] = requested_target

    # ------------------------------------------------------------------ chat

    def chat(self, app: AppConfig, user: str | None, body: dict, *,
             traceparent: str | None = None) -> GatewayResponse:
        start_ns = time.time_ns()
        t0 = time.perf_counter()
        request_id = f"vgw-{uuid.uuid4().hex[:20]}"
        model = body.get("model")
        if not isinstance(body.get("messages"), list) or not body["messages"]:
            return GatewayResponse(400, body=error_body("'messages' must be a non-empty list", "invalid_request_error"))
        if body.get("stream_options") is not None and not isinstance(body.get("stream_options"), dict):
            return GatewayResponse(400, body=error_body("'stream_options' must be an object", "invalid_request_error"))
        problem = self._check_model(app, model, "chat")
        if problem:
            return problem

        policy = self.policies.get()
        ap = policy.for_app(app.name)
        original = body
        body = copy.deepcopy(body)
        stream = bool(body.pop("stream", False))
        slots = _chat_slots(body)
        try:
            entities_per_slot, found = self._scan(slots, ap.min_confidence)
        except ExtensionError:
            return GatewayResponse(
                503, body=error_body("request failed in extension", "extension_error", "recognizer_error")
            )
        decision = policy.evaluate(app.name, found, model, self.config.model_locations, "chat")

        all_text = "\n".join(slots.texts())
        log_base = dict(
            id=request_id, ts=iso(utc_now()), app=app.name, key_id=app.attributes.get("key_id"),
            user_id=user, endpoint="chat",
            requested_model=model, routed_model=decision.target_model, location=decision.location,
            decision=decision.action, reasons=decision.reasons, entities=dict(found), stream=int(stream),
            request_masked=self._log_mask(_messages_for_log(original), LOG_MIN_SCORE), policy_version=policy.version,
            _start_ns=start_ns, _traceparent=traceparent,
        )
        headers = self._headers(request_id, decision.action, decision.target_model, found)

        if decision.action == BLOCK:
            msg = "request blocked by policy: " + "; ".join(decision.reasons)
            self._log(**log_base, status=403, error=msg,
                      latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0))
            return GatewayResponse(403, headers, error_body(msg, "policy_blocked", "personal_data_blocked"))

        rejection = self._before_request(
            RequestContext(request_id, app, user, "chat", model, decision.target_model, decision.location, stream),
            log_base, headers, t0,
        )
        if rejection:
            return rejection

        # Mask the selected data classes in place.
        masker = Masker(reserved_text=all_text)
        for (container, key), ents in zip(slots.slots, entities_per_slot):
            to_mask = [e for e in ents if e.type in decision.mask_types]
            if to_mask:
                container[key] = masker.mask(container[key], to_mask)
        if masker.mapping_size and ap.placeholder_hint:
            _add_placeholder_hint(body["messages"])
        unmasker_active = ap.unmask and masker.mapping_size > 0

        first_turn = not any(m.get("role") == "assistant" for m in body["messages"])
        notice_text = notice(ap.notice_language)["first_message"] if ap.notice_enabled and first_turn else None
        if notice_text:
            headers["X-Gateway-AI-Notice"] = "1"

        if stream:
            include_usage = bool((body.get("stream_options") or {}).get("include_usage", False))
            target, result, attempts, error = self._run_models(
                decision.target_model,
                lambda candidate: self.providers[candidate.provider].chat_stream(body, candidate.upstream_model),
                stream=True,
            )
            if error:
                up_ms = _upstream_ms(attempts)
                self._log(**log_base, attempts=attempts, status=error.status,
                          error=self._log_mask(error.message, LOG_MIN_SCORE),
                          latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0) - up_ms)
                return GatewayResponse(error.status if error.status >= 400 else 502, headers,
                                       error_body(error.message, "upstream_error"))
            log_base["routed_model"] = target.name
            self._set_serving_model(headers, target, decision.target_model)
            return self._chat_stream(target, result[0], result[1], attempts,
                                     masker if unmasker_active else None, notice_text, headers, log_base, t0,
                                     include_usage=include_usage)

        target, result, attempts, error = self._run_models(
            decision.target_model,
            lambda candidate: self.providers[candidate.provider].chat(body, candidate.upstream_model),
        )
        up_ms = _upstream_ms(attempts)
        if error:
            self._log(**log_base, attempts=attempts, status=error.status,
                      error=self._log_mask(error.message, LOG_MIN_SCORE),
                      latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0) - up_ms)
            return GatewayResponse(error.status if error.status >= 400 else 502, headers,
                                   error_body(error.message, "upstream_error"))

        log_base["routed_model"] = target.name
        result["model"] = target.name
        self._set_serving_model(headers, target, decision.target_model)
        for choice in result.get("choices", []):
            message = choice.get("message") or {}
            if unmasker_active:
                if isinstance(message.get("content"), str):
                    message["content"] = masker.unmask(message["content"])
                for call in message.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    if isinstance(fn.get("arguments"), str):
                        fn["arguments"] = masker.unmask(fn["arguments"])
            if notice_text and choice.get("index", 0) == 0 and isinstance(message.get("content"), str):
                message["content"] = f"{notice_text}\n\n{message['content']}"
        masker.clear()

        usage = result.get("usage") or {}
        response_text = "\n".join(text_of((c.get("message") or {}).get("content")) for c in result.get("choices", []))
        self._log(**log_base, attempts=attempts, status=200, response_masked=self._log_mask(response_text, LOG_MIN_SCORE),
                  prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                  latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0) - up_ms)
        return GatewayResponse(200, headers, result)

    def _chat_stream(self, target, upstream, first, attempts, masker, notice_text, headers, log_base, t0,
                     *, include_usage: bool = False) -> GatewayResponse:
        def events() -> Iterator[bytes]:
            unmaskers: dict[int, StreamUnmasker] = {}
            collected: list[str] = []
            usage: dict = {}
            status, error = 200, None
            upstream_ms = _upstream_ms(attempts)
            stream_ms = 0.0
            notice_pending = notice_text
            chunk = first
            try:
                while chunk is not None:
                    chunk["model"] = target.name
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices", []):
                        idx = choice.get("index", 0)
                        un = unmaskers.setdefault(idx, StreamUnmasker(masker))
                        delta = choice.get("delta") or {}
                        text = delta.get("content")
                        if isinstance(text, str):
                            text = un.feed(text)
                            if notice_pending and idx == 0:
                                text = f"{notice_pending}\n\n{text}"
                                notice_pending = None
                            delta["content"] = text
                        if choice.get("finish_reason") is not None:
                            rest = un.flush()
                            if rest:
                                delta["content"] = (delta.get("content") or "") + rest
                        if delta.get("content"):
                            collected.append(delta["content"])
                    if include_usage:
                        yield _sse(chunk)
                    else:
                        had_usage = "usage" in chunk
                        chunk.pop("usage", None)
                        if chunk.get("choices") or not had_usage:
                            yield _sse(chunk)
                    t_next = time.perf_counter()
                    chunk = next(upstream, None)
                    elapsed = _ms(t_next)
                    upstream_ms += elapsed
                    stream_ms += elapsed
                # Anything still buffered (stream ended without finish_reason).
                tail = "".join(un.flush() for un in unmaskers.values())
                if tail:
                    collected.append(tail)
                    yield _sse({"id": "tail", "object": "chat.completion.chunk", "model": target.name,
                                "choices": [{"index": 0, "delta": {"content": tail}, "finish_reason": None}]})
                yield b"data: [DONE]\n\n"
            except UpstreamError as exc:
                status, error = exc.status, self._log_mask(exc.message, LOG_MIN_SCORE)
                attempts[-1]["status"] = exc.status
                attempts[-1]["error"] = error[:300]
                yield _sse(error_body(exc.message, "upstream_error"))
            finally:
                attempts[-1]["ms"] += stream_ms
                if masker:
                    masker.clear()
                total = _ms(t0)
                self._log(**log_base, attempts=attempts, status=status, error=error,
                          response_masked=self._log_mask("".join(collected), LOG_MIN_SCORE),
                          prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                          latency_total_ms=total, latency_gateway_ms=total - upstream_ms)

        headers = {**headers, "Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
        return GatewayResponse(200, headers, stream=events())

    # ------------------------------------------------------------------ embeddings

    def embeddings(self, app: AppConfig, user: str | None, body: dict, *,
                   traceparent: str | None = None) -> GatewayResponse:
        start_ns = time.time_ns()
        t0 = time.perf_counter()
        request_id = f"vgw-{uuid.uuid4().hex[:20]}"
        model = body.get("model")
        if "input" not in body:
            return GatewayResponse(400, body=error_body("'input' is required", "invalid_request_error"))
        problem = self._check_model(app, model, "embeddings")
        if problem:
            return problem
        policy = self.policies.get()
        ap = policy.for_app(app.name)
        body = copy.deepcopy(body)
        slots = _embedding_slots(body)
        try:
            entities_per_slot, found = self._scan(slots, ap.min_confidence)
        except ExtensionError:
            return GatewayResponse(
                503, body=error_body("request failed in extension", "extension_error", "recognizer_error")
            )
        decision = policy.evaluate(app.name, found, model, self.config.model_locations, "embeddings")
        log_base = dict(
            id=request_id, ts=iso(utc_now()), app=app.name, key_id=app.attributes.get("key_id"),
            user_id=user, endpoint="embeddings",
            requested_model=model, routed_model=decision.target_model, location=decision.location,
            decision=decision.action, reasons=decision.reasons, entities=dict(found), stream=0,
            request_masked=self._log_mask("\n".join(slots.texts()), LOG_MIN_SCORE), policy_version=policy.version,
            _start_ns=start_ns, _traceparent=traceparent,
        )
        headers = self._headers(request_id, decision.action, decision.target_model, found)
        if decision.action == BLOCK:
            msg = "request blocked by policy: " + "; ".join(decision.reasons)
            self._log(**log_base, status=403, error=msg, latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0))
            return GatewayResponse(403, headers, error_body(msg, "policy_blocked", "personal_data_blocked"))
        rejection = self._before_request(
            RequestContext(request_id, app, user, "embeddings", model, decision.target_model, decision.location, False),
            log_base, headers, t0,
        )
        if rejection:
            return rejection
        masker = Masker(reserved_text="\n".join(slots.texts()))
        for (container, key), ents in zip(slots.slots, entities_per_slot):
            to_mask = [e for e in ents if e.type in decision.mask_types]
            if to_mask:
                container[key] = masker.mask(container[key], to_mask)
        masker.clear()  # embeddings are vectors; nothing to unmask
        target, result, attempts, error = self._run_models(
            decision.target_model,
            lambda candidate: self.providers[candidate.provider].embeddings(body, candidate.upstream_model),
        )
        up_ms = _upstream_ms(attempts)
        if error:
            self._log(**log_base, attempts=attempts, status=error.status,
                      error=self._log_mask(error.message, LOG_MIN_SCORE),
                      latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0) - up_ms)
            return GatewayResponse(error.status if error.status >= 400 else 502, headers,
                                   error_body(error.message, "upstream_error"))
        log_base["routed_model"] = target.name
        result["model"] = target.name
        self._set_serving_model(headers, target, decision.target_model)
        usage = result.get("usage") or {}
        self._log(**log_base, attempts=attempts, status=200, prompt_tokens=usage.get("prompt_tokens"),
                  latency_total_ms=_ms(t0), latency_gateway_ms=_ms(t0) - up_ms)
        return GatewayResponse(200, headers, result)

    def close(self) -> None:
        try:
            self.storage.close()
        finally:
            try:
                self.telemetry.close()
            finally:
                for _, extension in self._extensions:
                    try:
                        close = getattr(extension, "close", None)
                        if close is not None:
                            close()
                    except Exception:
                        pass


def _upstream_ms(attempts: list[dict]) -> float:
    """Time spent on upstream calls, including retry backoff, so gateway latency stays the gateway's own."""
    return sum(a["ms"] + a.get("backoff_ms", 0) for a in attempts)


def _ms(t_start: float) -> float:
    return (time.perf_counter() - t_start) * 1000


def _sse(obj: dict) -> bytes:
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def _messages_for_log(body: dict) -> str:
    lines = []
    for m in body.get("messages", []):
        text = text_of(m.get("content"))
        if isinstance(m.get("content"), list) and any(
            isinstance(p, dict) and p.get("type") != "text" for p in m["content"]
        ):
            text += " [non-text content omitted]"
        lines.append(f"{m.get('role')}: {text}")
    return "\n".join(lines)
