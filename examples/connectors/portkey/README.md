# Portkey

Maske sends masked OpenAI-compatible requests to Portkey. Portkey uses the
`x-portkey-provider` and `x-portkey-custom-host` request headers for provider
selection and upstream routing, so this connector needs no Portkey config file.

Run the gateway:

```bash
docker run --rm --name portkey -p 8787:8787 portkeyai/gateway:1.15.2
```

Use `config/examples/portkey.toml` as the Maske-side provider example. Set
`x-portkey-custom-host` to the reachable OpenAI-compatible upstream URL,
including `/v1`. From inside a container, do not use `127.0.0.1` to refer to
the host machine unless the container uses host networking.

Maske sends the upstream provider key as `Authorization: Bearer ...` from the
environment variable named in `api_key_env`; Portkey forwards it to the provider.
Use `headers_env` for Portkey's own headers (for example `x-portkey-api-key` with
the hosted gateway); never put a key in the TOML file.

The image is an external test/runtime image; it is not included in Maske.
