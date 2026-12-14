import base64
import csv
import io
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from helpers import ADMIN_KEY, APP_KEY, HR_KEY, GatewayFixture, stream_text

TCKN = "10000000146"
IBAN = "TR33 0006 1005 1978 6457 8413 26"


class GatewayHTTPTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gw = GatewayFixture()

    @classmethod
    def tearDownClass(cls):
        cls.gw.close()

    def setUp(self):
        self.gw.openai_received.clear()
        self.gw.mock.received.clear()

    # ---------------------------------------------------------------- identity and models

    def test_missing_or_wrong_key(self):
        status, _, _ = self.gw.chat("merhaba", key=None)
        self.assertEqual(status, 401)
        status, _, _ = self.gw.chat("merhaba", key="wrong")
        self.assertEqual(status, 401)

    def test_unknown_and_disallowed_model(self):
        self.assertEqual(self.gw.chat("merhaba", model="nope")[0], 404)
        self.assertEqual(self.gw.chat("merhaba", model="broken", key=HR_KEY)[0], 403)
        self.assertEqual(self.gw.chat("merhaba", model="local-embed")[0], 400)

    def test_models_list_follows_app(self):
        status, _, data = self.gw.request("GET", "/v1/models", key=HR_KEY)
        self.assertEqual(status, 200)
        self.assertEqual({m["id"] for m in json.loads(data)["data"]}, {"external", "local"})

    def test_bad_json(self):
        conn_status = self.gw.request("POST", "/v1/chat/completions", None)[0]
        self.assertEqual(conn_status, 400)  # empty body -> no messages

    # ---------------------------------------------------------------- routing and masking

    def test_clean_request_goes_external_unchanged(self):
        status, headers, data = self.gw.chat("Bugün hava nasıl?")
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Gateway-Decision"], "allow")
        self.assertEqual(headers["X-Gateway-Model"], "external")
        self.assertEqual(data["choices"][0]["message"]["content"], "Echo: Bugün hava nasıl?")
        sent = self.gw.openai_received[-1]["body"]
        self.assertEqual(sent["model"], "ext-model")
        self.assertEqual(sent["messages"][-1]["content"], "Bugün hava nasıl?")

    def test_iban_is_masked_for_external_and_restored(self):
        text = f"Ödemeyi {IBAN} hesabına yapın, e-posta ali@ornek.com.tr"
        status, headers, data = self.gw.chat(text)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Gateway-Decision"], "mask")
        self.assertEqual(headers["X-Gateway-Entities"], "EMAIL=1,IBAN=1")
        sent = self.gw.openai_received[-1]["body"]
        self.assertEqual(sent["messages"][0]["role"], "system")  # placeholder hint
        self.assertEqual(sent["messages"][-1]["content"], "Ödemeyi <IBAN_1> hesabına yapın, e-posta <EMAIL_1>")
        self.assertEqual(data["choices"][0]["message"]["content"], "Echo: " + text)

    def test_tckn_routes_to_local_model(self):
        text = f"Kimlik numaram {TCKN}"
        status, headers, data = self.gw.chat(text)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Gateway-Decision"], "route_local")
        self.assertEqual(headers["X-Gateway-Model"], "local")
        self.assertEqual(self.gw.openai_received, [])
        self.assertEqual(self.gw.mock.received[-1]["messages"][-1]["content"], text)  # local: allowed as is
        self.assertEqual(data["model"], "local")

    def test_hr_app_blocks_tckn(self):
        status, headers, data = self.gw.chat(f"TC {TCKN}", key=HR_KEY)
        self.assertEqual(status, 403)
        self.assertEqual(headers["X-Gateway-Decision"], "block")
        self.assertEqual(data["error"]["type"], "policy_blocked")
        self.assertEqual(self.gw.openai_received, [])
        self.assertEqual(self.gw.mock.received, [])

    def test_image_is_blocked_for_external(self):
        body = {"model": "external", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Bu ne?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}
        status, _, data = self.gw.request("POST", "/v1/chat/completions", body)
        self.assertEqual(status, 403)
        self.assertIn("UNSCANNED", json.loads(data)["error"]["message"])

    def test_stream_unmasks_split_placeholders(self):
        text = f"IBAN {IBAN} ve telefon 0532 123 45 67"
        status, headers, sse = self.gw.chat(text, stream=True)
        self.assertEqual(status, 200)
        self.assertTrue(sse.rstrip().endswith("data: [DONE]"))
        self.assertEqual(stream_text(sse), "Echo: " + text)
        sent = self.gw.openai_received[-1]["body"]["messages"][-1]["content"]
        self.assertNotIn("0006", sent)

    def test_stream_through_local_mock(self):
        status, _, sse = self.gw.chat(f"TC {TCKN} için durum", stream=True)
        self.assertEqual(status, 200)
        self.assertEqual(stream_text(sse), f"Echo: TC {TCKN} için durum")

    def test_upstream_error_is_reported(self):
        status, _, data = self.gw.chat("merhaba", model="broken")
        self.assertEqual(status, 500)
        self.assertEqual(data["error"]["type"], "upstream_error")

    def test_embeddings_masked_and_routed(self):
        status, headers, data = self.gw.request("POST", "/v1/embeddings",
                                                {"model": "external-embed", "input": [f"IBAN {IBAN}", "temiz"]})
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Gateway-Decision"], "mask")
        self.assertEqual(self.gw.openai_received[-1]["body"]["input"], ["IBAN <IBAN_1>", "temiz"])
        status, headers, _ = self.gw.request("POST", "/v1/embeddings", {"model": "external-embed", "input": f"TC {TCKN}"})
        self.assertEqual((status, headers["X-Gateway-Model"]), (200, "local-embed"))

    # ---------------------------------------------------------------- log, export, dashboard

    def test_log_is_masked_and_exportable(self):
        self.gw.chat(f"Kimlik {TCKN}, IBAN {IBAN}")
        self.gw.chat(f"TC {TCKN}", key=HR_KEY)
        self.gw.storage.flush()
        con = sqlite3.connect(self.gw.config.db_path)
        dump = "\n".join(str(row) for row in con.execute("SELECT * FROM requests"))
        con.close()
        self.assertNotIn(TCKN, dump)
        self.assertNotIn("0006 1005", dump)
        self.assertIn("<TCKN_1>", dump)

        status, headers, data = self.gw.request("GET", "/admin/export.csv", key=ADMIN_KEY)
        self.assertEqual(status, 200)
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        self.assertTrue(any(r["decision"] == "block" and r["app"] == "hr" for r in rows))
        self.assertNotIn(TCKN, data.decode())

    def test_admin_requires_key(self):
        self.assertEqual(self.gw.request("GET", "/admin", key=None)[0], 401)
        self.assertEqual(self.gw.request("GET", "/admin", key=APP_KEY)[0], 401)
        basic = base64.b64encode(f"admin:{ADMIN_KEY}".encode()).decode()
        status, _, data = self.gw.request("GET", "/admin", key=None, headers={"Authorization": f"Basic {basic}"})
        self.assertEqual(status, 200)
        self.assertIn("Gateway paneli", data.decode())

    def test_stats(self):
        self.gw.chat("istatistik için")
        status, _, data = self.gw.request("GET", "/admin/api/stats", key=ADMIN_KEY)
        stats = json.loads(data)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(stats["total"], 1)

    def test_notice_and_widget_are_public(self):
        status, _, data = self.gw.request("GET", "/v1/notice?lang=tr", key=None)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["label"], "AI asistanı")
        status, _, data = self.gw.request("GET", "/widget/", key=None)
        self.assertEqual(status, 200)
        self.assertIn(b"/v1/notice", data)


