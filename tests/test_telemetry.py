import importlib.util
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

if __package__:
    from .helpers import HR_KEY, POLICY, GatewayFixture
else:
    from helpers import HR_KEY, POLICY, GatewayFixture
from maske.telemetry import SdkTelemetry, TelemetryConfigError, open_telemetry

TCKN = "10000000146"
PERSON = "Ayşe Yılmaz"
TRACEPARENT = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"


def _sdk_installed() -> bool:
    try:
        return importlib.util.find_spec("opentelemetry.sdk") is not None
    except ModuleNotFoundError:
        return False


class _ReceiverHandler(BaseHTTPRequestHandler):
    received = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.received.append((self.path, dict(self.headers), raw, json.loads(raw)))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Receiver:
    def __init__(self):
        self.received = []
        handler = type("ReceiverHandler", (_ReceiverHandler,), {"received": self.received})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _spans(receiver):
    return [
        span
        for _, _, _, body in receiver.received
        for resource in body.get("resourceSpans", [])
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]


def _metrics(receiver):
    return [
        metric
        for _, _, _, body in receiver.received
        for resource in body.get("resourceMetrics", [])
        for scope in resource["scopeMetrics"]
        for metric in scope["metrics"]
    ]


def _attribute_map(attributes):
    values = {}
    for item in attributes:
        kind, value = next(iter(item["value"].items()))
        if kind == "intValue":
            value = int(value)
        elif kind == "doubleValue":
            value = float(value)
        values[item["key"]] = value
    return values


