# Docker Compose demo

This Compose stack runs Maske with mock providers and PostgreSQL. The public demo
application key is `demo-app-key`; no external provider credentials are needed.
The demo keys and mock providers are for synthetic data only.

Start the services from this directory:

```sh
POSTGRES_PASSWORD="$(openssl rand -hex 16)" docker compose up -d --build --wait
```

Check Maske's health endpoint and send a demo chat request:

```sh
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/v1/chat/completions \
  -H 'Authorization: Bearer demo-app-key' \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude","messages":[{"role":"user","content":"Merhaba"}]}'
```

The admin panel is at <http://127.0.0.1:8080/admin>; its demo password is
`demo-admin-key`. The OpenTelemetry Collector is configured to receive OTLP
over gRPC and HTTP, but Maske does not send telemetry data yet.

Stop the stack and remove its named PostgreSQL volume with:

```sh
docker compose down -v
```
