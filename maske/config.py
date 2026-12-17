"""Gateway configuration (TOML): server, storage, providers, models, apps.

Secrets never live in this file: application and admin keys are stored as SHA-256
hashes, and provider API keys are read from environment variables named here.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import tomllib
from dataclasses import dataclass, field

from .policy import LOCAL, LOCATIONS

PROVIDER_TYPES = ("openai_compatible", "anthropic", "mock")


class ConfigError(ValueError):
    pass


@dataclass
class ProviderConfig:
    name: str
    type: str
    base_url: str = ""
    api_key_env: str = ""
    timeout_s: float = 120.0
    options: dict = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    headers_env: dict[str, str] = field(default_factory=dict)

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "") if self.api_key_env else ""


@dataclass
class ModelConfig:
    name: str  # name the applications use
    provider: str
    upstream_model: str
    location: str  # local or external
    kind: str = "chat"  # chat or embeddings
    retries: int = 0
    retry_backoff_ms: int = 200
    fallbacks: list[str] = field(default_factory=list)


@dataclass
class AppConfig:
    name: str
    key_sha256: str
    allowed_models: list[str]
    attributes: dict[str, str] = field(default_factory=dict)

    def allows(self, model: str) -> bool:
        return "*" in self.allowed_models or model in self.allowed_models


@dataclass
class ExtensionConfig:
    name: str
    module: str
    options: dict[str, object] = field(default_factory=dict)


@dataclass
class Config:
    host: str
    port: int
    max_body_bytes: int
    db_path: str
    retention_days: int
    store_content: str  # masked or none
    policy_path: str
    admin_key_sha256: str
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelConfig]
    apps: dict[str, AppConfig]
    base_dir: str = "."
    storage_backend: str = "sqlite"
    storage_dsn_env: str = "MASKE_POSTGRES_DSN"
    extensions: list[ExtensionConfig] = field(default_factory=list)

    @property
    def model_locations(self) -> dict[str, str]:
        return {name: m.location for name, m in self.models.items()}

    def app_for_key(self, key: str) -> AppConfig | None:
        digest = hash_key(key)
        found = None
        for app in self.apps.values():
            if hmac.compare_digest(app.key_sha256, digest):
                found = app
        return found

    def is_admin_key(self, key: str) -> bool:
        return bool(self.admin_key_sha256) and hmac.compare_digest(self.admin_key_sha256, hash_key(key))


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key(prefix: str = "vgw") -> tuple[str, str]:
    key = f"{prefix}_{secrets.token_urlsafe(32)}"
    return key, hash_key(key)


def _resolve(base_dir: str, path: str) -> str:
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(base_dir, path))


_HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+\Z")
_FORBIDDEN_PROVIDER_HEADERS = {"content-type", "content-length", "host", "accept", "transfer-encoding"}


def _provider_headers(name: str, p: dict, ptype: str) -> tuple[dict[str, str], dict[str, str]]:
    headers: dict[str, str] = {}
    headers_env: dict[str, str] = {}
    for key in ("headers", "headers_env"):
        if key not in p:
            continue
        table = p[key]
        if not isinstance(table, dict):
            raise ConfigError(f"providers.{name}.{key}: expected a table")
        if ptype != "openai_compatible":
            raise ConfigError(f"providers.{name}.{key} is only valid for openai_compatible providers")
        validated: dict[str, str] = {}
        for header, value in table.items():
            if not isinstance(header, str) or not isinstance(value, str):
                raise ConfigError(f"providers.{name}.{key}: header names and values must be strings")
            if not _HEADER_NAME.fullmatch(header):
                raise ConfigError(f"providers.{name}.{key}: invalid header name")
            if header.lower() in _FORBIDDEN_PROVIDER_HEADERS:
                raise ConfigError(f"providers.{name}.{key}: header {header!r} cannot be set")
            if any(char in value for char in "\r\n\0"):
                raise ConfigError(f"providers.{name}.{key}: header values cannot contain CR, LF, or NUL")
            validated[header] = value
        if key == "headers":
            headers = validated
        else:
            headers_env = validated

    if {header.lower() for header in headers} & {header.lower() for header in headers_env}:
        raise ConfigError(f"providers.{name}: headers and headers_env cannot define the same header")
    return headers, headers_env


def parse_config(raw: dict, base_dir: str = ".") -> Config:
    server = raw.get("server", {})
    storage = raw.get("storage", {})
    policy = raw.get("policy", {})
    admin = raw.get("admin", {})

    extensions: list[ExtensionConfig] = []
    extensions_raw = raw.get("extensions", {})
    if not isinstance(extensions_raw, dict):
        raise ConfigError("extensions: expected a table")
    for name, extension in extensions_raw.items():
        if not isinstance(extension, dict):
            raise ConfigError(f"extensions.{name}: expected a table")
        module = extension.get("module")
        if not isinstance(module, str):
            raise ConfigError(f"extensions.{name}.module: expected a string")
        extensions.append(
            ExtensionConfig(name, module, {key: value for key, value in extension.items() if key != "module"})
        )

    providers: dict[str, ProviderConfig] = {}
    for name, p in raw.get("providers", {}).items():
        ptype = p.get("type")
        if ptype not in PROVIDER_TYPES:
            raise ConfigError(f"providers.{name}.type: expected one of {', '.join(PROVIDER_TYPES)}")
        if ptype != "mock" and not p.get("base_url"):
            raise ConfigError(f"providers.{name}.base_url is required")
        if "stream_include_usage" in p and not isinstance(p["stream_include_usage"], bool):
            raise ConfigError(f"providers.{name}.stream_include_usage: expected a boolean")
        headers, headers_env = _provider_headers(name, p, ptype)
        known = {"type", "base_url", "api_key_env", "timeout_s", "headers", "headers_env"}
        providers[name] = ProviderConfig(
            name=name,
            type=ptype,
            base_url=p.get("base_url", "").rstrip("/"),
            api_key_env=p.get("api_key_env", ""),
            timeout_s=float(p.get("timeout_s", 120)),
            options={k: v for k, v in p.items() if k not in known},
            headers=headers,
            headers_env=headers_env,
        )

    models: dict[str, ModelConfig] = {}
    for name, m in raw.get("models", {}).items():
        if m.get("provider") not in providers:
            raise ConfigError(f"models.{name}.provider: unknown provider {m.get('provider')!r}")
        if m.get("location") not in LOCATIONS:
            raise ConfigError(f"models.{name}.location: expected 'local' or 'external'")
        kind = m.get("kind", "chat")
        if kind not in ("chat", "embeddings"):
            raise ConfigError(f"models.{name}.kind: expected 'chat' or 'embeddings'")
        retries = m.get("retries", 0)
        if type(retries) is not int or not 0 <= retries <= 5:
            raise ConfigError(f"models.{name}.retries: expected an integer from 0 to 5")
        retry_backoff_ms = m.get("retry_backoff_ms", 200)
        if type(retry_backoff_ms) is not int or not 0 <= retry_backoff_ms <= 60000:
            raise ConfigError(f"models.{name}.retry_backoff_ms: expected an integer from 0 to 60000")
        fallbacks = m.get("fallbacks", [])
        if not isinstance(fallbacks, list) or any(not isinstance(fallback, str) for fallback in fallbacks):
            raise ConfigError(f"models.{name}.fallbacks: expected a list of model names")
        models[name] = ModelConfig(
            name, m["provider"], m.get("upstream_model", name), m["location"], kind,
            retries, retry_backoff_ms, fallbacks,
        )

    for name, model in models.items():
        if len(set(model.fallbacks)) != len(model.fallbacks):
            raise ConfigError(f"models.{name}.fallbacks: duplicate model name")
        for fallback_name in model.fallbacks:
            if fallback_name not in models:
                raise ConfigError(f"models.{name}.fallbacks: unknown model {fallback_name!r}")
            if fallback_name == name:
                raise ConfigError(f"models.{name}.fallbacks: a model cannot be its own fallback")
            fallback = models[fallback_name]
            if fallback.location != model.location or fallback.kind != model.kind:
                raise ConfigError(
                    f"models.{name}.fallbacks: fallback model must have the same location and kind "
                    "as the primary model"
                )

    apps: dict[str, AppConfig] = {}
    for name, a in raw.get("apps", {}).items():
        digest = a.get("key_sha256", "")
        if len(digest) != 64:
            raise ConfigError(f"apps.{name}.key_sha256: expected a SHA-256 hex digest (see 'keygen')")
        allowed = a.get("allowed_models", ["*"])
        for model in allowed:
            if model != "*" and model not in models:
                raise ConfigError(f"apps.{name}.allowed_models: unknown model {model!r}")
        apps[name] = AppConfig(name, digest.lower(), list(allowed))

    store_content = storage.get("store_content", "masked")
    if store_content not in ("masked", "none"):
        raise ConfigError("storage.store_content: expected 'masked' or 'none'")
    storage_backend = storage.get("backend", "sqlite")
    if storage_backend not in ("sqlite", "postgres"):
        raise ConfigError("storage.backend: expected 'sqlite' or 'postgres'")
    storage_dsn_env = storage.get("dsn_env", "MASKE_POSTGRES_DSN")
    if storage_backend == "postgres" and (
        not isinstance(storage_dsn_env, str) or not storage_dsn_env.strip()
    ):
        raise ConfigError("storage.dsn_env: must be a non-empty environment variable name for postgres")

    return Config(
        host=server.get("host", "127.0.0.1"),
        port=int(server.get("port", 8080)),
        max_body_bytes=int(server.get("max_body_bytes", 10 * 1024 * 1024)),
        db_path=_resolve(base_dir, storage.get("path", "data/gateway.sqlite3")),
        retention_days=int(storage.get("retention_days", 90)),
        store_content=store_content,
        policy_path=_resolve(base_dir, policy.get("path", "policy.toml")),
        admin_key_sha256=admin.get("key_sha256", "").lower(),
        providers=providers,
        models=models,
        apps=apps,
        storage_backend=storage_backend,
        storage_dsn_env=storage_dsn_env,
        base_dir=base_dir,
        extensions=extensions,
    )


def load_config(path: str) -> Config:
    with open(path, "rb") as f:
        try:
            raw = tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
    return parse_config(raw, base_dir=os.path.dirname(os.path.abspath(path)))


def local_models(config: Config) -> list[str]:
    return [n for n, m in config.models.items() if m.location == LOCAL]
