from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .models import Itinerary

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',   -- running | ok | parcial | falhou | ignorada
    trigger TEXT,
    api_calls INTEGER NOT NULL DEFAULT 0,
    found INTEGER NOT NULL DEFAULT 0,
    message TEXT
);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    itin_key TEXT NOT NULL,
    label TEXT NOT NULL,
    airlines TEXT NOT NULL,
    airline_codes TEXT NOT NULL,
    stops_out INTEGER,
    stops_back INTEGER,
    duration_out INTEGER,
    duration_back INTEGER,
    price_total REAL NOT NULL,
    price_pp REAL NOT NULL,
    price_bag_pp REAL NOT NULL,
    currency TEXT NOT NULL,
    complete INTEGER NOT NULL,
    baggage TEXT NOT NULL,
    fare_name TEXT,
    validated INTEGER NOT NULL,
    validation_note TEXT,
    seller TEXT,
    booking_url TEXT,
    separate_tickets INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_run ON observations(run_id);
CREATE INDEX IF NOT EXISTS idx_obs_key ON observations(itin_key);
CREATE TABLE IF NOT EXISTS source_status (
    source TEXT PRIMARY KEY,
    last_attempt TEXT,
    last_success TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    stale_notified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS api_usage (
    month TEXT NOT NULL,
    source TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (month, source)
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    run_id INTEGER,
    type TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    itin_key TEXT,
    price_pp REAL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    data TEXT NOT NULL,
    channels TEXT NOT NULL DEFAULT '[]',
    delivery TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_alert_key ON alerts(dedupe_key);
CREATE TABLE IF NOT EXISTS insights (
    run_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    run_id INTEGER,
    level TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


def parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self):
        try:
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    # ---- execuções -------------------------------------------------------
    def start_run(self, trigger: str, started_at: str | None = None) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO runs(started_at, trigger) VALUES (?, ?)", (started_at or now_iso(), trigger))
            return cur.lastrowid

    def finish_run(self, run_id: int, status: str, api_calls: int, found: int, message: str = "") -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE runs SET finished_at=?, status=?, api_calls=?, found=?, message=? WHERE id=?",
                (now_iso(), status, api_calls, found, message, run_id),
            )

    def last_successful_run(self):
        return self.conn.execute(
            "SELECT * FROM runs WHERE status IN ('ok','parcial') ORDER BY id DESC LIMIT 1"
        ).fetchone()

    def log(self, level: str, message: str, run_id: int | None = None) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO logs(at, run_id, level, message) VALUES (?,?,?,?)", (now_iso(), run_id, level, message))

    # ---- observações -----------------------------------------------------
    def add_observation(self, run_id: int, it: Itinerary, observed_at: str | None = None) -> None:
        out = it.legs[0] if it.legs else None
        back = it.legs[1] if len(it.legs) > 1 else None
        with self.tx() as c:
            c.execute(
                """INSERT INTO observations(run_id, observed_at, source, kind, itin_key, label, airlines, airline_codes,
                   stops_out, stops_back, duration_out, duration_back, price_total, price_pp, price_bag_pp, currency,
                   complete, baggage, fare_name, validated, validation_note, seller, booking_url, separate_tickets, data)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, observed_at or now_iso(), it.source, it.kind, it.key, it.label,
                    json.dumps(it.airlines, ensure_ascii=False), json.dumps(it.airline_codes),
                    out.stops if out else None, back.stops if back else None,
                    out.duration_min if out else None, back.duration_min if back else None,
                    it.price_total, it.price_per_person, it.price_with_bag_per_person, it.currency,
                    int(it.complete), it.baggage, it.fare_name, int(it.validated), it.validation_note,
                    it.seller, it.booking_url, int(it.separate_tickets), it.to_json(),
                ),
            )

    def observations(self, kind: str | None = None):
        sql = "SELECT * FROM observations"
        args: tuple = ()
        if kind:
            sql += " WHERE kind=?"
            args = (kind,)
        return self.conn.execute(sql + " ORDER BY observed_at, id", args).fetchall()

    def add_insight(self, run_id: int, source: str, data: dict) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO insights(run_id, source, data) VALUES (?,?,?)", (run_id, source, json.dumps(data)))

    # ---- fontes ----------------------------------------------------------
    def source_ok(self, source: str) -> None:
        t = now_iso()
        with self.tx() as c:
            c.execute(
                """INSERT INTO source_status(source, last_attempt, last_success, consecutive_failures, stale_notified)
                   VALUES (?,?,?,0,0)
                   ON CONFLICT(source) DO UPDATE SET last_attempt=excluded.last_attempt,
                   last_success=excluded.last_success, consecutive_failures=0, stale_notified=0, last_error=NULL""",
                (source, t, t),
            )

    def source_failed(self, source: str, error: str) -> None:
        t = now_iso()
        with self.tx() as c:
            c.execute(
                """INSERT INTO source_status(source, last_attempt, last_error, consecutive_failures)
                   VALUES (?,?,?,1)
                   ON CONFLICT(source) DO UPDATE SET last_attempt=excluded.last_attempt,
                   last_error=excluded.last_error, consecutive_failures=consecutive_failures+1""",
                (source, t, error[:500]),
            )

    def mark_stale_notified(self, source: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE source_status SET stale_notified=1 WHERE source=?", (source,))

    def sources(self):
        return self.conn.execute("SELECT * FROM source_status ORDER BY source").fetchall()

    # ---- consumo de API --------------------------------------------------
    def api_calls_this_month(self, source: str, month: str) -> int:
        row = self.conn.execute("SELECT calls FROM api_usage WHERE month=? AND source=?", (month, source)).fetchone()
        return row["calls"] if row else 0

    def add_api_calls(self, source: str, month: str, n: int = 1) -> None:
        with self.tx() as c:
            c.execute(
                """INSERT INTO api_usage(month, source, calls) VALUES (?,?,?)
                   ON CONFLICT(month, source) DO UPDATE SET calls=calls+excluded.calls""",
                (month, source, n),
            )

    # ---- ajustes descobertos automaticamente -----------------------------
    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, value))

    # ---- alertas ---------------------------------------------------------
    def last_alert(self, dedupe_key: str):
        return self.conn.execute(
            "SELECT * FROM alerts WHERE dedupe_key=? ORDER BY id DESC LIMIT 1", (dedupe_key,)
        ).fetchone()

    def add_alert(self, run_id, type_, dedupe_key, itin_key, price_pp, title, body, data) -> int:
        with self.tx() as c:
            cur = c.execute(
                """INSERT INTO alerts(created_at, run_id, type, dedupe_key, itin_key, price_pp, title, body, data)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (now_iso(), run_id, type_, dedupe_key, itin_key, price_pp, title, body, json.dumps(data, ensure_ascii=False)),
            )
            return cur.lastrowid

    def set_alert_delivery(self, alert_id: int, delivery: dict) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE alerts SET channels=?, delivery=? WHERE id=?",
                (json.dumps([k for k, v in delivery.items() if v == "enviado"]), json.dumps(delivery, ensure_ascii=False), alert_id),
            )
