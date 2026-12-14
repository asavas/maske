"""Opt-in end-to-end checks for Maske in front of external AI gateways."""

from __future__ import annotations

import json
import os
import random
import secrets
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from maske import synthetic
from tests import containers
from tests.helpers import GatewayFixture, OpenAIStub, start_stub, stream_text, valid_tckns_in


IMAGES = {
    "portkey": os.environ.get("MASKE_E2E_IMAGE_PORTKEY", "docker.io/portkeyai/gateway:1.15.2"),
    "litellm": os.environ.get("MASKE_E2E_IMAGE_LITELLM", "docker.io/litellm/litellm:main-stable"),
    "agentgateway": os.environ.get(
        "MASKE_E2E_IMAGE_AGENTGATEWAY", "ghcr.io/agentgateway/agentgateway:v1.8.1"
    ),
    "bifrost": os.environ.get("MASKE_E2E_IMAGE_BIFROST", "docker.io/maximhq/bifrost:latest"),
}
LITELLM_KEY_ENV = "MASKE_E2E_LITELLM_MASTER_KEY"
CONNECTORS = Path(__file__).resolve().parent.parent / "examples" / "connectors"
MASKE_CONFIGS = Path(__file__).resolve().parent.parent / "config" / "examples"
MASK_ALL_POLICY = """
version = "connector-e2e"
[defaults]
external = "mask"
local = "allow"
[notice]
enabled = false
"""


