"""OpenTelemetry export configuration.

Telemetry is disabled unless an OTLP endpoint is configured. Supported
environment variables include OTEL_EXPORTER_OTLP_ENDPOINT,
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, OTEL_EXPORTER_OTLP_METRICS_ENDPOINT,
OTEL_EXPORTER_OTLP_HEADERS, OTEL_EXPORTER_OTLP_TRACES_HEADERS,
OTEL_EXPORTER_OTLP_METRICS_HEADERS, OTEL_EXPORTER_OTLP_TIMEOUT,
OTEL_SERVICE_NAME, OTEL_RESOURCE_ATTRIBUTES, OTEL_SDK_DISABLED,
OTEL_TRACES_EXPORTER, OTEL_METRICS_EXPORTER, OTEL_EXPORTER_OTLP_PROTOCOL,
OTEL_BSP_SCHEDULE_DELAY, OTEL_BSP_MAX_EXPORT_BATCH_SIZE,
OTEL_BSP_MAX_QUEUE_SIZE, OTEL_METRIC_EXPORT_INTERVAL, and
MASKE_OTEL_EXPORTER.

Telemetry exports metadata only. Request/response content, error messages,
user identifiers, policy reasons, credentials, and header values are never
copied into spans, metrics, or resource attributes.
"""

from __future__ import annotations

import importlib
import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

from . import __version__

_TRACEPARENT = re.compile(r"^00-([0-9a-fA-F]{32})-([0-9a-fA-F]{16})-([0-9a-fA-F]{2})$")
_BUCKETS = [1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000]
_STOP = object()


class TelemetryConfigError(ValueError):
    """Raised when telemetry configuration cannot be used."""


class Telemetry:
    enabled = False

    def record(self, record: dict) -> None:
        pass

    def close(self, timeout: float = 5.0) -> None:
        pass


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr, flush=True)


def _integer(environ: dict, key: str, default: int, minimum: int = 1) -> int:
    value = environ.get(key)
    if value is None:
        return default
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise TelemetryConfigError(f"{key} must be an integer") from None
    if result < minimum:
        raise TelemetryConfigError(f"{key} must be at least {minimum}")
    return result


def _parse_headers(value: str | None) -> dict[str, str]:
    headers = {}
    if value:
        for item in value.split(","):
            key, separator, header_value = item.partition("=")
            if separator and key:
                headers[key.strip()] = unquote(header_value.strip())
    return headers


def _parse_attributes(value: str | None) -> dict[str, str]:
    attributes = {}
    if value:
        for item in value.split(","):
            key, separator, attr_value = item.partition("=")
            if separator and key.strip():
                attributes[key.strip()] = attr_value.strip()
    return attributes


def _resource(environ: dict, json_exporter: bool) -> dict[str, str]:
    resource = _parse_attributes(environ.get("OTEL_RESOURCE_ATTRIBUTES"))
    resource["service.name"] = environ.get("OTEL_SERVICE_NAME", "maske")
    resource["service.version"] = __version__
    if json_exporter:
        resource["telemetry.sdk.name"] = "maske"
    return resource


def _traceparent(value) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    match = _TRACEPARENT.fullmatch(value)
    if not match:
        return None
    trace_id, parent_id, _flags = match.groups()
    if int(trace_id, 16) == 0 or int(parent_id, 16) == 0:
        return None
    return trace_id.lower(), parent_id.lower()


def _queued_span_count(record: dict) -> int:
    return 1 + len(record.get("attempts") or [])


def _attributes(record: dict) -> dict[str, object]:
    values = {
        "gen_ai.operation.name": record.get("endpoint"),
        "gen_ai.request.model": record.get("requested_model"),
        "gen_ai.response.model": record.get("routed_model"),
        "gen_ai.usage.input_tokens": record.get("prompt_tokens"),
        "gen_ai.usage.output_tokens": record.get("completion_tokens"),
        "http.response.status_code": record.get("status"),
        "maske.request.id": record.get("id"),
        "maske.app": record.get("app"),
        "maske.decision": record.get("decision"),
        "maske.location": record.get("location"),
        "maske.policy.version": record.get("policy_version"),
        "maske.stream": bool(record.get("stream", False)),
        "maske.attempts": len(record.get("attempts") or []),
        "maske.fallback": bool(
            record.get("attempts")
            and record.get("routed_model") != record["attempts"][0].get("model")
        ),
        "maske.latency.gateway_ms": record.get("latency_gateway_ms"),
    }
    attributes = {key: value for key, value in values.items() if value is not None}
    for entity_type, count in (record.get("entities") or {}).items():
        try:
            attributes[f"maske.entities.{entity_type}"] = int(count)
        except (TypeError, ValueError):
            continue
    return attributes


