"""Example application: talks to models only through the gateway.

    python3 examples/demo_client.py                      # demo config, mock models
    GATEWAY_KEY=... python3 examples/demo_client.py --models yerel claude

Each message is sent to every model given; the output shows what the gateway decided
(allow, mask, route_local, block), which model answered, and the answer.
All personal data below is synthetic.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

MESSAGES = [
    "Türkiye'nin başkenti neresidir? Tek kelimeyle yanıtla.",
    "Müşterimiz Ayşe Yılmaz (ayse.yilmaz@ornek.com.tr) iade için TR33 0006 1005 1978 6457 8413 26 hesabını verdi. "
    "Ona gönderilecek kısa bir bilgilendirme e-postası yaz.",
    "T.C. kimlik numarası 10000000146 olan çalışanın izin bakiyesini sor.",
]


def call(url: str, key: str, model: str, text: str, stream: bool) -> None:
    body = {"model": model, "messages": [{"role": "user", "content": text}], "stream": stream, "max_tokens": 300}
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                 "X-Gateway-User": "demo-user"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            h = resp.headers
            print(f"  karar={h.get('X-Gateway-Decision')} model={h.get('X-Gateway-Model')} "
                  f"bulunan={h.get('X-Gateway-Entities') or '-'}")
            if stream:
                parts = []
                for raw in resp:
                    line = raw.decode().strip()
                    if line.startswith("data: ") and line != "data: [DONE]":
                        for c in json.loads(line[6:]).get("choices", []):
                            parts.append((c.get("delta") or {}).get("content") or "")
                answer = "".join(parts)
            else:
                answer = json.loads(resp.read())["choices"][0]["message"]["content"]
            print("  yanıt: " + answer.strip().replace("\n", "\n         "))
    except urllib.error.HTTPError as exc:
        h = exc.headers
        detail = json.loads(exc.read() or b"{}").get("error", {}).get("message", "")
        print(f"  HTTP {exc.code} karar={h.get('X-Gateway-Decision')}: {detail}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=os.environ.get("GATEWAY_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--key", default=os.environ.get("GATEWAY_KEY", "demo-app-key"))
    parser.add_argument("--models", nargs="+", default=["yerel", "claude"])
    parser.add_argument("--stream", action="store_true")
    args = parser.parse_args()
    for text in MESSAGES:
        print(f"\n> {text}")
        for model in args.models:
            print(f" [{model}]")
            call(args.url, args.key, model, text, args.stream)


if __name__ == "__main__":
    main()
