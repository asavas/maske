"""Command line: python3 -m maske <command>"""

from __future__ import annotations

import argparse
import json
import signal
import sys

from . import __version__


def cmd_serve(args) -> int:
    from .config import load_config
    from .core import Gateway
    from .server import make_server, start_retention_job
    from .telemetry import TelemetryConfigError

    config = load_config(args.config)
    try:
        gateway = Gateway(config)
    except TelemetryConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    server = make_server(gateway, args.host, args.port)
    stop_retention = start_retention_job(gateway)
    host, port = server.server_address[:2]
    log_location = "PostgreSQL" if config.storage_backend == "postgres" else config.db_path
    print(f"Maske {__version__} listening on http://{host}:{port} "
          f"(policy: {config.policy_path}, log: {log_location})", flush=True)
    if gateway.telemetry.enabled:
        print(f"telemetry: OTLP {gateway.telemetry.protocol} -> {gateway.telemetry.destination}", flush=True)

    def shutdown(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_retention.set()
        server.server_close()
        gateway.close()
    return 0


def cmd_keygen(args) -> int:
    from .config import new_key

    key, digest = new_key(args.prefix)
    print(f"key        = {key}")
    print(f"key_sha256 = \"{digest}\"")
    print("Put key_sha256 in the config file; give the key to the application. The key is not stored anywhere.",
          file=sys.stderr)
    return 0


def cmd_check(args) -> int:
    from .config import ConfigError, load_config
    from .policy import PolicyError, load_policy

    try:
        config = load_config(args.config)
        load_policy(config.policy_path, config.model_locations)
    except (ConfigError, PolicyError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {len(config.models)} models, {len(config.apps)} apps, policy {config.policy_path}")
    return 0


def cmd_scan(args) -> int:
    from .recognizers import detect

    text = args.text if args.text is not None else sys.stdin.read()
    for e in detect(text):
        print(f"{e.type:7} {e.score:.2f}  {e.start}-{e.end}  {e.text}")
    return 0


def cmd_evaluate(args) -> int:
    from .evaluate import report_markdown, run

    report = report_markdown(run(args.n, args.seed))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"written: {args.out}")
    else:
        print(report)
    return 0


def _storage(config_path: str):
    from .config import load_config
    from .storage import open_storage

    config = load_config(config_path)
    return open_storage(config)


def cmd_export(args) -> int:
    storage = _storage(args.config)
    data = storage.export_csv(args.since, args.until)
    storage.close()
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        print(f"written: {args.out}")
    else:
        sys.stdout.write(data)
    return 0


def cmd_purge(args) -> int:
    storage = _storage(args.config)
    n = storage.purge()
    storage.close()
    print(f"deleted {n} log rows older than {storage.retention_days} days")
    return 0


def cmd_stats(args) -> int:
    storage = _storage(args.config)
    print(json.dumps(storage.stats(args.since), indent=2, ensure_ascii=False))
    storage.close()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m maske", description="Maske")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="run the gateway")
    p.add_argument("--config", default="config/gateway.toml")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("keygen", help="create an application or admin key and its hash")
    p.add_argument("--prefix", default="vgw")
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("check", help="validate the config and policy files")
    p.add_argument("--config", default="config/gateway.toml")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("scan", help="show the personal data found in a text (argument or stdin)")
    p.add_argument("text", nargs="?")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("evaluate", help="recall and false-alarm report on synthetic data (M1)")
    p.add_argument("--n", type=int, default=2000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out")
    p.set_defaults(func=cmd_evaluate)

    for name, func, helptext in (("export", cmd_export, "export the request log as CSV"),
                                 ("purge", cmd_purge, "delete log rows older than the retention period"),
                                 ("stats", cmd_stats, "print log statistics as JSON")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--config", default="config/gateway.toml")
        if name in ("export", "stats"):
            p.add_argument("--since")
        if name == "export":
            p.add_argument("--until")
            p.add_argument("--out")
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