class JsonTelemetryTest(unittest.TestCase):
    def setUp(self):
        self.receiver = Receiver()
        self.telemetry = open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "json",
            "OTEL_EXPORTER_OTLP_ENDPOINT": self.receiver.endpoint,
            "OTEL_BSP_SCHEDULE_DELAY": "60000",
            "OTEL_METRIC_EXPORT_INTERVAL": "60000",
            "OTEL_SERVICE_NAME": "test-maske",
            "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=test",
        })
        policy = POLICY.replace('external = "route_local"', 'external = "mask"')
        self.gateway = GatewayFixture(policy_text=policy, telemetry=self.telemetry)

    def tearDown(self):
        self.gateway.close()
        self.receiver.close()

    def _finished_spans(self):
        self.telemetry.close()
        self.assertTrue(self.receiver.received)
        return _spans(self.receiver)

    def test_chat_spans_are_parented_and_metadata_only(self):
        prompt = f"synthetic prompt {TCKN} {PERSON}"
        status, _, _ = self.gateway.chat(prompt, model="local", user="synthetic-user")
        self.assertEqual(status, 200)
        spans = self._finished_spans()
        server = next(span for span in spans if span["kind"] == 2)
        client = next(span for span in spans if span["kind"] == 3)
        attrs = _attribute_map(server["attributes"])
        self.assertEqual(server["name"], "chat local")
        self.assertEqual(client["parentSpanId"], server["spanId"])
        self.assertEqual(client["traceId"], server["traceId"])
        self.assertEqual(attrs["gen_ai.operation.name"], "chat")
        self.assertEqual(attrs["maske.app"], "app")
        self.assertGreater(attrs["maske.entities.TCKN"], 0)
        self.assertEqual(server["kind"], 2)
        self.assertEqual(client["kind"], 3)
        serialized = "\n".join(raw.decode() for _, _, raw, _ in self.receiver.received)
        for sensitive in (TCKN, PERSON, prompt, "synthetic-user"):
            self.assertNotIn(sensitive, serialized)
        resource = self.receiver.received[0][3]["resourceSpans"][0]["resource"]
        self.assertEqual(_attribute_map(resource["attributes"])["service.name"], "test-maske")
        self.assertEqual(_attribute_map(resource["attributes"])["telemetry.sdk.name"], "maske")

    def test_traceparent_is_honoured(self):
        self.gateway.request(
            "POST", "/v1/chat/completions",
            {"model": "external", "messages": [{"role": "user", "content": "hello"}]},
            headers={"traceparent": TRACEPARENT},
        )
        spans = self._finished_spans()
        server = next(span for span in spans if span["kind"] == 2)
        self.assertEqual(server["traceId"], TRACEPARENT.split("-")[1])
        self.assertEqual(server["parentSpanId"], TRACEPARENT.split("-")[2])

    def test_blocked_and_upstream_error_statuses(self):
        self.gateway.chat(f"TC {TCKN}", key=HR_KEY)
        self.gateway.chat("synthetic failure", model="broken")
        spans = self._finished_spans()
        blocked = next(span for span in spans if span["kind"] == 2 and
                       _attribute_map(span["attributes"]).get("maske.decision") == "block")
        failed = next(span for span in spans if span["kind"] == 2 and
                      _attribute_map(span["attributes"]).get("http.response.status_code") == 500)
        self.assertEqual(blocked["status"]["code"], 0)
        self.assertEqual(_attribute_map(blocked["attributes"])["maske.decision"], "block")
        self.assertEqual(failed["status"]["code"], 2)
        self.assertEqual(_attribute_map(failed["attributes"])["error.type"], "500")

    def test_fallback_creates_client_spans_and_marks_fallback(self):
        self.gateway.close()
        self.telemetry = open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "json",
            "OTEL_EXPORTER_OTLP_ENDPOINT": self.receiver.endpoint,
            "OTEL_BSP_SCHEDULE_DELAY": "60000",
            "OTEL_METRIC_EXPORT_INTERVAL": "60000",
        })
        self.gateway = GatewayFixture(
            policy_text=POLICY.replace('external = "route_local"', 'external = "mask"'),
            extra_models={
                "external-2": {"provider": "ext", "upstream_model": "ext-model-2", "location": "external"},
            },
            model_overrides={"external": {"fallbacks": ["external-2"]}},
            telemetry=self.telemetry,
        )
        self.gateway.config.models["external"].upstream_model = "fail"
        self.assertEqual(self.gateway.chat("synthetic retry")[0], 200)
        spans = self._finished_spans()
        server = next(span for span in spans if span["kind"] == 2)
        clients = [span for span in spans if span["kind"] == 3]
        self.assertEqual(len(clients), 2)
        self.assertTrue(_attribute_map(server["attributes"])["maske.fallback"])

    def test_cumulative_metrics_after_two_requests(self):
        self.gateway.chat("clean one")
        self.gateway.chat(f"TC {TCKN}")
        self._finished_spans()
        metrics = {metric["name"]: metric for metric in _metrics(self.receiver)}
        self.assertIn("maske.requests", metrics)
        self.assertIn("maske.entities.detected", metrics)
        self.assertIn("maske.request.duration", metrics)
        request_sum = metrics["maske.requests"]["sum"]
        self.assertEqual(request_sum["aggregationTemporality"], 2)
        self.assertEqual(sum(int(point["asInt"]) for point in request_sum["dataPoints"]), 2)
        duration = metrics["maske.request.duration"]["histogram"]
        self.assertEqual(duration["aggregationTemporality"], 2)
        self.assertEqual(sum(int(point["count"]) for point in duration["dataPoints"]), 2)
        detected = metrics["maske.entities.detected"]["sum"]
        self.assertGreaterEqual(sum(int(point["asInt"]) for point in detected["dataPoints"]), 1)

    def test_otlp_headers_and_signal_endpoint_overrides(self):
        self.gateway.close()
        other = Receiver()
        self.addCleanup(other.close)
        self.telemetry = open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "json",
            "OTEL_EXPORTER_OTLP_ENDPOINT": other.endpoint,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": self.receiver.endpoint + "/custom",
            "OTEL_EXPORTER_OTLP_HEADERS": "authorization=Bearer%20private",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": "x-signal=trace",
            "OTEL_METRIC_EXPORT_INTERVAL": "60000",
        })
        self.gateway = GatewayFixture(telemetry=self.telemetry)
        self.gateway.chat("hello")
        self._finished_spans()
        trace = next(item for item in self.receiver.received if item[0] == "/custom")
        metric = next(item for item in other.received if item[0] == "/v1/metrics")
        trace_headers = {key.lower(): value for key, value in trace[1].items()}
        metric_headers = {key.lower(): value for key, value in metric[1].items()}
        self.assertEqual(trace_headers["authorization"], "Bearer private")
        self.assertEqual(trace_headers["x-signal"], "trace")
        self.assertEqual(metric_headers["authorization"], "Bearer private")
        self.assertNotIn("x-signal", metric_headers)

    def test_off_configuration(self):
        self.assertFalse(open_telemetry(environ={}).enabled)
        self.assertFalse(open_telemetry(environ={
            "OTEL_EXPORTER_OTLP_ENDPOINT": self.receiver.endpoint,
            "OTEL_SDK_DISABLED": "true",
        }).enabled)
        telemetry = open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "json",
            "OTEL_EXPORTER_OTLP_ENDPOINT": self.receiver.endpoint,
            "OTEL_TRACES_EXPORTER": "none",
        })
        self.assertTrue(telemetry.enabled)
        self.assertIsNone(telemetry.traces_endpoint)
        self.assertTrue(telemetry.metrics_endpoint)
        telemetry.close()
        self.assertFalse(open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "json",
            "OTEL_EXPORTER_OTLP_ENDPOINT": self.receiver.endpoint,
            "OTEL_TRACES_EXPORTER": "none",
            "OTEL_METRICS_EXPORTER": "none",
        }).enabled)

    def test_unreachable_endpoint_does_not_affect_request(self):
        self.gateway.close()
        self.telemetry = open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "json",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://127.0.0.1:1/v1/traces",
            "OTEL_BSP_SCHEDULE_DELAY": "1",
        })
        self.gateway = GatewayFixture(telemetry=self.telemetry)
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.gateway.chat("still succeeds")[0], 200)
            self.telemetry.close()
        self.assertIn("warning: OpenTelemetry export failed", str(stderr.write.call_args_list))

    def test_storage_never_receives_internal_telemetry_keys(self):
        self.gateway.chat("private log")
        self.gateway.storage.flush()
        row = self.gateway.storage.rows()[-1]
        self.assertFalse(any(key.startswith("_") for key in row))
        attempts = json.loads(row["attempts"])
        self.assertTrue(all(not key.startswith("_") for attempt in attempts for key in attempt))
        self.assertEqual(set(attempts[0]), {"model", "status", "error", "ms"})