class PortkeyHeadersTest(unittest.TestCase):
    def setUp(self):
        self.gw = GatewayFixture(
            openai_headers={"x-portkey-provider": "openai"},
            openai_headers_env={"x-portkey-api-key": "PORTKEY_API_KEY"},
        )

    def tearDown(self):
        self.gw.close()

    @staticmethod
    def _headers(record: dict) -> dict[str, str]:
        return {name.lower(): value for name, value in record["headers"].items()}

    def test_headers_reach_chat_stream_and_embeddings(self):
        with patch.dict(os.environ):
            os.environ["PORTKEY_API_KEY"] = "portkey-test-key"
            status, _, _ = self.gw.chat("hello")
            self.assertEqual(status, 200)
            status, _, stream = self.gw.chat("hello", stream=True)
            self.assertEqual(status, 200)
            self.assertTrue(stream.rstrip().endswith("data: [DONE]"))
            status, _, _ = self.gw.request(
                "POST", "/v1/embeddings",
                {"model": "external-embed", "input": "hello"},
            )
            self.assertEqual(status, 200)

            self.assertEqual(len(self.gw.openai_received), 3)
            for record in self.gw.openai_received:
                headers = self._headers(record)
                self.assertEqual(headers["x-portkey-provider"], "openai")
                self.assertEqual(headers["x-portkey-api-key"], "portkey-test-key")

    def test_secret_header_value_is_redacted_from_upstream_errors(self):
        from maske.providers import OpenAICompatibleProvider, UpstreamError
        from maske.config import ProviderConfig
        import urllib.error
        cfg = ProviderConfig(name="p", type="openai_compatible", base_url="http://127.0.0.1:9",
                             headers={"x-portkey-provider": "openai"},
                             headers_env={"x-portkey-api-key": "PORTKEY_API_KEY"})
        provider = OpenAICompatibleProvider(cfg)
        body = io.BytesIO(b"bad key portkey-secret-value for provider openai")
        err = urllib.error.HTTPError("http://x", 401, "Unauthorized", {}, body)
        with patch.dict(os.environ, {"PORTKEY_API_KEY": "portkey-secret-value"}), \
                patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(UpstreamError) as ctx:
                provider.chat({"messages": []}, "m")
        message = str(ctx.exception)
        self.assertNotIn("portkey-secret-value", message)
        self.assertIn("[redacted]", message)
        self.assertIn("provider openai", message)

    def test_missing_environment_value_omits_header(self):
        with patch.dict(os.environ):
            os.environ.pop("PORTKEY_API_KEY", None)
            status, _, _ = self.gw.chat("hello")
            self.assertEqual(status, 200)

        headers = self._headers(self.gw.openai_received[-1])
        self.assertEqual(headers["x-portkey-provider"], "openai")
        self.assertNotIn("x-portkey-api-key", headers)


