import contextlib
import importlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
import uuid

from helpers import APP_KEY, HR_KEY, GatewayFixture
from maske.config import AppConfig, ConfigError, parse_config
from maske.core import Gateway
from maske.extensions import ExtensionError, Rejection
from maske.storage import SCHEMA, SQLiteStorage


class HookExtension:
    def __init__(self, authenticate=None, before_request=None, after_request=None, close=None):
        self.authenticate_hook = authenticate
        self.before_request_hook = before_request
        self.after_request_hook = after_request
        self.close_hook = close
        self.contexts = []
        self.records = []

    def authenticate(self, token):
        return self.authenticate_hook(token) if self.authenticate_hook else None

    def before_request(self, context):
        self.contexts.append(context)
        return self.before_request_hook(context) if self.before_request_hook else None

    def after_request(self, record):
        self.records.append(record)
        if self.after_request_hook:
            self.after_request_hook(record)

    def close(self):
        if self.close_hook:
            self.close_hook()


def basic_config(extensions=None):
    return parse_config({
        "providers": {"mock": {"type": "mock"}},
        "models": {"model": {"provider": "mock", "location": "local"}},
        "extensions": extensions or {},
    })


class ExtensionConfigTest(unittest.TestCase):
    def test_extensions_parse_in_order_and_separate_options(self):
        config = basic_config({
            "first": {"module": "package.first", "db_path": "/tmp/first.db"},
            "second": {"module": "package.second", "enabled": True},
        })
        self.assertEqual([item.name for item in config.extensions], ["first", "second"])
        self.assertEqual(config.extensions[0].module, "package.first")
        self.assertEqual(config.extensions[0].options, {"db_path": "/tmp/first.db"})
        self.assertEqual(config.extensions[1].options, {"enabled": True})

    def test_extensions_default_empty_and_require_string_module(self):
        self.assertEqual(basic_config().extensions, [])
        for value in (None, 42):
            with self.subTest(value=value), self.assertRaisesRegex(
                ConfigError, r"extensions\.keys\.module"
            ):
                basic_config({"keys": {"module": value}})

    def test_module_loads_factory_with_name_options_and_config(self):
        module_name = f"test_extension_{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as directory:
            module_path = os.path.join(directory, f"{module_name}.py")
            with open(module_path, "w", encoding="utf-8") as module_file:
                module_file.write(
                    "def create_extension(name, options, config):\n"
                    "    return (name, options, config)\n"
                )
            sys.path.insert(0, directory)
            importlib.invalidate_caches()
            config = basic_config({"loaded": {"module": module_name, "option": "value"}})
            storage = _CloseProbe([])
            telemetry = _CloseProbe([])
            try:
                gateway = Gateway(config, object(), storage, {}, telemetry)
                name, options, supplied_config = gateway._extensions[0][1]
                self.assertEqual(name, "loaded")
                self.assertEqual(options, {"option": "value"})
                self.assertIs(supplied_config, config)
                gateway.close()
            finally:
                sys.path.remove(directory)
                sys.modules.pop(module_name, None)

    def test_bad_module_and_missing_factory_close_open_resources(self):
        for module_name, source in (
            (f"missing_{uuid.uuid4().hex}", None),
            (f"no_factory_{uuid.uuid4().hex}", "value = 1\n"),
        ):
            with self.subTest(module=module_name), tempfile.TemporaryDirectory() as directory:
                if source is not None:
                    with open(os.path.join(directory, f"{module_name}.py"), "w", encoding="utf-8") as f:
                        f.write(source)
                sys.path.insert(0, directory)
                importlib.invalidate_caches()
                storage_closed, telemetry_closed = [], []
                try:
                    with self.assertRaises(ExtensionError):
                        Gateway(
                            basic_config({"bad": {"module": module_name}}),
                            object(),
                            _CloseProbe(storage_closed),
                            {},
                            _CloseProbe(telemetry_closed),
                        )
                    self.assertEqual(storage_closed, ["closed"])
                    self.assertEqual(telemetry_closed, ["closed"])
                finally:
                    sys.path.remove(directory)
                    sys.modules.pop(module_name, None)