def _span_records(record: dict) -> list[dict]:
    endpoint = record.get("endpoint") or "request"
    requested_model = record.get("requested_model") or "unknown"
    start = int(record.get("_start_ns") or time.time_ns())
    end = int(record.get("_end_ns") or time.time_ns())
    parent = _traceparent(record.get("_traceparent"))
    trace_id = parent[0] if parent else secrets.token_hex(16)
    server_id = secrets.token_hex(8)
    server_attributes = _attributes(record)
    status = int(record.get("status") or 0)
    server_status = {"code": 2, "message": ""} if status >= 500 else {"code": 0}
    if status >= 500:
        server_attributes["error.type"] = str(status)
    spans = [{
        "traceId": trace_id,
        "spanId": server_id,
        **({"parentSpanId": parent[1]} if parent else {}),
        "name": f"{endpoint} {requested_model}",
        "kind": 2,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(max(end, start)),
        "attributes": _json_attributes(server_attributes),
        "status": server_status,
    }]
    for index, attempt in enumerate(record.get("attempts") or []):
        attempt_start = int(attempt.get("_start_ns") or start)
        try:
            duration_ns = max(0, int(float(attempt.get("ms") or 0) * 1_000_000))
        except (TypeError, ValueError, OverflowError):
            duration_ns = 0
        attempt_status = int(attempt.get("status") or 0)
        attempt_attributes = {
            "gen_ai.request.model": attempt.get("model"),
            "http.response.status_code": attempt.get("status"),
            "maske.attempt": index,
        }
        if attempt.get("backoff_ms") is not None:
            attempt_attributes["maske.backoff_ms"] = attempt["backoff_ms"]
        attempt_attributes = {key: value for key, value in attempt_attributes.items() if value is not None}
        attempt_span_status = {"code": 2, "message": ""} if attempt_status != 200 else {"code": 0}
        if attempt_status != 200:
            attempt_attributes["error.type"] = str(attempt_status)
        spans.append({
            "traceId": trace_id,
            "spanId": secrets.token_hex(8),
            "parentSpanId": server_id,
            "name": f"{endpoint} {attempt.get('model') or 'unknown'}",
            "kind": 3,
            "startTimeUnixNano": str(attempt_start),
            "endTimeUnixNano": str(attempt_start + duration_ns),
            "attributes": _json_attributes(attempt_attributes),
            "status": attempt_span_status,
        })
    return spans


def _json_value(value):
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": str(value)}


def _json_attributes(attributes: dict) -> list[dict]:
    return [{"key": key, "value": _json_value(value)} for key, value in attributes.items()]


def _attribute_json(attributes: dict) -> list[dict]:
    return _json_attributes(attributes)


def _metric_attributes(attributes: dict) -> tuple:
    return tuple(sorted(attributes.items()))


def _display_endpoint(endpoint: str) -> str:
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname
        port = f":{parsed.port}" if parsed.port is not None else ""
    except ValueError:
        return "configured OTLP endpoint"
    if not parsed.scheme or not host:
        return "configured OTLP endpoint"
    if ":" in host:
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}{port}"