class ConnectorE2ETestMixin:
    connector = ""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if os.environ.get("MASKE_E2E") != "1":
            raise unittest.SkipTest("set MASKE_E2E=1 to run container connector tests")
        try:
            containers.select_runtime()
        except containers.RuntimeUnavailable as exc:
            raise unittest.SkipTest(f"container runtime unavailable: {exc}") from exc

        cls.container_name = None
        cls.fixture = None
        cls.stub = None
        cls.temp = tempfile.TemporaryDirectory(prefix=f"maske-{cls.connector}-")
        try:
            cls.stub, cls.stub_received, upstream_url = start_stub(OpenAIStub)
            cls.upstream_base_url = upstream_url + "/v1"
            cls.gateway_port, cls.fixture = cls._make_fixture()
            cls.model_name = f"{cls.connector}-chat"
            cls._start_container()
        except Exception:
            cls._print_logs()
            cls._cleanup()
            raise

    @classmethod
    def _make_fixture(cls):
        for _ in range(3):
            port = 8787 if cls.connector == "portkey" else containers.free_port()
            maske_config = tomllib.loads((MASKE_CONFIGS / f"{cls.connector}.toml").read_text())
            provider = maske_config["providers"][cls.connector]
            provider["base_url"] = f"http://127.0.0.1:{port}/v1"
            provider.pop("api_key_env", None)
            if cls.connector == "litellm":
                # LiteLLM refuses to start without a master key: use a random one per run.
                cls.master_key = "sk-" + secrets.token_hex(16)
                os.environ[LITELLM_KEY_ENV] = cls.master_key
                provider["api_key_env"] = LITELLM_KEY_ENV
            if cls.connector == "portkey":
                provider["headers"] = {**provider.get("headers", {}),
                                       "x-portkey-custom-host": cls.upstream_base_url}
            fixture = GatewayFixture(
                policy_text=MASK_ALL_POLICY,
                extra_providers=maske_config["providers"],
                extra_models=maske_config["models"],
            )
            if fixture.port != port:
                return port, fixture
            fixture.close()
        raise RuntimeError("could not allocate a distinct connector and Maske listen port")

    @classmethod
    def _start_container(cls):
        gateway_config = CONNECTORS / cls.connector
        port = cls.gateway_port
        mounts = []
        args = []
        env = {}

        if cls.connector == "litellm":
            config_path = Path(cls.temp.name) / "config.yaml"
            template = (gateway_config / "config.yaml").read_text()
            config_path.write_text(
                template.replace(
                    "{{UPSTREAM_BASE_URL}}", cls.upstream_base_url
                )
            )
            mounts = [(str(config_path), "/app/config.yaml")]
            env = {"LITELLM_MASTER_KEY": cls.master_key}
            args = ["--config", "/app/config.yaml", "--port", str(port)]
        elif cls.connector == "agentgateway":
            config_path = Path(cls.temp.name) / "config.yaml"
            template = (gateway_config / "config.yaml").read_text()
            config_path.write_text(
                template.replace("port: 3000", f"port: {port}").replace(
                    "{{UPSTREAM_BASE_URL}}", cls.upstream_base_url
                )
            )
            mounts = [(str(config_path), "/tmp/agentgateway-config.yaml")]
            args = ["-f", "/tmp/agentgateway-config.yaml"]
        elif cls.connector == "bifrost":
            config_path = Path(cls.temp.name) / "config.json"
            template = (gateway_config / "config.json").read_text()
            config_path.write_text(template.replace("{{UPSTREAM_BASE_URL}}", cls.upstream_base_url))
            mounts = [(str(config_path), "/app/data/config.json")]
            # The image entrypoint loops forever on unknown arguments; pass the listen address via its env vars.
            env = {"APP_PORT": str(port), "APP_HOST": "127.0.0.1"}
        elif cls.connector == "portkey":
            pass  # no config file: routing comes from the x-portkey-* headers Maske sends; listens on 8787
        else:
            raise ValueError(f"unknown connector {cls.connector!r}")

        cls.container_name = containers.run(IMAGES[cls.connector], args, mounts, env)
        try:
            containers.wait_ready("127.0.0.1", port, timeout=90)
        except Exception:
            cls._print_logs()
            raise

    @classmethod
    def _print_logs(cls):
        if not cls.container_name:
            return
        try:
            print(f"\n{cls.connector} container logs:\n{containers.logs(cls.container_name)}", file=sys.stderr)
        except Exception as exc:
            print(f"\nUnable to read {cls.connector} container logs: {exc}", file=sys.stderr)

    @classmethod
    def _cleanup(cls):
        try:
            if cls.container_name:
                containers.stop(cls.container_name)
        finally:
            if cls.fixture:
                cls.fixture.close()
            if cls.stub:
                cls.stub.shutdown()
                cls.stub.server_close()
            if getattr(cls, "temp", None):
                cls.temp.cleanup()
            os.environ.pop(LITELLM_KEY_ENV, None)

    @classmethod
    def tearDownClass(cls):
        try:
            cls._cleanup()
        finally:
            super().tearDownClass()

    def test_masking_and_response_restoration_with_and_without_streaming(self):
        try:
            tckn = synthetic.tckn(random.Random(921))
            text = f"Kimlik numaram {tckn}; lütfen tekrar et."
            expected = "Echo: " + text

            status, _, response = self.fixture.chat(text, model=self.model_name)
            self.assertEqual(status, 200)
            self.assertEqual(response["choices"][0]["message"]["content"], expected)
            first_count = len(self.stub_received)
            self.assertGreater(first_count, 0, "the fake upstream did not receive the non-streaming request")

            status, _, response = self.fixture.chat(text, model=self.model_name, stream=True)
            self.assertEqual(status, 200)
            self.assertEqual(stream_text(response), expected)
            self.assertGreater(
                len(self.stub_received),
                first_count,
                "the fake upstream did not receive the streaming request",
            )

            received_bodies = "\n".join(
                json.dumps(record["body"], ensure_ascii=False) for record in self.stub_received
            )
            self.assertEqual(valid_tckns_in(received_bodies), [])
        except Exception:
            self._print_logs()
            raise


class PortkeyConnectorE2ETest(ConnectorE2ETestMixin, unittest.TestCase):
    connector = "portkey"


class LiteLLMConnectorE2ETest(ConnectorE2ETestMixin, unittest.TestCase):
    connector = "litellm"


class AgentgatewayConnectorE2ETest(ConnectorE2ETestMixin, unittest.TestCase):
    connector = "agentgateway"


class BifrostConnectorE2ETest(ConnectorE2ETestMixin, unittest.TestCase):
    connector = "bifrost"


if __name__ == "__main__":
    unittest.main()