class NoticeTest(unittest.TestCase):
    def test_notice_on_first_answer_only(self):
        gw = GatewayFixture(policy_text='version = "n"\n[notice]\nenabled = true\nlanguage = "tr"\n')
        try:
            _, headers, data = gw.chat("merhaba")
            self.assertEqual(headers.get("X-Gateway-AI-Notice"), "1")
            self.assertTrue(data["choices"][0]["message"]["content"].startswith("Merhaba, ben bir yapay zekâ"))
            body = {"model": "external", "messages": [{"role": "user", "content": "a"},
                                                      {"role": "assistant", "content": "b"},
                                                      {"role": "user", "content": "c"}]}
            _, headers, data = gw.request("POST", "/v1/chat/completions", body)
            self.assertNotIn("X-Gateway-AI-Notice", headers)
            self.assertEqual(json.loads(data)["choices"][0]["message"]["content"], "Echo: c")
            _, _, sse = gw.chat("merhaba", stream=True)
            self.assertTrue(stream_text(sse).startswith("Merhaba, ben bir yapay zekâ"))
        finally:
            gw.close()


class StoreNothingTest(unittest.TestCase):
    def test_store_content_none(self):
        gw = GatewayFixture(store_content="none")
        try:
            gw.chat("Bu içerik saklanmamalı")
            gw.storage.flush()
            row = gw.storage.rows()[-1]
            self.assertIsNone(row["request_masked"])
            self.assertIsNone(row["response_masked"])
            self.assertEqual(row["decision"], "allow")
        finally:
            gw.close()


try:
    import anthropic  # noqa: F401
    HAVE_ANTHROPIC = True
except ImportError:
    HAVE_ANTHROPIC = False


@unittest.skipUnless(HAVE_ANTHROPIC, "anthropic package not installed")
class AnthropicProviderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gw = GatewayFixture(with_anthropic=True)

    @classmethod
    def tearDownClass(cls):
        cls.gw.close()

    def test_chat_translation_and_masking(self):
        text = f"Ödeme {IBAN} hesabına"
        body = {"model": "claude", "temperature": 0.2, "max_tokens": 500,
                "messages": [{"role": "system", "content": "Kısa yanıt ver."}, {"role": "user", "content": text}]}
        status, headers, data = self.gw.request("POST", "/v1/chat/completions", body)
        self.assertEqual(status, 200, data)
        data = json.loads(data)
        self.assertEqual(data["choices"][0]["message"]["content"], "Echo: " + text)
        self.assertEqual(data["usage"]["prompt_tokens"], 11)
        sent = self.gw.anthropic_received[-1]
        self.assertTrue(sent["path"].startswith("/v1/messages"))
        self.assertEqual(sent["body"]["model"], "claude-opus-5-5")
        self.assertEqual(sent["body"]["max_tokens"], 500)
        self.assertNotIn("temperature", sent["body"])
        self.assertIn("Kısa yanıt ver.", sent["body"]["system"])
        self.assertEqual(sent["body"]["messages"][-1]["content"][0]["text"], "Ödeme <IBAN_1> hesabına")

    def test_stream(self):
        status, _, sse = self.gw.chat(f"Ödeme {IBAN} hesabına", model="claude", stream=True)
        self.assertEqual(status, 200)
        self.assertEqual(stream_text(sse), f"Echo: Ödeme {IBAN} hesabına")
        self.assertIn('"finish_reason": "stop"', sse)


@unittest.skipUnless(HAVE_ANTHROPIC, "anthropic package not installed")
class AnthropicOptionsTest(unittest.TestCase):
    def test_fallbacks_and_effort_are_sent(self):
        gw = GatewayFixture(with_anthropic=True, anthropic_options={"fallbacks": "default", "effort": "low"})
        try:
            status, _, data = gw.chat("merhaba", model="claude")
            self.assertEqual(status, 200, data)
            sent = gw.anthropic_received[-1]
            self.assertEqual(sent["body"]["fallbacks"], "default")
            self.assertEqual(sent["body"]["output_config"], {"effort": "low"})
            beta = {k.lower(): v for k, v in sent["headers"].items()}.get("anthropic-beta", "")
            self.assertIn("server-side-fallback-2026-07-01", beta)
        finally:
            gw.close()


if __name__ == "__main__":
    unittest.main()
