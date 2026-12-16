"""Request log storage.

Content is stored masked (every recognized entity replaced, independent of policy) or
not at all. Writes go through a background thread so they do not add to request
latency.
"""

from __future__ import annotations

import csv
import io
import json
import os
import queue
import sqlite3
import statistics
import ssl
import sys
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    app TEXT NOT NULL,
    key_id TEXT,
    user_id TEXT,
    endpoint TEXT NOT NULL,
    requested_model TEXT,
    routed_model TEXT,
    location TEXT,
    decision TEXT NOT NULL,
    reasons TEXT,
    entities TEXT,
    status INTEGER NOT NULL,
    error TEXT,
    stream INTEGER NOT NULL DEFAULT 0,
    request_masked TEXT,
    response_masked TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    latency_total_ms REAL,
    latency_gateway_ms REAL,
    policy_version TEXT,
    attempts TEXT
);
CREATE INDEX IF NOT EXISTS requests_ts ON requests (ts);
"""

COLUMNS = (
    "id", "ts", "app", "key_id", "user_id", "endpoint", "requested_model", "routed_model", "location",
    "decision", "reasons", "entities", "status", "error", "stream", "request_masked",
    "response_masked", "prompt_tokens", "completion_tokens", "latency_total_ms",
    "latency_gateway_ms", "policy_version", "attempts",
)

_STOP = object()
_JSON_COLUMNS = ("reasons", "entities", "attempts")
_INTEGER_COLUMNS = {"status", "stream", "prompt_tokens", "completion_tokens"}
_FLOAT_COLUMNS = {"latency_total_ms", "latency_gateway_ms"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _record_row(record: dict) -> dict:
    row = dict.fromkeys(COLUMNS)
    row.update({key: value for key, value in record.items() if key in row})
    for key in _JSON_COLUMNS:
        if row[key] is not None and not isinstance(row[key], str):
            row[key] = json.dumps(row[key], ensure_ascii=False, sort_keys=True)
    return row


class BaseStorage(ABC):
    def __init__(self, retention_days: int = 90):
        self.retention_days = retention_days
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._writer = threading.Thread(target=self._write_loop, name="vgw-log-writer", daemon=True)
        self._writer.start()

    def log(self, record: dict) -> None:
        self._queue.put(record)

    def _write_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                if isinstance(item, threading.Event):
                    item.set()
                    continue
                request_id = item.get("id") if isinstance(item, dict) else None
                try:
                    row = _record_row(item)
                except Exception as exc:
                    self._warn_write_failure(request_id, exc)
                    continue
                try:
                    self._write_row(row)
                except Exception:
                    try:
                        self._reconnect()
                        self._write_row(row)
                    except Exception as exc:
                        self._warn_write_failure(request_id, exc)
            finally:
                self._queue.task_done()

    @staticmethod
    def _warn_write_failure(request_id, exc: Exception) -> None:
        safe_id = str(request_id).replace("\r", "").replace("\n", "")
        print(
            f"warning: request log write failed for id={safe_id} ({type(exc).__name__})",
            file=sys.stderr,
            flush=True,
        )

    def flush(self, timeout: float = 5.0) -> None:
        done = threading.Event()
        self._queue.put(done)
        done.wait(timeout)

    def close(self) -> None:
        self.flush()
        self._queue.put(_STOP)
        self._writer.join(timeout=5)
        self._close_connection()

    # A server-side database (PostgreSQL) can drop the connection between requests; reads then reconnect once.
    _reconnect_on_read = False

    def _locked(self, operation):
        try:
            with self._lock:
                return operation()
        except Exception:
            if not self._reconnect_on_read:
                raise
            self._reconnect()
            with self._lock:
                return operation()

    def purge(self, now: datetime | None = None) -> int:
        cutoff = iso((now or utc_now()) - timedelta(days=self.retention_days))
        return self._locked(lambda: self._purge(cutoff))

    def rows(self, since: str | None = None, until: str | None = None) -> list[dict]:
        return self._locked(lambda: self._select_rows(since, until))

    def export_csv(self, since: str | None = None, until: str | None = None) -> str:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=COLUMNS)
        writer.writeheader()
        for row in self.rows(since, until):
            writer.writerow(row)
        return buf.getvalue()

    def stats(self, since: str | None = None) -> dict:
        rows = self.rows(since)
        by_decision: dict[str, int] = {}
        by_model: dict[str, int] = {}
        by_entity: dict[str, int] = {}
        by_app: dict[str, int] = {}
        gateway_ms = []
        errors = 0
        for row in rows:
            by_decision[row["decision"]] = by_decision.get(row["decision"], 0) + 1
            if row["routed_model"]:
                by_model[row["routed_model"]] = by_model.get(row["routed_model"], 0) + 1
            by_app[row["app"]] = by_app.get(row["app"], 0) + 1
            for etype, count in json.loads(row["entities"] or "{}").items():
                by_entity[etype] = by_entity.get(etype, 0) + count
            if row["latency_gateway_ms"] is not None:
                gateway_ms.append(row["latency_gateway_ms"])
            if row["status"] >= 400 and row["decision"] != "block":
                errors += 1
        return {
            "total": len(rows),
            "blocked": by_decision.get("block", 0),
            "errors": errors,
            "by_decision": by_decision,
            "by_model": by_model,
            "by_entity": by_entity,
            "by_app": by_app,
            "gateway_ms_median": statistics.median(gateway_ms) if gateway_ms else None,
            "first_ts": rows[0]["ts"] if rows else None,
            "last_ts": rows[-1]["ts"] if rows else None,
        }

    @abstractmethod
    def _write_row(self, row: dict) -> None:
        raise NotImplementedError

    @abstractmethod
    def _reconnect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def _purge(self, cutoff: str) -> int:
        raise NotImplementedError

    @abstractmethod
    def _select_rows(self, since: str | None, until: str | None) -> list[dict]:
        raise NotImplementedError

    @abstractmethod
    def _close_connection(self) -> None:
        raise NotImplementedError


class SQLiteStorage(BaseStorage):
    def __init__(self, path: str, retention_days: int = 90):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._conn = self._connect()
        self._initialize_schema()
        super().__init__(retention_days)

    def _connect(self):
        return sqlite3.connect(self.path, check_same_thread=False)

    def _initialize_schema(self) -> None:
        self._conn.executescript(SCHEMA)
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(requests)")}
        if "attempts" not in columns:
            self._conn.execute("ALTER TABLE requests ADD COLUMN attempts TEXT")
        if "key_id" not in columns:
            self._conn.execute("ALTER TABLE requests ADD COLUMN key_id TEXT")
        self._conn.commit()
        self._conn.execute(
            "PRAGMA journal_mode=WAL" if self.path != ":memory:" else "PRAGMA journal_mode=MEMORY"
        )

    def _reconnect(self) -> None:
        if self.path == ":memory:":
            return  # a new in-memory connection would be an empty database
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = self._connect()
            self._initialize_schema()

    def _write_row(self, row: dict) -> None:
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO requests ({', '.join(COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in COLUMNS)})",
                [row[column] for column in COLUMNS],
            )
            self._conn.commit()

    def _purge(self, cutoff: str) -> int:
        cur = self._conn.execute("DELETE FROM requests WHERE ts < ?", (cutoff,))
        self._conn.commit()
        return cur.rowcount

    def _select_rows(self, since: str | None, until: str | None) -> list[dict]:
        sql, params = "SELECT * FROM requests WHERE 1=1", []
        if since:
            sql += " AND ts >= ?"
            params.append(since)
        if until:
            sql += " AND ts < ?"
            params.append(until)
        self._conn.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in self._conn.execute(sql + " ORDER BY ts", params).fetchall()]
        finally:
            self._conn.row_factory = None

    def _close_connection(self) -> None:
        with self._lock:
            self._conn.close()


def _parse_postgres_dsn(dsn: str) -> tuple[dict, str | None, str]:
    try:
        parsed = urlsplit(dsn)
        if parsed.scheme != "postgresql" or not parsed.hostname:
            raise ValueError
        database = unquote(parsed.path.lstrip("/"))
        if not database:
            raise ValueError
        port = parsed.port if parsed.port is not None else 5432
        sslmode_values = parse_qs(parsed.query, keep_blank_values=True).get("sslmode", [])
        if len(sslmode_values) > 1:
            raise ValueError
        sslmode = sslmode_values[0] if sslmode_values else ""
        if sslmode not in ("", "disable", "require", "verify-full"):
            raise ValueError
        ssl_context = None
        if sslmode in ("require", "verify-full"):
            ssl_context = ssl.create_default_context()
            if sslmode == "require":
                ssl_context.check_hostname = False
                ssl_context.verify_mode = ssl.CERT_NONE
        params = {
            "user": unquote(parsed.username or ""),
            "password": unquote(parsed.password or ""),
            "host": parsed.hostname,
            "port": port,
            "database": database,
        }
        return params, ssl_context, f"{parsed.hostname}:{port}/{database}"
    except (ValueError, UnicodeError):
        raise ValueError("invalid PostgreSQL DSN or sslmode") from None


_POSTGRES_TYPES = {
    "id": "TEXT PRIMARY KEY",
    "ts": "TEXT NOT NULL",
    "app": "TEXT NOT NULL",
    "key_id": "TEXT",
    "user_id": "TEXT",
    "endpoint": "TEXT NOT NULL",
    "requested_model": "TEXT",
    "routed_model": "TEXT",
    "location": "TEXT",
    "decision": "TEXT NOT NULL",
    "reasons": "TEXT",
    "entities": "TEXT",
    "status": "INTEGER NOT NULL",
    "error": "TEXT",
    "stream": "INTEGER NOT NULL DEFAULT 0",
    "request_masked": "TEXT",
    "response_masked": "TEXT",
    "prompt_tokens": "INTEGER",
    "completion_tokens": "INTEGER",
    "latency_total_ms": "DOUBLE PRECISION",
    "latency_gateway_ms": "DOUBLE PRECISION",
    "policy_version": "TEXT",
    "attempts": "TEXT",
}


class PostgresStorage(BaseStorage):
    _reconnect_on_read = True

    def __init__(self, dsn: str, retention_days: int = 90):
        _require_pg8000()
        self._connection_params, self._ssl_context, self._location = _parse_postgres_dsn(dsn)
        try:
            self._conn = self._connect()
            self._initialize_schema()
        except Exception as exc:
            conn = getattr(self, "_conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            raise RuntimeError(
                f"PostgreSQL storage initialization failed at {self._location} ({type(exc).__name__})"
            ) from None
        super().__init__(retention_days)

    def _connect(self):
        pg8000 = _require_pg8000()
        return pg8000.native.Connection(**self._connection_params, ssl_context=self._ssl_context)

    def _initialize_schema(self) -> None:
        columns = ",\n    ".join(f"{name} {_POSTGRES_TYPES[name]}" for name in COLUMNS)
        self._conn.run(f"CREATE TABLE IF NOT EXISTS requests (\n    {columns}\n)")
        self._conn.run("ALTER TABLE requests ADD COLUMN IF NOT EXISTS attempts TEXT")
        self._conn.run("ALTER TABLE requests ADD COLUMN IF NOT EXISTS key_id TEXT")
        self._conn.run("CREATE INDEX IF NOT EXISTS requests_ts ON requests (ts)")

    def _reconnect(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
            try:
                self._conn = self._connect()
            except Exception as exc:
                raise RuntimeError(f"PostgreSQL reconnect failed ({type(exc).__name__})") from None

    def _write_row(self, row: dict) -> None:
        names = ", ".join(COLUMNS)
        # Prefixed parameter names: Connection.run() has its own keyword arguments (e.g. "stream", "types"),
        # which would otherwise swallow the columns of the same name.
        params = ", ".join(f":p_{column}" for column in COLUMNS)
        updates = ", ".join(f"{column} = EXCLUDED.{column}" for column in COLUMNS)
        with self._lock:
            self._conn.run(
                f"INSERT INTO requests ({names}) VALUES ({params}) "
                f"ON CONFLICT (id) DO UPDATE SET {updates}",
                **{f"p_{column}": row[column] for column in COLUMNS},
            )

    def _purge(self, cutoff: str) -> int:
        result = self._conn.run(
            "DELETE FROM requests WHERE ts < :cutoff RETURNING id",
            cutoff=cutoff,
        )
        return len(result or ())

    def _select_rows(self, since: str | None, until: str | None) -> list[dict]:
        sql, params = "SELECT " + ", ".join(COLUMNS) + " FROM requests WHERE TRUE", {}
        if since:
            sql += " AND ts >= :since"
            params["since"] = since
        if until:
            sql += " AND ts < :until"
            params["until"] = until
        result = self._conn.run(sql + " ORDER BY ts", **params)
        records = [dict(zip(COLUMNS, values)) for values in (result or ())]
        for row in records:
            for column in _INTEGER_COLUMNS:
                if row[column] is not None:
                    row[column] = int(row[column])
            for column in _FLOAT_COLUMNS:
                if row[column] is not None:
                    row[column] = float(row[column])
            for column in COLUMNS:
                if row[column] is not None and column not in _INTEGER_COLUMNS | _FLOAT_COLUMNS:
                    row[column] = str(row[column])
        return records

    def _close_connection(self) -> None:
        with self._lock:
            self._conn.close()


def open_storage(config) -> BaseStorage:
    if config.storage_backend == "sqlite":
        return SQLiteStorage(config.db_path, config.retention_days)
    if config.storage_backend == "postgres":
        dsn = os.environ.get(config.storage_dsn_env, "")
        if not dsn:
            raise ValueError(
                f"storage.backend = 'postgres' needs environment variable "
                f"{config.storage_dsn_env!r} to contain the DSN"
            )
        return PostgresStorage(dsn, config.retention_days)
    raise ValueError(f"unsupported storage backend: {config.storage_backend}")


def _require_pg8000():
    try:
        import pg8000.native
    except ImportError:
        raise ImportError(
            "storage.backend = 'postgres' needs the pg8000 package (pip install pg8000)"
        ) from None
    return pg8000


Storage = SQLiteStorage
