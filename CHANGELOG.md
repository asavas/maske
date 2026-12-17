# Changelog

Notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) (before 1.0, a minor release may
contain incompatible changes).

## [Unreleased]

## [0.1.0] - YYYY-MM-DD

First release. Early version, tested with synthetic data only.

### Added

- OpenAI-compatible endpoints: chat completions (streaming and non-streaming),
  embeddings, model list.
- Detection and reversible masking of Turkish personal data: TCKN, VKN, IBAN,
  phone, e-mail, vehicle plate and person name; placeholders are restored in
  responses and the mapping lives only for one request.
- Policy file (reloaded on change) that routes requests to local or external
  models, with confidence thresholds, per-location defaults and local fallback
  models.
- Request log with masked content or metadata only, retention and CSV export;
  SQLite by default, optional PostgreSQL (pg8000).
- EU AI Act Article 50 notice text for chat windows (Turkish and English) and a
  demo chat widget.
- Providers: OpenAI-compatible, Anthropic and mock; optional extra HTTP headers,
  per-model retries and ordered fallback models.
- Streamed OpenAI-compatible responses request token usage
  (`stream_include_usage`), so streamed requests record token counts.
- Connector examples and end-to-end tests for Portkey, LiteLLM, agentgateway
  and Bifrost.
- OpenTelemetry export of traces and metrics (metadata only, no content).
- Extension API (`[extensions.<name>]`) with authentication, before-request,
  after-request and close hooks that fail closed.
- Packaging (wheel), Docker image, Docker Compose stack and Helm chart.
- English and Turkish README, security policy and contributing guide.
