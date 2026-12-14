# agentgateway

This standalone agentgateway config exposes an OpenAI-compatible chat model
and routes its completions to `{{UPSTREAM_BASE_URL}}`. Replace that placeholder
with the upstream base URL, including `/v1`. The gateway listens on port 3000.

```bash
docker run --rm --name agentgateway \
  -p 3000:3000 \
  -v "$PWD/config.yaml:/tmp/config.yaml:ro" \
  ghcr.io/agentgateway/agentgateway:v1.8.1 \
  -f /tmp/config.yaml
```

Use `config/examples/agentgateway.toml` to point Maske at the local gateway.
For production, choose an upstream URL reachable from the gateway container.
For an authenticated upstream, add `apiKey: "$OPENAI_API_KEY"` to `params` and
provide that environment variable when starting the container.
Validate the YAML with `agentgateway -f config.yaml --validate-only` before
starting it.

The image is an external test/runtime image; it is not included in Maske.