class ExtensionGatewayTest(unittest.TestCase):
    def make_gateway(self, extension):
        return GatewayFixture(extensions=[extension])

    def test_authentication_extension_then_toml_fallback_and_unknown_key(self):
        extension_app = AppConfig("extension-app", "", ["*"], {"key_id": "key-17"})
        extension = HookExtension(authenticate=lambda token: extension_app if token == "extension-key" else None)
        gateway = self.make_gateway(extension)
        try:
            status, _, _ = gateway.chat("hello", key="extension-key")
            self.assertEqual(status, 200)
            gateway.storage.flush()
            self.assertEqual(extension.records[-1]["app"], "extension-app")
            self.assertEqual(extension.records[-1]["key_id"], "key-17")
            self.assertTrue(all(not key.startswith("_") for key in extension.records[-1]))
            self.assertEqual(gateway.storage.rows()[-1]["key_id"], "key-17")

            self.assertEqual(gateway.chat("hello", key=APP_KEY)[0], 200)
            self.assertEqual(gateway.chat("hello", key="unknown")[0], 401)
        finally:
            gateway.close()

    def test_authentication_exception_fails_closed_with_503(self):
        def fail(_token):
            raise RuntimeError("private exception text")

        gateway = self.make_gateway(HookExtension(authenticate=fail))
        try:
            status, _, body = gateway.chat("hello")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["type"], "extension_error")
            self.assertNotIn("private exception text", str(body))
        finally:
            gateway.close()

    def test_before_request_receives_metadata_only_and_rejection_is_logged(self):
        rejection = Rejection(429, "slow down", "quota", headers={"Retry-After": "9"})
        extension = HookExtension(before_request=lambda _context: rejection)
        gateway = self.make_gateway(extension)
        logged_records = []
        original_log = gateway.storage.log

        def capture(record):
            logged_records.append(record)
            original_log(record)

        gateway.storage.log = capture
        try:
            status, headers, body = gateway.chat("do not expose this text")
            self.assertEqual(status, 429)
            self.assertEqual(headers["Retry-After"], "9")
            self.assertEqual(body["error"], {
                "message": "slow down", "type": "rate_limit_error", "code": "quota",
            })
            context = extension.contexts[0]
            self.assertEqual(context.endpoint, "chat")
            self.assertEqual(context.requested_model, "external")
            self.assertEqual(context.routed_model, "external")
            self.assertEqual(context.location, "external")
            self.assertEqual(context.app.name, "app")
            self.assertIsNone(context.user)
            self.assertTrue(context.request_id.startswith("vgw-"))
            self.assertFalse(context.stream)
            self.assertNotIn("do not expose this text", repr(context))
            self.assertEqual(extension.records[-1]["error"], "rejected by extension HookExtension: quota")
            self.assertNotIn("attempts", extension.records[-1])
            self.assertIs(extension.records[-1], logged_records[-1])
            gateway.storage.flush()
            self.assertIsNone(gateway.storage.rows()[-1]["attempts"])
        finally:
            gateway.close()

    def test_before_request_skips_blocks_and_validation_errors(self):
        extension = HookExtension()
        gateway = self.make_gateway(extension)
        try:
            self.assertEqual(gateway.chat("TC 10000000146", key=HR_KEY)[0], 403)
            self.assertEqual(gateway.chat("hello", model="not-configured")[0], 404)
            self.assertEqual(
                gateway.request("POST", "/v1/chat/completions", {"model": "external", "messages": []})[0],
                400,
            )
            self.assertEqual(extension.contexts, [])
        finally:
            gateway.close()

    def test_before_request_runs_for_streaming_and_embeddings(self):
        extension = HookExtension()
        gateway = self.make_gateway(extension)
        try:
            self.assertEqual(gateway.chat("hello", stream=True)[0], 200)
            status, _, _ = gateway.request(
                "POST", "/v1/embeddings", {"model": "external-embed", "input": "hello"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(
                [(context.endpoint, context.stream) for context in extension.contexts],
                [("chat", True), ("embeddings", False)],
            )
            self.assertEqual([record["endpoint"] for record in extension.records], ["chat", "embeddings"])
        finally:
            gateway.close()

    def test_before_request_exception_returns_logged_503(self):
        def fail(_context):
            raise RuntimeError("private exception text")

        extension = HookExtension(before_request=fail)
        gateway = self.make_gateway(extension)
        try:
            status, _, body = gateway.chat("hello")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["type"], "extension_error")
            self.assertEqual(extension.records[-1]["status"], 503)
            self.assertEqual(extension.records[-1]["error"], "rejected by extension HookExtension: extension_error")
            self.assertNotIn("attempts", extension.records[-1])
        finally:
            gateway.close()

    def test_after_request_warning_is_once_and_does_not_break_responses(self):
        def fail(_record):
            raise RuntimeError("private record content")

        extension = HookExtension(after_request=fail)
        gateway = self.make_gateway(extension)
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(gateway.chat("hello")[0], 200)
                self.assertEqual(gateway.chat("again")[0], 200)
            self.assertEqual(stderr.getvalue().count("warning:"), 1)
            self.assertNotIn("private record content", stderr.getvalue())
        finally:
            gateway.close()

    def test_close_order_is_storage_telemetry_then_extension(self):
        order = []

        class Telemetry:
            def record(self, _record):
                pass

            def close(self):
                order.append("telemetry")

        extension = HookExtension(close=lambda: order.append("extension"))
        gateway = GatewayFixture(extensions=[extension], telemetry=Telemetry())
        original_storage_close = gateway.storage.close
        closed = False

        def close_storage():
            nonlocal closed
            order.append("storage")
            if not closed:
                closed = True
                original_storage_close()

        gateway.storage.close = close_storage
        try:
            gateway.gateway.close()
            self.assertEqual(order, ["storage", "telemetry", "extension"])
        finally:
            gateway.close()

    def test_old_sqlite_schema_gets_key_id_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "old.sqlite3")
            connection = sqlite3.connect(path)
            connection.executescript(SCHEMA.replace("    key_id TEXT,\n", ""))
            connection.close()
            storage = SQLiteStorage(path)
            try:
                columns = {row[1] for row in storage._conn.execute("PRAGMA table_info(requests)")}
                self.assertIn("key_id", columns)
                self.assertIn("attempts", columns)
            finally:
                storage.close()


class _CloseProbe:
    def __init__(self, calls):
        self.calls = calls

    def record(self, _record):
        pass

    def close(self):
        self.calls.append("closed")


if __name__ == "__main__":
    unittest.main()
