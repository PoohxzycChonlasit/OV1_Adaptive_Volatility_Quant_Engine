from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class RuntimeStoreError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    occurred_at_utc: str
    level: str
    kind: str
    message: str


class RuntimeStore:
    """Small SQLite store for the latest owner-runtime snapshot and event history."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        try:
            with self._connect() as connection:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS runtime_snapshot (
                           singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                           payload TEXT NOT NULL
                       )"""
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS runtime_events (
                           event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                           occurred_at_utc TEXT NOT NULL,
                           level TEXT NOT NULL,
                           kind TEXT NOT NULL,
                           message TEXT NOT NULL
                       )"""
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS runtime_events_time "
                    "ON runtime_events(event_id DESC)"
                )
        except sqlite3.Error as exc:
            raise RuntimeStoreError("runtime database could not be initialized") from exc

    def load_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            try:
                with self._connect() as connection:
                    row = connection.execute(
                        "SELECT payload FROM runtime_snapshot WHERE singleton = 1"
                    ).fetchone()
            except sqlite3.Error as exc:
                raise RuntimeStoreError("runtime snapshot could not be read") from exc
        if row is None:
            return None
        try:
            payload = json.loads(row[0])
        except (json.JSONDecodeError, TypeError) as exc:
            raise RuntimeStoreError("runtime snapshot is invalid JSON") from exc
        if not isinstance(payload, dict):
            raise RuntimeStoreError("runtime snapshot has an invalid shape")
        return payload

    def save_snapshot(self, payload: dict[str, object], event: RuntimeEvent | None = None) -> None:
        try:
            serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise RuntimeStoreError("runtime snapshot contains unsupported values") from exc
        with self._lock:
            try:
                with self._connect() as connection:
                    connection.execute(
                        """INSERT INTO runtime_snapshot(singleton, payload) VALUES (1, ?)
                           ON CONFLICT(singleton) DO UPDATE SET payload = excluded.payload""",
                        (serialized,),
                    )
                    if event is not None:
                        connection.execute(
                            """INSERT INTO runtime_events
                               (occurred_at_utc, level, kind, message)
                               VALUES (?, ?, ?, ?)""",
                            (
                                event.occurred_at_utc,
                                event.level,
                                event.kind,
                                event.message,
                            ),
                        )
            except sqlite3.Error as exc:
                raise RuntimeStoreError("runtime snapshot could not be persisted") from exc

    def recent_events(self, limit: int = 50) -> list[dict[str, str]]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("event limit must be an integer from 1 through 200")
        with self._lock:
            try:
                with self._connect() as connection:
                    rows = connection.execute(
                        """SELECT occurred_at_utc, level, kind, message
                           FROM runtime_events ORDER BY event_id DESC LIMIT ?""",
                        (limit,),
                    ).fetchall()
            except sqlite3.Error as exc:
                raise RuntimeStoreError("runtime events could not be read") from exc
        return [
            {
                "occurred_at_utc": str(row[0]),
                "level": str(row[1]),
                "kind": str(row[2]),
                "message": str(row[3]),
            }
            for row in rows
        ]

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5.0)
        try:
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            with connection:
                yield connection
        finally:
            connection.close()