class TelemetryConfigTest(unittest.TestCase):
    def test_sdk_missing_error_is_clear(self):
        env = {
            "MASKE_OTEL_EXPORTER": "sdk",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318",
        }
        import sys
        hidden = {name: None for name in list(sys.modules) if name.split(".")[0] == "opentelemetry"}
        hidden["opentelemetry"] = None
        with patch.dict("sys.modules", hidden):
            with self.assertRaisesRegex(TelemetryConfigError, "requires opentelemetry-sdk"):
                open_telemetry(environ=env)


@unittest.skipUnless(_sdk_installed(), "OpenTelemetry SDK is not installed")
class SdkTelemetryTest(unittest.TestCase):
    def test_injected_providers_receive_parented_metadata_only_spans(self):
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import InMemoryMetricReader
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        try:
            from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        except ImportError:
            from opentelemetry.sdk.trace.export import InMemorySpanExporter

        span_exporter = InMemorySpanExporter()
        tracer_provider = TracerProvider()
        tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
        metric_reader = InMemoryMetricReader()
        meter_provider = MeterProvider(metric_readers=[metric_reader])
        telemetry = SdkTelemetry({}, None, None, tracer_provider, meter_provider)
        telemetry.record({
            "endpoint": "chat", "requested_model": "model", "routed_model": "model", "status": 200,
            "id": "request-id", "app": "app", "decision": "allow", "location": "local",
            "policy_version": "test", "stream": 0, "attempts": [],
            "entities": {"TCKN": 1}, "latency_total_ms": 3.0, "latency_gateway_ms": 1.0,
            "request_masked": TCKN, "response_masked": PERSON, "user_id": PERSON,
            "_start_ns": 10, "_end_ns": 20, "_traceparent": TRACEPARENT,
        })
        telemetry.close()
        spans = span_exporter.get_finished_spans()
        server = next(span for span in spans if span.kind.name == "SERVER")
        self.assertEqual(server.context.trace_id, int(TRACEPARENT.split("-")[1], 16))
        self.assertEqual(server.parent.span_id, int(TRACEPARENT.split("-")[2], 16))
        serialized_attributes = repr([span.attributes for span in spans])
        self.assertNotIn(TCKN, serialized_attributes)
        self.assertNotIn(PERSON, serialized_attributes)
        metrics = metric_reader.get_metrics_data()
        self.assertIsNotNone(metrics)

    def test_open_telemetry_builds_sdk_exporters(self):
        telemetry = open_telemetry(environ={
            "MASKE_OTEL_EXPORTER": "sdk",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1",
            "OTEL_EXPORTER_OTLP_TIMEOUT": "100",
        })
        self.assertIsInstance(telemetry, SdkTelemetry)
        self.assertEqual(telemetry.protocol, "http/protobuf")
        telemetry.close(timeout=0.5)


if __name__ == "__main__":
    unittest.main()
