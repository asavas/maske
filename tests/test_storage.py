import contextlib
import csv
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from helpers import GatewayFixture
from maske.config import parse_config
from maske.storage import COLUMNS, SCHEMA, PostgresStorage, SQLiteStorage, _parse_postgres_dsn
from maske.storage import open_storage

POSTGRES_DSN = os.environ.get("MASKE_TEST_POSTGRES_DSN", "")
HAVE_POSTGRES = bool(POSTGRES_DSN and importlib.util.find_spec("pg8000"))


def sample_record(request_id="request-1", **changes):
    record = {
        "id": request_id,
        "ts": "2026-01-02T03:04:05.000+00:00",
        "app": "sample",
        "user_id": "user-1",
        "endpoint": "chat",
        "requested_model": "model-a",
        "routed_model": "model-a",
        "location": "external",
        "decision": "allow",
        "reasons": ["test"],
        "entities": {"IBAN": 2},
        "status": 200,
        "error": None,
        "stream": 0,
        "request_masked": "masked input",
        "response_masked": "masked output",
        "prompt_tokens": 10,
        "completion_tokens": 4,
        "latency_total_ms": 12.5,
        "latency_gateway_ms": 2.5,
        "policy_version": "test-1",
        "attempts": [{"model": "model-a", "status": 200}],
    }
    record.update(changes)
    return record


class StorageBehaviorMixin:
    def setUp(self):
        self.storage = self.make_storage()

    def tearDown(self):
        if self.storage is not None:
            self.storage.close()

    def test_log_flush_rows_and_json_values(self):
        self.storage.log(sample_record())
        self.storage.flush()
        row = self.storage.rows()[0]

        self.assertEqual(row["id"], "request-1")
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["latency_gateway_ms"], 2.5)
        self.assertEqual(json.loads(row["reasons"]), ["test"])
        self.assertEqual(json.loads(row["entities"]), {"IBAN": 2})
        self.assertEqual(json.loads(row["attempts"]), [{"model": "model-a", "status": 200}])
        self.assertIsInstance(row["stream"], int)

    def test_upsert_updates_row_with_same_id(self):
        self.storage.log(sample_record())
        self.storage.log(sample_record(status=503, decision="error", app="updated"))
        self.storage.flush()
        rows = self.storage.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["status"], rows[0]["decision"], rows[0]["app"]), (503, "error", "updated"))

    def test_purge_removes_records_older_than_retention(self):
        now = datetime(2026, 1, 10, tzinfo=timezone.utc)
        old = (now - timedelta(days=31)).isoformat(timespec="milliseconds")
        fresh = (now - timedelta(days=29)).isoformat(timespec="milliseconds")
        self.storage.log(sample_record("old", ts=old))
        self.storage.log(sample_record("fresh", ts=fresh))
        self.storage.flush()

        self.assertEqual(self.storage.purge(now), 1)
        self.assertEqual([row["id"] for row in self.storage.rows()], ["fresh"])

    def test_csv_header_uses_column_order(self):
        self.storage.log(sample_record())
        self.storage.flush()
        rows = list(csv.reader(io.StringIO(self.storage.export_csv())))
        self.assertEqual(tuple(rows[0]), COLUMNS)
        self.assertEqual(len(rows[1]), len(COLUMNS))

    def test_stats_counts(self):
        self.storage.log(sample_record("allowed"))
        self.storage.log(sample_record(
            "blocked", decision="block", status=403, entities={"TCKN": 1},
            latency_gateway_ms=4.5,
        ))
        self.storage.log(sample_record("failed", decision="allow", status=500, latency_gateway_ms=7.5))
        self.storage.flush()

        stats = self.storage.stats()
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["blocked"], 1)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["by_decision"], {"allow": 2, "block": 1})
        self.assertEqual(stats["by_entity"], {"IBAN": 4, "TCKN": 1})
        self.assertEqual(stats["gateway_ms_median"], 4.5)

    def test_writer_survives_failed_record_and_logs_one_content_free_warning(self):
        original_write = self.storage._write_row

        def fail_first_record(row):
            if row["id"] == "discarded":
                raise OSError("sensitive content must not be logged")
            return original_write(row)

        stderr = io.StringIO()
        with patch.object(self.storage, "_write_row", side_effect=fail_first_record), \
                contextlib.redirect_stderr(stderr):
            self.storage.log(sample_record("discarded", request_masked="private payload"))
            self.storage.log(sample_record("retained"))
            self.storage.flush()

        warning = stderr.getvalue()
        self.assertEqual(warning.count("warning:"), 1)
        self.assertIn("id=discarded", warning)
        self.assertIn("OSError", warning)
        self.assertNotIn("sensitive content", warning)
        self.assertNotIn("private payload", warning)
        self.assertTrue(self.storage._writer.is_alive())
        self.assertEqual([row["id"] for row in self.storage.rows()], ["retained"])


