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


if __name__ == "__main__":
    unittest.main()
