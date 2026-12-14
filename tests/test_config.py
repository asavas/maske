import copy
import unittest

from maske.config import ConfigError, parse_config


def config_for(provider: dict) -> dict:
    return {"providers": {"test": provider}}


class ProviderHeadersConfigTest(unittest.TestCase):
    def test_headers_are_stored_outside_options(self):
        config = parse_config(config_for({
            "type": "openai_compatible",
            "base_url": "http://127.0.0.1:8000/v1",
            "headers": {"x-portkey-provider": "openai"},
            "headers_env": {"x-portkey-api-key": "PORTKEY_API_KEY"},
        }))

        provider = config.providers["test"]
        self.assertEqual(provider.headers, {"x-portkey-provider": "openai"})
        self.assertEqual(provider.headers_env, {"x-portkey-api-key": "PORTKEY_API_KEY"})
        self.assertNotIn("headers", provider.options)
        self.assertNotIn("headers_env", provider.options)

    def test_rejects_reserved_header(self):
        with self.assertRaises(ConfigError):
            parse_config(config_for({
                "type": "openai_compatible", "base_url": "http://localhost",
                "headers": {"Content-Type": "text/plain"},
            }))

    def test_rejects_crlf_and_nul_values(self):
        for value in ("bad\r\nInjected: value", "bad\nvalue", "bad\0value"):
            with self.subTest(value=repr(value)), self.assertRaises(ConfigError):
                parse_config(config_for({
                    "type": "openai_compatible", "base_url": "http://localhost",
                    "headers": {"x-test": value},
                }))

    def test_rejects_non_string_header_values(self):
        with self.assertRaises(ConfigError):
            parse_config(config_for({
                "type": "openai_compatible", "base_url": "http://localhost",
                "headers": {"x-test": 42},
            }))

    def test_rejects_invalid_header_names(self):
        with self.assertRaises(ConfigError):
            parse_config(config_for({
                "type": "openai_compatible", "base_url": "http://localhost",
                "headers": {"x test": "value"},
            }))

    def test_rejects_headers_on_other_provider_types(self):
        with self.assertRaises(ConfigError):
            parse_config(config_for({"type": "mock", "headers": {"x-test": "value"}}))

    def test_rejects_header_defined_in_both_tables_case_insensitively(self):
        with self.assertRaises(ConfigError):
            parse_config(config_for({
                "type": "openai_compatible", "base_url": "http://localhost",
                "headers": {"X-Portkey-Key": "static"},
                "headers_env": {"x-portkey-key": "PORTKEY_API_KEY"},
            }))

    def test_rejects_non_table_headers(self):
        with self.assertRaises(ConfigError):
            parse_config(config_for({
                "type": "openai_compatible", "base_url": "http://localhost",
                "headers": ["x-test", "value"],
            }))


class ModelFallbackConfigTest(unittest.TestCase):
    def setUp(self):
        self.raw = {
            "providers": {"test": {"type": "mock"}},
            "models": {
                "primary": {"provider": "test", "location": "external"},
                "backup": {"provider": "test", "location": "external"},
            },
        }

    def test_accepts_valid_fallback_and_retry_values(self):
        self.raw["models"]["primary"].update({
            "fallbacks": ["backup"], "retries": 2, "retry_backoff_ms": 0,
        })
        config = parse_config(self.raw)
        self.assertEqual(config.models["primary"].fallbacks, ["backup"])
        self.assertEqual(config.models["primary"].retries, 2)
        self.assertEqual(config.models["primary"].retry_backoff_ms, 0)

    def test_rejects_unknown_self_and_duplicate_fallbacks(self):
        for fallbacks in (["missing"], ["primary"], ["backup", "backup"]):
            with self.subTest(fallbacks=fallbacks):
                raw = copy.deepcopy(self.raw)
                raw["models"]["primary"]["fallbacks"] = fallbacks
                with self.assertRaises(ConfigError):
                    parse_config(raw)

    def test_rejects_fallback_with_different_location_or_kind(self):
        self.raw["models"]["primary"]["fallbacks"] = ["backup"]
        self.raw["models"]["backup"]["location"] = "local"
        with self.assertRaisesRegex(ConfigError, "same location and kind"):
            parse_config(self.raw)

        self.raw["models"]["backup"]["location"] = "external"
        self.raw["models"]["backup"]["kind"] = "embeddings"
        with self.assertRaisesRegex(ConfigError, "same location and kind"):
            parse_config(self.raw)

    def test_rejects_invalid_retry_ranges_and_types(self):
        for key, value in (("retries", -1), ("retries", 6), ("retries", True),
                           ("retry_backoff_ms", -1), ("retry_backoff_ms", 60001),
                           ("retry_backoff_ms", 1.5)):
            with self.subTest(key=key, value=value):
                raw = copy.deepcopy(self.raw)
                raw["models"]["primary"][key] = value
                with self.assertRaises(ConfigError):
                    parse_config(raw)

    def test_fallbacks_must_be_a_string_list(self):
        for fallbacks in ("backup", [1], {"name": "backup"}):
            with self.subTest(fallbacks=fallbacks):
                raw = copy.deepcopy(self.raw)
                raw["models"]["primary"]["fallbacks"] = fallbacks
                with self.assertRaises(ConfigError):
                    parse_config(raw)


class StorageConfigTest(unittest.TestCase):
    def test_sqlite_is_the_default_backend(self):
        config = parse_config({})
        self.assertEqual(config.storage_backend, "sqlite")
        self.assertEqual(config.storage_dsn_env, "MASKE_POSTGRES_DSN")

    def test_accepts_postgres_backend_and_custom_dsn_env_name(self):
        config = parse_config({"storage": {"backend": "postgres", "dsn_env": "DATABASE_DSN"}})
        self.assertEqual(config.storage_backend, "postgres")
        self.assertEqual(config.storage_dsn_env, "DATABASE_DSN")

    def test_rejects_unknown_backend(self):
        with self.assertRaisesRegex(ConfigError, "storage.backend"):
            parse_config({"storage": {"backend": "mysql"}})

    def test_postgres_requires_non_empty_dsn_env(self):
        for value in ("", "  ", None, 42):
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, "storage.dsn_env"):
                parse_config({"storage": {"backend": "postgres", "dsn_env": value}})


if __name__ == "__main__":
    unittest.main()
