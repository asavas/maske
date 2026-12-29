English · [Türkçe](README.tr.md)

# Maske

[![tests](https://github.com/asavas/maske/actions/workflows/tests.yml/badge.svg)](https://github.com/asavas/maske/actions/workflows/tests.yml)

Maske is an OpenAI-compatible gateway that detects and masks Turkish personal data (TCKN, VKN, IBAN, phone, e-mail, vehicle plate, person name, and street address), routes requests to local or external models by policy, and keeps a masked audit log. This is an early v0.2 project, tested with synthetic data only.

## How it works

Each request passes through a short pipeline: the gateway identifies the application from its key, detects personal-data entities, evaluates policy for the requested model, replaces selected values with reversible placeholders, routes the request, restores placeholders in the response when allowed, and records the request with masked content or without content. The placeholder mapping exists only for that request.

## Requirements and installation

Python 3.11 or later is required. The core uses only the Python standard library.

Install with pip:

```bash
pip install .
pip install ".[postgres]"
pip install ".[otel]"
pip install ".[anthropic]"
```

The `postgres`, `otel`, and `anthropic` extras add the optional PostgreSQL driver, OpenTelemetry SDK/exporter, and provider SDK respectively. A local model server is a separate service.

Versioned wheels are published as assets on GitHub Releases; see [RELEASING.md](RELEASING.md) and [CHANGELOG.md](CHANGELOG.md).

From 0.2.0 on, each release also publishes a container image for linux/amd64 with the `postgres` and `otel` extras: `ghcr.io/asavas/maske:X.Y.Z`.

To build a Docker image yourself, run the build from the repository root. The image defaults to the `postgres` extra; select extras at build time:

```bash
docker build --build-arg MASKE_EXTRAS=postgres,otel -t maske .
```

For a mock-provider and PostgreSQL demo, follow the [Docker Compose guide](deploy/compose/README.md). For Kubernetes, see the [Helm chart guide](deploy/helm/maske/README.md).

## Quick start

The demo configuration uses mock providers and public demo keys. The mock models echo messages and do not make network requests. Use synthetic data only.

```bash
python3 -m unittest discover -s tests
python3 -m maske serve --config config/demo.toml
```

In another terminal:

```bash
python3 examples/demo_client.py
python3 examples/demo_client.py --key demo-hr-key --models claude
```

The admin panel is at <http://127.0.0.1:8080/admin> with demo password `demo-admin-key`. To scan text from the command line, run `python3 -m maske scan "TC 10000000146"`.

## Configuration

Gateway configuration is TOML. Provider tables define a provider `type`, `base_url` where required, timeout, and optional environment-variable names for API keys. Provider secrets are read from the environment, not stored in TOML. For `openai_compatible` providers, `stream_include_usage` defaults to `true` to request token counts on streamed responses; set it to `false` if an older server rejects `stream_options`. Model tables map application-facing names to upstream models and specify `provider`, `location` (`local` or `external`), and optionally `kind` (`chat` or `embeddings`), `retries`, `retry_backoff_ms`, and ordered `fallbacks`. A fallback must have the same location and kind as the primary model. Application tables store a `key_sha256` hash and `allowed_models`.

Storage defaults to SQLite. Set `[storage].backend = "postgres"` to use optional PostgreSQL, and use `dsn_env` to name the environment variable containing the DSN. `store_content` can be `masked` or `none`.

Policy is a separate TOML file. It defines confidence thresholds, per-location defaults and rules for the classes `TCKN`, `VKN`, `IBAN`, `PHONE`, `EMAIL`, `PLATE`, `PERSON`, `ADDRESS`, and `UNSCANNED`, plus local fallback models and placeholder/notice options. The policy is reloaded when the file changes. See [`config/policy.example.toml`](config/policy.example.toml) and [`config/gateway.example.toml`](config/gateway.example.toml).

Generate a key and its SHA-256 hash with `python3 -m maske keygen`; put the hash in the configuration and give the key to its application. Validate gateway and policy configuration with `python3 -m maske check --config config/gateway.toml`.

## Extensions

Install extension packages separately and list their importable modules in the TOML config; each extension table's `module` is required and other entries are passed as options:

```toml
[extensions.keys]
module = "some_package.keys"
db_path = "/var/lib/maske/keys.db"
```

An extension module provides `create_extension(name, options, config)` and may implement `authenticate(token)`, `before_request(ctx)`, `recognize(text)`, `after_request(record)`, and `close()`. Authentication tries extensions in configuration order before the built-in `[apps]` keys. `before_request` runs only for requests proceeding to a provider, after validation and policy checks; its frozen context contains request metadata but **no request content**. Exceptions in authentication or `before_request` fail closed with HTTP 503; a `Rejection` stops the request with its supplied status, error, and headers. `recognize` receives the request text and returns extra `Entity` candidates, which are resolved together with the built-in ones; an exception or an invalid value also fails closed with HTTP 503. `after_request` observes stored records; hook errors are warned about without changing the response, and close-hook errors are ignored.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/chat/completions` | OpenAI-compatible chat; streaming or non-streaming |
| `POST` | `/v1/embeddings` | OpenAI-compatible embeddings |
| `GET` | `/v1/models` | Models available to the authenticated application |
| `GET` | `/v1/notice?lang=tr` | Notice text for chat windows; no authentication |
| `GET` | `/widget/` | Demo chat window |
| `GET` | `/healthz` | Liveness |
| `GET` | `/admin` | Dashboard; admin key required |
| `GET` | `/admin/api/stats` | Dashboard data as JSON |
| `GET` | `/admin/export.csv` | Request log export; supports `since` and `until` |

The HTTP server speaks plain HTTP. Put it behind a TLS-terminating reverse proxy.

## Connectors

Examples for Portkey, LiteLLM, agentgateway, and Bifrost are in [`examples/connectors/`](examples/connectors/). The end-to-end connector tests require a container runtime and can be run with:

```bash
MASKE_E2E=1 python3 -m unittest tests.test_connectors -v
```

## Observability

Telemetry is disabled unless an OTLP endpoint is configured. Maske exports traces and metrics. The built-in JSON exporter requires no additional package; with the `otel` extra installed, the official OpenTelemetry SDK is available. `MASKE_OTEL_EXPORTER=auto|json|sdk` selects the exporter (`auto` uses the SDK when available, otherwise JSON).

Supported environment variables are `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, `OTEL_EXPORTER_OTLP_METRICS_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, `OTEL_EXPORTER_OTLP_METRICS_HEADERS`, `OTEL_EXPORTER_OTLP_TIMEOUT`, `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_SDK_DISABLED`, `OTEL_TRACES_EXPORTER`, `OTEL_METRICS_EXPORTER`, `OTEL_EXPORTER_OTLP_PROTOCOL`, `OTEL_BSP_SCHEDULE_DELAY`, `OTEL_BSP_MAX_EXPORT_BATCH_SIZE`, `OTEL_BSP_MAX_QUEUE_SIZE`, `OTEL_METRIC_EXPORT_INTERVAL`, and `MASKE_OTEL_EXPORTER`.

Request spans are named by endpoint and requested model; provider-attempt spans are named by endpoint and attempted model. Span attributes include operation, model, status, request ID, application, decision, location, policy version, stream/fallback status, attempt count, entity counts, token counts, and gateway latency. Metrics are `maske.requests`, `maske.entities.detected`, `maske.tokens`, `maske.request.duration`, and `maske.gateway.duration`; their attributes describe endpoint, application, model, decision, status, entity type, and token type.

Telemetry is metadata only. Request and response text, error text, user IDs, policy reasons, keys, and provider header values are never sent.

## Security model and limits

Detection is pattern- and dictionary-based and can miss data. An address is found only when it has a street word (such as Caddesi or Sokak) and a house number or postal code. In the synthetic M1 report, TCKN, VKN, and IBAN were each detected in 100% of their generated test cases; an unlabeled VKN was detected in 0 of 200 cases at the tested threshold. These figures apply only to that synthetic data, not real-world text. See the [recognizer report](reports/m1-recognizers.md).

The server uses plain HTTP, so deploy it behind a TLS reverse proxy. Application and admin keys are stored as SHA-256 hashes. Provider API keys are read only from environment variables. Placeholder mappings are held in memory for one request only. Request content is stored masked by default, or not stored when `store_content = "none"`.

See [SECURITY.md](SECURITY.md) for supported versions and vulnerability reporting. The project is early and tested only with synthetic data; assess your own risks and legal obligations, including KVKK/GDPR, before production use.

## Dependencies and licenses

The core uses only the Python standard library. Optional packages are `pg8000` (BSD-3-Clause; dependencies include `scramp` MIT-0, `asn1crypto` MIT, `python-dateutil` BSD-3-Clause, and `tzdata` Apache-2.0), `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http` (Apache-2.0), and `anthropic` (Apache-2.0).

Container images used in examples include the OpenTelemetry Collector (Apache-2.0) and PostgreSQL (PostgreSQL License).

## Development

Run the test suite with:

```bash
python -m unittest discover -s tests
```

Continuous integration tests Python 3.11, 3.12, and 3.13. The optional PostgreSQL test uses `MASKE_TEST_POSTGRES_DSN`; connector end-to-end tests use `MASKE_E2E=1`. See [CONTRIBUTING.md](CONTRIBUTING.md) before submitting changes.

## License

Apache-2.0. See [LICENSE](LICENSE).