class JsonTelemetry(Telemetry):
    enabled = True

    def __init__(
        self,
        environ: dict,
        traces_endpoint: str | None,
        metrics_endpoint: str | None,
    ):
        self.traces_endpoint = traces_endpoint
        self.metrics_endpoint = metrics_endpoint
        self.protocol = "http/json"
        self.headers = _parse_headers(environ.get("OTEL_EXPORTER_OTLP_HEADERS"))
        self.trace_headers = {**self.headers, **_parse_headers(environ.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS"))}
        self.metric_headers = {**self.headers, **_parse_headers(environ.get("OTEL_EXPORTER_OTLP_METRICS_HEADERS"))}
        self.timeout = _integer(environ, "OTEL_EXPORTER_OTLP_TIMEOUT", 10000) / 1000
        self.schedule_delay = _integer(environ, "OTEL_BSP_SCHEDULE_DELAY", 5000) / 1000
        self.batch_size = _integer(environ, "OTEL_BSP_MAX_EXPORT_BATCH_SIZE", 512)
        self.queue_size = _integer(environ, "OTEL_BSP_MAX_QUEUE_SIZE", 2048)
        self.metric_interval = _integer(environ, "OTEL_METRIC_EXPORT_INTERVAL", 60000) / 1000
        self.resource = _resource(environ, json_exporter=True)
        self.start_time_ns = time.time_ns()
        self._queue: queue.Queue = queue.Queue(maxsize=self.queue_size)
        self._closing = threading.Event()
        self._close_lock = threading.Lock()
        self._lock = threading.Lock()
        self._queued_spans = 0
        self._failed_endpoints = set()
        self._processing_failed = False
        self.dropped_spans = 0
        self._metrics = {
            "maske.requests": {},
            "maske.entities.detected": {},
            "maske.tokens": {},
            "maske.request.duration": {},
            "maske.gateway.duration": {},
        }
        self._thread = threading.Thread(target=self._run, name="maske-otel-json", daemon=True)
        self._thread.start()

    @property
    def destination(self) -> str:
        endpoints = [url for url in (self.traces_endpoint, self.metrics_endpoint) if url]
        return ", ".join(dict.fromkeys(_display_endpoint(url) for url in endpoints))

    def record(self, record: dict) -> None:
        span_count = _queued_span_count(record)
        with self._lock:
            if self._closing.is_set():
                return
            if self._queued_spans + span_count > self.queue_size:
                self.dropped_spans += span_count
                return
            try:
                self._queue.put_nowait(record)
            except queue.Full:
                self.dropped_spans += span_count
                return
            self._queued_spans += span_count

    def close(self, timeout: float = 5.0) -> None:
        with self._close_lock:
            if not self._closing.is_set():
                deadline = time.monotonic() + max(0.0, timeout)
                with self._lock:
                    self._closing.set()
                    try:
                        self._queue.put(_STOP, timeout=max(0.0, timeout))
                    except queue.Full:
                        pass
            else:
                deadline = time.monotonic() + max(0.0, timeout)
            self._thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _record_metrics(self, record: dict) -> None:
        app = record.get("app")
        endpoint = record.get("endpoint")
        decision = record.get("decision")
        model = record.get("routed_model")
        status = record.get("status")
        with self._lock:
            self._add_sum("maske.requests", 1, {
                "endpoint": endpoint, "app": app, "decision": decision,
                "model": model, "http.response.status_code": status,
            })
            for entity_type, count in (record.get("entities") or {}).items():
                self._add_sum("maske.entities.detected", count, {"entity.type": entity_type, "app": app})
            for token_type, key in (("input", "prompt_tokens"), ("output", "completion_tokens")):
                count = record.get(key)
                if count is not None and model is not None:
                    self._add_sum("maske.tokens", count, {"model": model, "token.type": token_type})
            self._add_histogram("maske.request.duration", record.get("latency_total_ms"),
                                {"endpoint": endpoint, "decision": decision})
            self._add_histogram("maske.gateway.duration", record.get("latency_gateway_ms"),
                                {"endpoint": endpoint})

    def _add_sum(self, name: str, value, attributes: dict) -> None:
        if value is None:
            return
        try:
            amount = int(value)
        except (TypeError, ValueError, OverflowError):
            return
        key = _metric_attributes({k: v for k, v in attributes.items() if v is not None})
        series = self._metrics[name].setdefault(key, {"attributes": dict(key), "value": 0})
        series["value"] += amount

    def _add_histogram(self, name: str, value, attributes: dict) -> None:
        if value is None:
            return
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return
        if number < 0:
            return
        key = _metric_attributes({k: v for k, v in attributes.items() if v is not None})
        series = self._metrics[name].setdefault(key, {
            "attributes": dict(key), "count": 0, "sum": 0.0,
            "bucket_counts": [0] * (len(_BUCKETS) + 1),
        })
        series["count"] += 1
        series["sum"] += number
        index = next((i for i, bound in enumerate(_BUCKETS) if number <= bound), len(_BUCKETS))
        series["bucket_counts"][index] += 1

    def _run(self) -> None:
        spans = []
        next_span_export = time.monotonic() + self.schedule_delay
        next_metric_export = time.monotonic() + self.metric_interval
        while True:
            now = time.monotonic()
            timeout = max(0.0, min(next_span_export, next_metric_export) - now)
            try:
                record = self._queue.get(timeout=timeout)
            except queue.Empty:
                record = None
            if record is _STOP:
                self._queue.task_done()
                self._export_spans(spans)
                self._export_metrics()
                return
            if record is not None:
                with self._lock:
                    self._queued_spans -= _queued_span_count(record)
                try:
                    spans.extend(_span_records(record))
                    self._record_metrics(record)
                except Exception as exc:
                    self._warn_failure(exc)
                finally:
                    self._queue.task_done()
            if len(spans) >= self.batch_size or time.monotonic() >= next_span_export:
                self._export_spans(spans)
                spans = []
                next_span_export = time.monotonic() + self.schedule_delay
            now = time.monotonic()
            if now >= next_metric_export:
                self._export_metrics()
                next_metric_export = time.monotonic() + self.metric_interval
            if self._closing.is_set() and self._queue.empty():
                self._export_spans(spans)
                self._export_metrics()
                return

    def _export_spans(self, spans: list[dict]) -> None:
        if not spans or not self.traces_endpoint:
            return
        for offset in range(0, len(spans), self.batch_size):
            payload = {
                "resourceSpans": [{
                    "resource": {"attributes": _json_attributes(self.resource)},
                    "scopeSpans": [{
                        "scope": {"name": "maske", "version": __version__},
                        "spans": spans[offset:offset + self.batch_size],
                    }],
                }],
            }
            self._send(self.traces_endpoint, self.trace_headers, payload)

    def _export_metrics(self) -> None:
        if not self.metrics_endpoint:
            return
        with self._lock:
            metrics = []
            now_ns = str(time.time_ns())
            for name in ("maske.requests", "maske.entities.detected", "maske.tokens"):
                points = [{
                    "attributes": _attribute_json(series["attributes"]),
                    "startTimeUnixNano": str(self.start_time_ns),
                    "timeUnixNano": now_ns,
                    "asInt": str(series["value"]),
                } for series in self._metrics[name].values()]
                if points:
                    metrics.append({
                        "name": name,
                        "sum": {
                            "dataPoints": points,
                            "aggregationTemporality": 2,
                            "isMonotonic": True,
                        },
                    })
            for name in ("maske.request.duration", "maske.gateway.duration"):
                points = [{
                    "attributes": _attribute_json(series["attributes"]),
                    "startTimeUnixNano": str(self.start_time_ns),
                    "timeUnixNano": now_ns,
                    "count": str(series["count"]),
                    "sum": series["sum"],
                    "bucketCounts": [str(count) for count in series["bucket_counts"]],
                    "explicitBounds": _BUCKETS,
                } for series in self._metrics[name].values()]
                if points:
                    metrics.append({
                        "name": name,
                        "unit": "ms",
                        "histogram": {"dataPoints": points, "aggregationTemporality": 2},
                    })
        if not metrics:
            return
        payload = {
            "resourceMetrics": [{
                "resource": {"attributes": _json_attributes(self.resource)},
                "scopeMetrics": [{
                    "scope": {"name": "maske", "version": __version__},
                    "metrics": metrics,
                }],
            }],
        }
        self._send(self.metrics_endpoint, self.metric_headers, payload)

    def _send(self, endpoint: str, headers: dict, payload: dict) -> None:
        try:
            request = Request(endpoint, json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                              {**headers, "Content-Type": "application/json"}, method="POST")
            with urlopen(request, timeout=self.timeout):
                pass
        except Exception as exc:
            if endpoint not in self._failed_endpoints:
                _warn(f"OpenTelemetry export failed ({type(exc).__name__}); dropping data")
                self._failed_endpoints.add(endpoint)
        else:
            self._failed_endpoints.discard(endpoint)

    def _warn_failure(self, exc: Exception) -> None:
        if not self._processing_failed:
            _warn(f"OpenTelemetry export failed ({type(exc).__name__}); dropping data")
            self._processing_failed = True


class SdkTelemetry(Telemetry):
    enabled = True

    def __init__(
        self,
        environ: dict,
        traces_endpoint: str | None,
        metrics_endpoint: str | None,
        tracer_provider=None,
        meter_provider=None,
    ):
        protocol = environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf").lower()
        if protocol not in ("http/protobuf", "grpc"):
            raise TelemetryConfigError(
                "the OpenTelemetry SDK supports OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf or grpc"
            )
        try:
            resources = importlib.import_module("opentelemetry.sdk.resources")
            traces_api = importlib.import_module("opentelemetry.trace")
            trace_sdk = importlib.import_module("opentelemetry.sdk.trace")
            trace_export = importlib.import_module("opentelemetry.sdk.trace.export")
            metrics_sdk = importlib.import_module("opentelemetry.sdk.metrics")
            metrics_export = importlib.import_module("opentelemetry.sdk.metrics.export")
            metrics_view = importlib.import_module("opentelemetry.sdk.metrics.view")
            context_api = importlib.import_module("opentelemetry.context")
            propagation = importlib.import_module("opentelemetry.propagate")
            trace_propagation = importlib.import_module("opentelemetry.trace.propagation.tracecontext")
        except ImportError:
            raise TelemetryConfigError(
                "MASKE_OTEL_EXPORTER=sdk requires opentelemetry-sdk and "
                "opentelemetry-exporter-otlp-proto-http"
            ) from None

        resource_attributes = _parse_attributes(environ.get("OTEL_RESOURCE_ATTRIBUTES"))
        resource_attributes.update({
            "service.name": environ.get("OTEL_SERVICE_NAME", "maske"),
            "service.version": __version__,
        })
        resource = resources.Resource.create(resource_attributes)
        self._trace_api = traces_api
        self._context_api = context_api
        self._propagator = trace_propagation.TraceContextTextMapPropagator()
        self._tracer_provider = tracer_provider
        self._meter_provider = meter_provider
        if self._tracer_provider is None:
            self._tracer_provider = trace_sdk.TracerProvider(resource=resource)
            if traces_endpoint:
                try:
                    if protocol == "grpc":
                        exporter_module = importlib.import_module("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
                        exporter = exporter_module.OTLPSpanExporter()
                    else:
                        exporter_module = importlib.import_module("opentelemetry.exporter.otlp.proto.http.trace_exporter")
                        exporter = exporter_module.OTLPSpanExporter()
                except ImportError:
                    requirement = ("opentelemetry-exporter-otlp-proto-grpc" if protocol == "grpc"
                                   else "opentelemetry-exporter-otlp-proto-http")
                    raise TelemetryConfigError(f"OTLP SDK export requires {requirement}") from None
                self._tracer_provider.add_span_processor(trace_export.BatchSpanProcessor(exporter))
        if self._meter_provider is None:
            readers = []
            views = [
                metrics_view.View(instrument_name="maske.request.duration",
                                  aggregation=metrics_view.ExplicitBucketHistogramAggregation(_BUCKETS)),
                metrics_view.View(instrument_name="maske.gateway.duration",
                                  aggregation=metrics_view.ExplicitBucketHistogramAggregation(_BUCKETS)),
            ]
            if metrics_endpoint:
                try:
                    if protocol == "grpc":
                        exporter_module = importlib.import_module("opentelemetry.exporter.otlp.proto.grpc.metric_exporter")
                        exporter = exporter_module.OTLPMetricExporter()
                    else:
                        exporter_module = importlib.import_module("opentelemetry.exporter.otlp.proto.http.metric_exporter")
                        exporter = exporter_module.OTLPMetricExporter()
                except ImportError:
                    requirement = ("opentelemetry-exporter-otlp-proto-grpc" if protocol == "grpc"
                                   else "opentelemetry-exporter-otlp-proto-http")
                    raise TelemetryConfigError(f"OTLP SDK export requires {requirement}") from None
                reader = metrics_export.PeriodicExportingMetricReader(
                    exporter,
                    export_interval_millis=_integer(environ, "OTEL_METRIC_EXPORT_INTERVAL", 60000),
                    export_timeout_millis=_integer(environ, "OTEL_EXPORTER_OTLP_TIMEOUT", 10000),
                )
                readers.append(reader)
            self._meter_provider = metrics_sdk.MeterProvider(resource=resource, metric_readers=readers, views=views)

        self._tracer = self._tracer_provider.get_tracer("maske", __version__)
        meter = self._meter_provider.get_meter("maske", __version__)
        self._requests = meter.create_counter("maske.requests")
        self._entities = meter.create_counter("maske.entities.detected")
        self._tokens = meter.create_counter("maske.tokens")
        self._request_duration = meter.create_histogram("maske.request.duration", unit="ms")
        self._gateway_duration = meter.create_histogram("maske.gateway.duration", unit="ms")
        self._queue = queue.Queue(maxsize=_integer(environ, "OTEL_BSP_MAX_QUEUE_SIZE", 2048))
        self._batch_size = _integer(environ, "OTEL_BSP_MAX_EXPORT_BATCH_SIZE", 512)
        self.dropped_spans = 0
        self._closing = threading.Event()
        self._close_lock = threading.Lock()
        self._shutdown = False
        self._queue_lock = threading.Lock()
        self._queued_spans = 0
        self._thread = threading.Thread(target=self._run, name="maske-otel-sdk", daemon=True)
        self._thread.start()
        self.traces_endpoint = traces_endpoint
        self.metrics_endpoint = metrics_endpoint
        self.protocol = protocol

    @property
    def destination(self) -> str:
        endpoints = [url for url in (self.traces_endpoint, self.metrics_endpoint) if url]
        return ", ".join(dict.fromkeys(_display_endpoint(url) for url in endpoints))

    def record(self, record: dict) -> None:
        span_count = _queued_span_count(record)
        with self._queue_lock:
            if self._closing.is_set():
                return
            if self._queued_spans + span_count > self._queue.maxsize:
                self.dropped_spans += span_count
                return
            try:
                self._queue.put_nowait(record)
            except queue.Full:
                self.dropped_spans += span_count
                return
            self._queued_spans += span_count

    def close(self, timeout: float = 5.0) -> None:
        with self._close_lock:
            if self._shutdown:
                return
            with self._queue_lock:
                self._closing.set()
            self._thread.join(timeout=max(0.0, timeout))
            for provider in (self._tracer_provider, self._meter_provider):
                try:
                    provider.force_flush(timeout_millis=max(1, int(timeout * 1000)))
                    provider.shutdown()
                except Exception as exc:
                    _warn(f"OpenTelemetry shutdown failed ({type(exc).__name__})")
            self._shutdown = True

    def _run(self) -> None:
        records_since_flush = 0
        while True:
            try:
                record = self._queue.get(timeout=0.1)
            except queue.Empty:
                record = None
            if record is not None:
                with self._queue_lock:
                    self._queued_spans -= _queued_span_count(record)
                try:
                    self._record(record)
                except Exception as exc:
                    _warn(f"OpenTelemetry recording failed ({type(exc).__name__})")
                finally:
                    self._queue.task_done()
                records_since_flush += 1
            if records_since_flush >= self._batch_size:
                try:
                    self._tracer_provider.force_flush()
                except Exception as exc:
                    _warn(f"OpenTelemetry export failed ({type(exc).__name__}); dropping data")
                records_since_flush = 0
            if self._closing.is_set() and self._queue.empty():
                return

    def _record(self, record: dict) -> None:
        parent_context = self._context_api.Context()
        parent = _traceparent(record.get("_traceparent"))
        if parent:
            parent_context = self._propagator.extract({"traceparent": record["_traceparent"]})
        start = int(record.get("_start_ns") or time.time_ns())
        end = int(record.get("_end_ns") or time.time_ns())
        attrs = _attributes(record)
        status_code = int(record.get("status") or 0)
        if status_code >= 500:
            attrs["error.type"] = str(status_code)
        server_span = self._tracer.start_span(
            f"{record.get('endpoint') or 'request'} {record.get('requested_model') or 'unknown'}",
            context=parent_context,
            kind=self._trace_api.SpanKind.SERVER,
            start_time=start,
            attributes=attrs,
        )
        if status_code >= 500:
            server_span.set_status(self._trace_api.Status(self._trace_api.StatusCode.ERROR))
        server_span.end(end_time=max(start, end))
        child_context = self._trace_api.set_span_in_context(server_span, parent_context)
        endpoint = record.get("endpoint") or "request"
        for index, attempt in enumerate(record.get("attempts") or []):
            attempt_attrs = {
                "gen_ai.request.model": attempt.get("model"),
                "http.response.status_code": attempt.get("status"),
                "maske.attempt": index,
            }
            if attempt.get("backoff_ms") is not None:
                attempt_attrs["maske.backoff_ms"] = attempt["backoff_ms"]
            attempt_attrs = {key: value for key, value in attempt_attrs.items() if value is not None}
            attempt_status = int(attempt.get("status") or 0)
            if attempt_status != 200:
                attempt_attrs["error.type"] = str(attempt_status)
            attempt_start = int(attempt.get("_start_ns") or start)
            try:
                attempt_end = attempt_start + max(0, int(float(attempt.get("ms") or 0) * 1_000_000))
            except (TypeError, ValueError, OverflowError):
                attempt_end = attempt_start
            span = self._tracer.start_span(
                f"{endpoint} {attempt.get('model') or 'unknown'}",
                context=child_context,
                kind=self._trace_api.SpanKind.CLIENT,
                start_time=attempt_start,
                attributes=attempt_attrs,
            )
            if attempt_status != 200:
                span.set_status(self._trace_api.Status(self._trace_api.StatusCode.ERROR))
            span.end(end_time=attempt_end)
        app = record.get("app")
        model = record.get("routed_model")
        endpoint_attrs = {"endpoint": record.get("endpoint")}
        request_attrs = {
            "endpoint": record.get("endpoint"), "app": app, "decision": record.get("decision"),
            "model": model, "http.response.status_code": record.get("status"),
        }
        self._requests.add(1, {key: value for key, value in request_attrs.items() if value is not None})
        for entity_type, count in (record.get("entities") or {}).items():
            self._entities.add(int(count), {"entity.type": entity_type, "app": app})
        for token_type, key in (("input", "prompt_tokens"), ("output", "completion_tokens")):
            count = record.get(key)
            if count is not None and model is not None:
                self._tokens.add(int(count), {"model": model, "token.type": token_type})
        if record.get("latency_total_ms") is not None:
            self._request_duration.record(float(record["latency_total_ms"]), {
                key: value for key, value in {"endpoint": record.get("endpoint"),
                                              "decision": record.get("decision")}.items()
                if value is not None
            })
        if record.get("latency_gateway_ms") is not None:
            self._gateway_duration.record(float(record["latency_gateway_ms"]), {
                key: value for key, value in endpoint_attrs.items() if value is not None
            })


def _sdk_available() -> bool:
    try:
        importlib.import_module("opentelemetry.sdk")
        return True
    except ImportError:
        return False


def open_telemetry(environ=os.environ) -> Telemetry:
    if environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
        return Telemetry()
    base = environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    traces_endpoint = environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    metrics_endpoint = environ.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")
    if traces_endpoint is None and base:
        traces_endpoint = base.rstrip("/") + "/v1/traces"
    if metrics_endpoint is None and base:
        metrics_endpoint = base.rstrip("/") + "/v1/metrics"
    if environ.get("OTEL_TRACES_EXPORTER", "").lower() == "none":
        traces_endpoint = None
    if environ.get("OTEL_METRICS_EXPORTER", "").lower() == "none":
        metrics_endpoint = None
    if not traces_endpoint and not metrics_endpoint:
        return Telemetry()

    selection = environ.get("MASKE_OTEL_EXPORTER", "auto").lower()
    if selection not in ("auto", "json", "sdk"):
        raise TelemetryConfigError("MASKE_OTEL_EXPORTER must be auto, json, or sdk")
    if selection == "auto":
        selection = "sdk" if _sdk_available() else "json"
    protocol = environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "").lower()
    if selection == "json":
        if protocol == "grpc":
            _warn("OTLP protocol grpc cannot be used by the JSON exporter; telemetry disabled")
            return Telemetry()
        if protocol == "http/protobuf":
            _warn("JSON telemetry exporter uses http/json; the Collector must accept JSON")
        return JsonTelemetry(environ, traces_endpoint, metrics_endpoint)
    return SdkTelemetry(environ, traces_endpoint, metrics_endpoint)
