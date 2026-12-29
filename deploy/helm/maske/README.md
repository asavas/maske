# Maske Helm chart

This Helm v3 chart deploys Maske with its demo mock providers by default. The
default configuration uses SQLite on an `emptyDir`, so data is temporary and
the setup is for demonstration only. Use PostgreSQL and persistent storage for
production.

Install the chart:

```sh
helm install maske ./deploy/helm/maske
```

The default image is `ghcr.io/asavas/maske`, published for linux/amd64 with each
release from 0.2.0 on, with the `postgres` and `otel` extras. On other
architectures, or to use your own build, build the image from the repository
root and set `image.repository` and `image.tag`.

Create a Kubernetes Secret containing the complete PostgreSQL DSN before
switching the chart to PostgreSQL. The chart does not create Secrets or accept
the DSN value in `values.yaml`:

```sh
kubectl create secret generic maske-database --from-literal=dsn='postgresql://user:password@host:5432/dbname'
helm upgrade --install maske ./deploy/helm/maske \
  --set storage.backend=postgres \
  --set storage.postgres.existingSecret=maske-database \
  --set storage.postgres.key=dsn
```

The container runs as UID 10001 with a read-only root filesystem, dropped
capabilities, and writable `emptyDir` mounts for `/var/lib/maske` and `/tmp`.
Configure persistent volumes and production secrets according to your cluster
requirements. Probe endpoints are `/healthz`.

## OpenTelemetry

Telemetry is disabled by default. Set an OTLP/HTTP endpoint to enable traces
and metrics, and optionally reference an existing Secret whose `headers` key
contains comma-separated OTLP headers:

```sh
helm upgrade --install maske ./deploy/helm/maske \
  --set otel.endpoint=http://otel-collector:4318 \
  --set otel.serviceName=maske \
  --set otel.headersSecret=maske-otel-headers
```

The application sends metadata only; request and response content is not
exported. The Secret is not created by this chart.

The chart's public demo keys and mock providers are for synthetic data only.
