"""Request log in SQLite.

Content is stored masked (every recognized entity replaced, independent of policy) or
not at all. Writes go through a background thread so they do not add to request
latency. The schema uses plain SQL types so it can move to PostgreSQL unchanged.
"""

from __future__ import annotations

import csv
import io
import json
import os
import queue
import sqlite3
import statistics
import threading
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    app TEXT NOT NULL,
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
    "id", "ts", "app", "user_id", "endpoint", "requested_model", "routed_model", "location",
    "decision", "reasons", "entities", "status", "error", "stream", "request_masked",
    "response_masked", "prompt_tokens", "completion_tokens", "latency_total_ms",
    "latency_gateway_ms", "policy_version", "attempts",
)

_STOP = object()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


class Storage:
    def __init__(self, path: str, retention_days: int = 90):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.retention_days = retention_days
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.executescript(SCHEMA)
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(requests)")}
        if "attempts" not in columns:
            self._conn.execute("ALTER TABLE requests ADD COLUMN attempts TEXT")
            self._conn.commit()
        self._conn.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._writer = threading.Thread(target=self._write_loop, name="vgw-log-writer", daemon=True)
        self._writer.start()

    # ------------------------------------------------------------------ writing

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
                row = dict.fromkeys(COLUMNS)
                row.update({k: v for k, v in item.items() if k in row})
                for key in ("reasons", "entities", "attempts"):
                    if row[key] is not None and not isinstance(row[key], str):
                        row[key] = json.dumps(row[key], ensure_ascii=False, sort_keys=True)
                with self._lock:
                    self._conn.execute(
                        f"INSERT OR REPLACE INTO requests ({', '.join(COLUMNS)}) "
                        f"VALUES ({', '.join('?' for _ in COLUMNS)})",
                        [row[c] for c in COLUMNS],
                    )
                    self._conn.commit()
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 5.0) -> None:
        done = threading.Event()
        self._queue.put(done)
        done.wait(timeout)

    def close(self) -> None:
        self.flush()
        self._queue.put(_STOP)
        self._writer.join(timeout=5)
        with self._lock:
            self._conn.close()

    def purge(self, now: datetime | None = None) -> int:
        cutoff = iso((now or utc_now()) - timedelta(days=self.retention_days))
        with self._lock:
            cur = self._conn.execute("DELETE FROM requests WHERE ts < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount

    # ------------------------------------------------------------------ reading

    def _query(self, sql: str, params=()) -> list[sqlite3.Row]:
        with self._lock:
            self._conn.row_factory = sqlite3.Row
            try:
                return self._conn.execute(sql, params).fetchall()
            finally:
                self._conn.row_factory = None

    def rows(self, since: str | None = None, until: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM requests WHERE 1=1", []
        if since:
            sql += " AND ts >= ?"
            params.append(since)
        if until:
            sql += " AND ts < ?"
            params.append(until)
        return [dict(r) for r in self._query(sql + " ORDER BY ts", params)]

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
        for r in rows:
            by_decision[r["decision"]] = by_decision.get(r["decision"], 0) + 1
            if r["routed_model"]:
                by_model[r["routed_model"]] = by_model.get(r["routed_model"], 0) + 1
            by_app[r["app"]] = by_app.get(r["app"], 0) + 1
            for etype, n in json.loads(r["entities"] or "{}").items():
                by_entity[etype] = by_entity.get(etype, 0) + n
            if r["latency_gateway_ms"] is not None:
                gateway_ms.append(r["latency_gateway_ms"])
            if r["status"] >= 400 and r["decision"] != "block":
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
