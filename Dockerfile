FROM docker.io/library/python:3.13-slim

LABEL org.opencontainers.image.source="https://github.com/asavas/maske" \
      org.opencontainers.image.licenses="Apache-2.0"

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY maske ./maske
ARG MASKE_EXTRAS=postgres
RUN pip install --no-cache-dir ".[${MASKE_EXTRAS}]" \
    && mkdir -p /var/lib/maske \
    && chown 10001:10001 /var/lib/maske

VOLUME ["/var/lib/maske"]
USER 10001:10001

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]

ENTRYPOINT ["maske"]
CMD ["serve", "--config", "/etc/maske/gateway.toml", "--host", "0.0.0.0"]