class SQLiteStorageTest(StorageBehaviorMixin, unittest.TestCase):
    def make_storage(self):
        self.tmp = tempfile.TemporaryDirectory()
        return SQLiteStorage(os.path.join(self.tmp.name, "requests.sqlite3"), retention_days=30)

    def tearDown(self):
        super().tearDown()
        self.tmp.cleanup()

    def test_legacy_schema_adds_attempts_column(self):
        self.storage.close()
        connection = sqlite3.connect(self.storage.path)
        connection.executescript(SCHEMA.replace(",\n    attempts TEXT", ""))
        connection.close()

        self.storage = SQLiteStorage(self.storage.path)
        columns = {row[1] for row in self.storage._conn.execute("PRAGMA table_info(requests)")}
        self.assertIn("attempts", columns)


@unittest.skipUnless(HAVE_POSTGRES, "requires MASKE_TEST_POSTGRES_DSN and pg8000")
class PostgresStorageTest(StorageBehaviorMixin, unittest.TestCase):
    def make_storage(self):
        storage = PostgresStorage(POSTGRES_DSN, retention_days=30)
        storage._conn.run("TRUNCATE requests")
        return storage

    def test_legacy_schema_adds_attempts_column(self):
        self.storage.close()
        setup = PostgresStorage(POSTGRES_DSN)
        setup._conn.run("ALTER TABLE requests DROP COLUMN IF EXISTS attempts")
        setup._conn.run("ALTER TABLE requests DROP COLUMN IF EXISTS key_id")
        setup.close()

        self.storage = PostgresStorage(POSTGRES_DSN)
        columns = self.storage._conn.run(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'requests'"
        )
        self.assertTrue({"attempts", "key_id"}.issubset({row[0] for row in columns}))

    def test_gateway_chat_request_is_written_to_postgres(self):
        fixture = GatewayFixture(storage=self.storage)
        try:
            status, _, _ = fixture.chat("hello")
            self.assertEqual(status, 200)
            fixture.storage.flush()
            self.assertEqual(len(fixture.storage.rows()), 1)
            self.assertEqual(fixture.storage.rows()[0]["endpoint"], "chat")
        finally:
            fixture.close()
            self.storage = None


class PostgresDsnTest(unittest.TestCase):
    def test_dsn_credentials_are_url_decoded(self):
        params, ssl_context, location = _parse_postgres_dsn(
            "postgresql://user%40name:p%40ss%3Aword@db.example:5433/logs"
        )
        self.assertEqual(params, {
            "user": "user@name", "password": "p@ss:word", "host": "db.example",
            "port": 5433, "database": "logs",
        })
        self.assertIsNone(ssl_context)
        self.assertEqual(location, "db.example:5433/logs")

    def test_ssl_modes(self):
        _, disabled, _ = _parse_postgres_dsn("postgresql://user:pass@localhost/db?sslmode=disable")
        self.assertIsNone(disabled)

        _, required, _ = _parse_postgres_dsn("postgresql://user:pass@localhost/db?sslmode=require")
        self.assertFalse(required.check_hostname)
        self.assertEqual(required.verify_mode, 0)

        _, verified, _ = _parse_postgres_dsn("postgresql://user:pass@localhost/db?sslmode=verify-full")
        self.assertTrue(verified.check_hostname)
        self.assertNotEqual(verified.verify_mode, 0)

    def test_invalid_sslmode_does_not_expose_password(self):
        password = "secret-password"
        with self.assertRaises(ValueError) as raised:
            _parse_postgres_dsn(f"postgresql://user:{password}@localhost/db?sslmode=allow")
        self.assertNotIn(password, str(raised.exception))

    def test_connection_error_does_not_expose_password(self):
        password = "secret-password"
        with patch("maske.storage._require_pg8000"), \
                patch.object(PostgresStorage, "_connect", side_effect=RuntimeError(password)):
            with self.assertRaises(RuntimeError) as raised:
                PostgresStorage(f"postgresql://user:{password}@localhost/db")
        self.assertNotIn(password, str(raised.exception))

    def test_postgres_requires_a_non_empty_environment_dsn(self):
        config = parse_config({"storage": {"backend": "postgres"}})
        with patch.dict(os.environ, {"MASKE_POSTGRES_DSN": ""}):
            with self.assertRaisesRegex(ValueError, "needs environment variable"):
                open_storage(config)

    @unittest.skipIf(importlib.util.find_spec("pg8000"), "pg8000 is installed")
    def test_missing_pg8000_has_install_guidance(self):
        config = parse_config({"storage": {"backend": "postgres"}})
        with patch.dict(os.environ, {"MASKE_POSTGRES_DSN": "postgresql://user:pass@localhost/db"}):
            with self.assertRaisesRegex(
                ImportError,
                r"storage\.backend = 'postgres' needs the pg8000 package \(pip install pg8000\)",
            ):
                open_storage(config)


if __name__ == "__main__":
    unittest.main()
