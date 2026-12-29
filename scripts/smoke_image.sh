#!/usr/bin/env bash
# Start a built image the way the Helm chart does and send it one chat request.
# Usage: smoke_image.sh IMAGE VERSION   (CONTAINER_RUNTIME=podman, SMOKE_PORT=18080)
set -euo pipefail

image="$1"
version="$2"
runtime="${CONTAINER_RUNTIME:-docker}"
port="${SMOKE_PORT:-18080}"
name="maske-smoke-$$"
root="$(cd "$(dirname "$0")/.." && pwd)"

reported="$("$runtime" run --rm "$image" --version)"
if [[ "$reported" != *"$version"* ]]; then
  echo "Image reports '$reported', expected version $version" >&2
  exit 1
fi
"$runtime" run --rm --entrypoint python "$image" -c \
  "import pg8000, opentelemetry.sdk, opentelemetry.exporter.otlp.proto.http"

config="$(mktemp -d)"
trap '"$runtime" rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$config"' EXIT
sed 's|^path = "../data/demo.sqlite3"$|path = "/var/lib/maske/gateway.sqlite3"|' \
  "$root/config/demo.toml" > "$config/gateway.toml"
cp "$root/config/policy.example.toml" "$config/"
chmod -R a+rX "$config"
"$runtime" run -d --name "$name" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user 10001:10001 \
  --tmpfs /tmp --tmpfs /var/lib/maske:mode=1777 \
  -v "$config:/etc/maske:ro" -p "127.0.0.1:$port:8080" \
  "$image" serve --config /etc/maske/gateway.toml --host 0.0.0.0 >/dev/null

for attempt in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then
    break
  fi
  if [[ "$attempt" -eq 30 ]]; then
    echo "Container did not become healthy" >&2
    "$runtime" logs "$name" >&2
    exit 1
  fi
  sleep 1
done
curl -fsS "http://127.0.0.1:$port/v1/chat/completions" \
  -H 'Authorization: Bearer demo-app-key' \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude","messages":[{"role":"user","content":"Hello"}]}' >/dev/null
echo "Image $image is healthy"
