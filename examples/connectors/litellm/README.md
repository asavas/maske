# LiteLLM proxy

This config makes LiteLLM expose an OpenAI-compatible chat model and forward it
to the configured upstream. Replace `{{UPSTREAM_BASE_URL}}` with the upstream
base URL, including `/v1`.

```bash
docker run --rm --name litellm \
  -p 4000:4000 \
  -e LITELLM_MASTER_KEY \
  -v "$PWD/config.yaml:/app/config.yaml:ro" \
  docker.io/litellm/litellm:main-stable \
  --config /app/config.yaml --port 4000
```

LiteLLM refuses to start without a master key. Generate one
(`export LITELLM_MASTER_KEY=sk-$(openssl rand -hex 32)`) and give the same
variable to Maske: `config/examples/litellm.toml` reads it through `api_key_env`.
Use `config/examples/litellm.toml` to point Maske at the local proxy. For
production, use an upstream hostname reachable from the container and replace
the sample `api_key` with a secret supplied through your deployment's secret
management.

The image is an external test/runtime image; it is not included in Maske.
