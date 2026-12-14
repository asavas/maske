# Bifrost

This config routes Bifrost's OpenAI-compatible API to an OpenAI-compatible
upstream. Replace `{{UPSTREAM_BASE_URL}}` with the upstream base URL, including
`/v1`.

```bash
docker run --rm --name bifrost \
  -p 8080:8080 \
  -e APP_PORT=8080 -e APP_HOST=0.0.0.0 \
  -v "$PWD/config.json:/app/data/config.json:ro" \
  docker.io/maximhq/bifrost:latest
```

Set the listen address with `APP_PORT` and `APP_HOST`: the image entrypoint does not
handle extra arguments such as `-app-dir` (it loops on arguments it does not know).
`/app/data` must stay writable (Bifrost keeps `config.db` and `logs.db` there). Use
`config/examples/bifrost.toml` to point Maske at the local gateway. For
production, replace the sample provider key with a secret and use an upstream
hostname reachable from the container.

The image is an external test/runtime image; it is not included in Maske.
