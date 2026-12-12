"""SQLite store (data/pia.db): last action per ticker, Monitor run log, move explanations.

stdlib sqlite3 in WAL mode so pia web, pia bot and one-shot pia monitor runs can share
the data volume safely. Calls are short and local, so they run inline.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime

from pia.config import PROJECT_ROOT
from pia.models import Action, ActionCall

DB_PATH = PROJECT_ROOT / "data" / "pia.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    ticker      TEXT PRIMARY KEY,
    action      TEXT NOT NULL,
    confidence  TEXT NOT NULL,
    score       REAL NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    run_type    TEXT NOT NULL,
    skipped     INTEGER NOT NULL,
    notified    INTEGER NOT NULL,
    changed     TEXT NOT NULL,
    digest      TEXT
);
CREATE TABLE IF NOT EXISTS move_explanations (
    ticker      TEXT NOT NULL,
    day         TEXT NOT NULL,
    payload     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (ticker, day)
);
"""


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        with conn:  # commit / rollback
            yield conn
    finally:
        conn.close()


def last_actions() -> dict[str, Action]:
    with _connect() as conn:
        rows = conn.execute("SELECT ticker, action FROM actions").fetchall()
    return {ticker: action for ticker, action in rows}


def record_run(
    *,
    run_type: str,
    calls: Iterable[ActionCall],
    skipped: bool,
    notified: bool,
    changed: Mapping[str, Action],
    digest: str | None,
) -> None:
    """Upsert the latest action per ticker (unless skipped) and log the run."""
    now = datetime.now(UTC).isoformat()
    with _connect() as conn:
        if not skipped:
            conn.executemany(
                "INSERT INTO actions (ticker, action, confidence, score, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(ticker) DO UPDATE SET action=excluded.action, confidence=excluded.confidence, "
                "score=excluded.score, updated_at=excluded.updated_at",
                [(c.ticker, c.action, c.confidence, c.score, now) for c in calls],
            )
        conn.execute(
            "INSERT INTO runs (ts, run_type, skipped, notified, changed, digest) VALUES (?, ?, ?, ?, ?, ?)",
            (now, run_type, int(skipped), int(notified), json.dumps(dict(changed)), digest),
        )


def get_move_explanation(ticker: str, day: str) -> tuple[dict, datetime] | None:
    """Cached explanation payload and when it was stored, or None."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT payload, created_at FROM move_explanations WHERE ticker = ? AND day = ?", (ticker, day)
        ).fetchone()
    if row is None:
        return None
    return json.loads(row[0]), datetime.fromisoformat(row[1])


def put_move_explanation(ticker: str, day: str, payload: Mapping) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO move_explanations (ticker, day, payload, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(ticker, day) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at",
            (ticker, day, json.dumps(dict(payload)), datetime.now(UTC).isoformat()),
        )
