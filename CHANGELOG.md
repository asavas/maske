# Changelog

Notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) (before 1.0, a minor release may
contain incompatible changes).

## [Unreleased]

## [0.2.0] - 2026-12-30

### Added

- Optional extension hook `recognize(text) -> list[Entity]`: extensions can add
  extra entity candidates that take part in the usual overlap resolution with
  the built-in recognizers. A hook that raises or returns an invalid value
  fails closed with HTTP 503 (`extension_error` / `recognizer_error`) before
  the upstream model is called.
- `ADDRESS` data class: street addresses with a street word (Caddesi,
  Sokak, Bulvarı, Mahallesi and similar) and a house number or postal code. Like `PERSON` it
  is rule-based and has a low default confidence. Streamed responses put back
  an `<ADDRESS_n>` placeholder that is split across chunks.
- Container image `ghcr.io/asavas/maske:X.Y.Z` (linux/amd64, `postgres` and
  `otel` extras), published with each release. The Helm chart's default image
  did not exist before.

### Changed

- The placeholder hint is appended to the request's first system (or developer)
  message instead of being sent as a separate system message before it. The
  application's own instructions now stay first and unchanged; a system message
  is inserted only when the request has none.

### Fixed

- A first name followed by an organization or place word ("Deniz Holding",
  "Lale Mahallesi") is no longer masked as a person. Two name words before such
  a word are still masked.
- Addresses with circumflex letters ("Zaferân Caddesi") or Roman numerals
  ("II. Beyazıt Caddesi") are recognized.
- Placeholders are put back when the model changes their letter case
  (`<Person_1>`, `[person_1]`); a bare word in lower case is still left alone.
  Placeholder-like text already in the request is reserved in every accepted
  spelling.

## [0.1.0] - 2026-12-17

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
