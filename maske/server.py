"""HTTP server (standard library only).

Endpoints
  POST /v1/chat/completions   OpenAI-compatible chat (stream or not)
  POST /v1/embeddings         OpenAI-compatible embeddings
  GET  /v1/models             models the calling app may use
  GET  /v1/notice?lang=tr     AI notice texts for chat windows (no auth)
  GET  /widget/               demo chat window with the AI notice
  GET  /healthz               liveness
  GET  /admin                 dashboard (admin key; HTTP Basic or Bearer)
  GET  /admin/api/stats       dashboard data as JSON
  GET  /admin/export.csv      request log export (?since=...&until=...)

Run it behind a TLS-terminating reverse proxy; this server speaks plain HTTP.
"""

from __future__ import annotations

import base64
import html
import json
import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .core import Gateway, GatewayResponse, error_body
from .extensions import ExtensionError
from .notice import notice
from .storage import iso, utc_now

WIDGET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "widget")


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Maske/0.2"
    gateway: Gateway  # set on the subclass created by make_server

    def log_message(self, fmt, *args):  # request content never goes to stderr
        if os.environ.get("VGW_ACCESS_LOG"):
            super().log_message(fmt, *args)

    # ------------------------------------------------------------------ plumbing

    def _send_json(self, status: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_bytes(self, status: int, data: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_gateway(self, resp: GatewayResponse) -> None:
        if resp.stream is None:
            self._send_json(resp.status, resp.body or {}, resp.headers)
            return
        self.send_response(resp.status)
        for k, v in resp.headers.items():
            self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for event in resp.stream:
                self.wfile.write(f"{len(event):X}\r\n".encode() + event + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            close = getattr(resp.stream, "close", None)
            if close:
                close()

    def _bearer(self) -> str:
        auth = self.headers.get("Authorization", "")
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def _read_json(self) -> dict | None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > self.gateway.config.max_body_bytes:
            self.close_connection = True
            self._send_json(413, error_body("request body too large", "invalid_request_error"),
                            {"Connection": "close"})
            return None
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send_json(400, error_body("request body is not valid JSON", "invalid_request_error"))
            return None
        if not isinstance(body, dict):
            self._send_json(400, error_body("request body must be a JSON object", "invalid_request_error"))
            return None
        return body

    def _app(self):
        token = self._bearer()
        try:
            app = self.gateway.authenticate(token) if token else None
        except ExtensionError:
            self.close_connection = True
            self._send_json(503, error_body("authentication extension failed", "extension_error", "extension_error"),
                            {"Connection": "close"})
            return None
        if app is None:
            self.close_connection = True  # the request body was not read
            self._send_json(401, error_body("missing or invalid application key", "authentication_error"),
                            {"WWW-Authenticate": "Bearer", "Connection": "close"})
        return app

    def _admin_ok(self) -> bool:
        key = self._bearer()
        auth = self.headers.get("Authorization", "")
        if not key and auth.lower().startswith("basic "):
            try:
                key = base64.b64decode(auth[6:]).decode("utf-8").split(":", 1)[1]
            except (ValueError, IndexError, UnicodeDecodeError):
                key = ""
        if key and self.gateway.config.is_admin_key(key):
            return True
        self._send_bytes(401, b"admin key required", "text/plain; charset=utf-8",
                         {"WWW-Authenticate": 'Basic realm="Maske admin"'})
        return False

    # ------------------------------------------------------------------ routes

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        if path not in ("/v1/chat/completions", "/v1/embeddings"):
            self.close_connection = True
            self._send_json(404, error_body("not found", "invalid_request_error"), {"Connection": "close"})
            return
        app = self._app()
        if app is None:
            return
        body = self._read_json()
        if body is None:
            return
        user = self.headers.get("X-Gateway-User") or (body.get("user") if isinstance(body.get("user"), str) else None)
        if path == "/v1/chat/completions":
            self._send_gateway(self.gateway.chat(app, user, body, traceparent=self.headers.get("traceparent")))
        else:
            self._send_gateway(self.gateway.embeddings(app, user, body, traceparent=self.headers.get("traceparent")))

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        query = parse_qs(url.query)
        if path == "/healthz":
            policy_error = self.gateway.policies.last_error
            self._send_json(200, {"status": "ok", "policy_error": policy_error})
        elif path == "/v1/models":
            app = self._app()
            if app is None:
                return
            data = [{"id": name, "object": "model", "owned_by": m.location}
                    for name, m in self.gateway.config.models.items() if app.allows(name)]
            self._send_json(200, {"object": "list", "data": data})
        elif path == "/v1/notice":
            self._send_json(200, notice(query.get("lang", ["tr"])[0]))
        elif path in ("/widget", "/widget/", "/widget/index.html"):
            with open(os.path.join(WIDGET_DIR, "index.html"), "rb") as f:
                self._send_bytes(200, f.read(), "text/html; charset=utf-8")
        elif path in ("/admin", "/admin/"):
            if self._admin_ok():
                self._send_bytes(200, render_dashboard(self.gateway).encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/admin/api/stats":
            if self._admin_ok():
                since = query.get("since", [None])[0]
                self._send_json(200, self.gateway.storage.stats(since))
        elif path == "/admin/export.csv":
            if self._admin_ok():
                self.gateway.storage.flush()
                data = self.gateway.storage.export_csv(query.get("since", [None])[0], query.get("until", [None])[0])
                self._send_bytes(200, data.encode("utf-8"), "text/csv; charset=utf-8",
                                 {"Content-Disposition": 'attachment; filename="gateway-log.csv"'})
        else:
            self._send_json(404, error_body("not found", "invalid_request_error"))


# --------------------------------------------------------------------------- dashboard


def _bars(counts: dict[str, int]) -> str:
    if not counts:
        return '<p class="empty">Kayıt yok</p>'
    top = max(counts.values())
    rows = []
    for key, value in sorted(counts.items(), key=lambda kv: -kv[1]):
        width = max(2, round(100 * value / top))
        rows.append(
            f'<div class="row"><span class="k">{html.escape(str(key))}</span>'
            f'<span class="bar"><i style="width:{width}%"></i></span><span class="v">{value}</span></div>'
        )
    return "\n".join(rows)


def render_dashboard(gateway: Gateway) -> str:
    gateway.storage.flush()
    now = utc_now()
    day = gateway.storage.stats(iso(now - timedelta(days=1)))
    total = gateway.storage.stats()
    median = total["gateway_ms_median"]
    policy = gateway.policies.get()
    policy_error = gateway.policies.last_error
    storage_location = "PostgreSQL" if gateway.config.storage_backend == "postgres" else gateway.config.db_path
    cards = [
        ("Toplam istek", total["total"]),
        ("Son 24 saat", day["total"]),
        ("Engellenen", total["blocked"]),
        ("Hata", total["errors"]),
        ("Gateway gecikmesi (medyan)", f"{median:.1f} ms" if median is not None else "—"),
    ]
    card_html = "".join(f'<div class="card"><div class="n">{html.escape(str(v))}</div>'
                        f'<div class="l">{html.escape(k)}</div></div>' for k, v in cards)
    warn = (f'<p class="warn">Politika dosyası yüklenemedi, önceki sürüm geçerli: {html.escape(policy_error)}</p>'
            if policy_error else "")
    return f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gateway paneli</title>
<style>
:root {{ --bg:#f7f7f5; --fg:#1d1d1b; --muted:#6b6b66; --card:#fff; --line:#e4e4df; --accent:#2f6f5e; --warn:#a33; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#161615; --fg:#ececea; --muted:#a3a39d; --card:#20201e;
  --line:#33332f; --accent:#6fbfa8; --warn:#f08a8a; }} }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, sans-serif; }}
main {{ max-width:960px; margin:0 auto; padding:24px 16px; }}
h1 {{ font-size:20px; margin:0 0 4px; }} h2 {{ font-size:15px; margin:24px 0 8px; color:var(--muted); }}
.meta {{ color:var(--muted); font-size:13px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-top:16px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px; }}
.card .n {{ font-size:22px; font-weight:600; }} .card .l {{ color:var(--muted); font-size:13px; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:16px; }}
.panel {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px; }}
.row {{ display:grid; grid-template-columns:120px 1fr 48px; gap:8px; align-items:center; margin:4px 0; }}
.k {{ overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }} .v {{ text-align:right; }}
.bar {{ background:var(--line); border-radius:4px; height:10px; }}
.bar i {{ display:block; height:10px; border-radius:4px; background:var(--accent); }}
.empty {{ color:var(--muted); }} .warn {{ color:var(--warn); }}
a {{ color:var(--accent); }}
</style></head><body><main>
<h1>Gateway paneli</h1>
<div class="meta">Politika sürümü: {html.escape(policy.version)} · Kayıt saklama: {gateway.config.retention_days} gün ·
Kayıt: {html.escape(storage_location)} · İçerik: {"maskeli" if gateway.config.store_content == "masked" else "saklanmıyor"}</div>
{warn}
<div class="cards">{card_html}</div>
<div class="grid">
<div><h2>Kararlar</h2><div class="panel">{_bars(total["by_decision"])}</div></div>
<div><h2>Model dağılımı</h2><div class="panel">{_bars(total["by_model"])}</div></div>
<div><h2>Bulunan kişisel veri türleri</h2><div class="panel">{_bars(total["by_entity"])}</div></div>
<div><h2>Uygulamalar</h2><div class="panel">{_bars(total["by_app"])}</div></div>
</div>
<h2>Dışa aktarım</h2>
<p><a href="/admin/export.csv">Tüm kayıtlar (CSV, maskeli)</a> · <a href="/admin/api/stats">JSON</a></p>
</main></body></html>"""


# --------------------------------------------------------------------------- server


def make_server(gateway: Gateway, host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
    handler = type("BoundGatewayHandler", (GatewayHandler,), {"gateway": gateway})
    server = ThreadingHTTPServer((host or gateway.config.host, gateway.config.port if port is None else port), handler)
    server.daemon_threads = True
    return server


def start_retention_job(gateway: Gateway, interval_s: float = 3600) -> threading.Event:
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            gateway.storage.purge()
            stop.wait(interval_s)

    threading.Thread(target=loop, name="vgw-retention", daemon=True).start()
    return stop

