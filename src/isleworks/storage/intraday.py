"""Durable, idempotent persistence for the intraday simulation protocol.

This module deliberately sits beside :class:`~isleworks.storage.Store` rather
than changing the day archive schema.  It is useful while the runner is being
split into observable phases and can be used with any Store (including a
temporary SQLite Store in tests).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from . import Store


# Keep this order stable: it is part of the replay/resume contract.
PHASES: tuple[str, ...] = (
    "announcement",
    "request",
    "response",
    "loan_settlement",
    "purchase",
    "trade_settlement",
    "labor",
    "day_commit",
)
PHASE_INDEX = {name: index for index, name in enumerate(PHASES)}


class IntradayConflict(ValueError):
    """Raised when an idempotency key is submitted with different content."""


class IntradayOrderError(ValueError):
    """Raised when a phase is skipped, repeated out of order, or stale."""


def _json(value: Any) -> str:
    """Canonical JSON used for equality checks and deterministic replay."""

    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("Intraday payload must be JSON serializable") from exc


def payload_hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PhaseRecord:
    run_id: str
    day: int
    phase: str
    status: str
    payload: Any
    before_hash: str | None
    after_hash: str | None
    payload_hash: str
    committed_at: str


@dataclass(frozen=True)
class DecisionRecord:
    run_id: str
    day: int
    phase: str
    resident_id: str
    context_hash: str
    decision: Any
    status: str
    committed_at: str


class IntradayStore:
    """Phase store backed by the SQLite database owned by ``Store``.

    The constructor only creates two additive tables.  It never changes the
    existing ``days``/``decisions`` records and does not require a migration.
    """

    def __init__(self, store: Store) -> None:
        self.store = store
        with self.store.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS intraday_phases(
                    run_id TEXT NOT NULL,
                    day INTEGER NOT NULL,
                    phase TEXT NOT NULL,
                    phase_order INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    before_hash TEXT,
                    after_hash TEXT,
                    payload_hash TEXT NOT NULL,
                    committed_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, day, phase)
                );
                CREATE INDEX IF NOT EXISTS idx_intraday_phases_resume
                    ON intraday_phases(run_id, day DESC, phase_order DESC);
                CREATE TABLE IF NOT EXISTS intraday_decisions(
                    run_id TEXT NOT NULL,
                    day INTEGER NOT NULL,
                    phase TEXT NOT NULL,
                    resident_id TEXT NOT NULL,
                    context_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    committed_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, day, phase, resident_id)
                );
                """
            )

    @staticmethod
    def _validate(run_id: str, day: int, phase: str) -> int:
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be a non-empty string")
        if type(day) is not int or day < 1:
            raise ValueError("day must be a positive integer")
        if phase not in PHASE_INDEX:
            raise ValueError(f"unknown intraday phase: {phase}")
        return PHASE_INDEX[phase]

    @staticmethod
    def _record_phase(row: sqlite3.Row) -> PhaseRecord:
        if hashlib.sha256(row["payload"].encode("utf-8")).hexdigest() != row["payload_hash"]:
            raise IntradayConflict("Corrupt intraday phase payload")
        return PhaseRecord(
            run_id=row["run_id"], day=row["day"], phase=row["phase"], status=row["status"],
            payload=json.loads(row["payload"]), before_hash=row["before_hash"],
            after_hash=row["after_hash"], payload_hash=row["payload_hash"],
            committed_at=row["committed_at"],
        )

    def _latest(self, db: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM intraday_phases WHERE run_id=? ORDER BY day DESC, phase_order DESC LIMIT 1",
            (run_id,),
        ).fetchone()

    def expected_previous_phase(self, run_id: str, day: int, phase: str) -> str | None:
        """Return the phase that must already be committed before ``phase``.

        ``None`` means this is the first phase of a new run/day.  The method is
        intentionally read-only so a caller can show the expected predecessor
        before submitting a phase result.
        """

        order = self._validate(run_id, day, phase)
        if order == 0:
            return PHASES[-1] if day > 1 else None
        return PHASES[order - 1]

    def save_decision(
        self,
        run_id: str,
        day: int,
        phase: str,
        resident_id: str,
        context_hash: str,
        decision: Any,
        *,
        status: str = "ok",
    ) -> DecisionRecord:
        """Save one resident decision; identical retries are no-ops."""

        self._validate(run_id, day, "announcement" if phase=="daily_base" else phase)
        if not isinstance(resident_id, str) or not resident_id:
            raise ValueError("resident_id must be a non-empty string")
        if not isinstance(context_hash, str) or not context_hash:
            raise ValueError("context_hash must be a non-empty string")
        if not isinstance(status, str) or not status:
            raise ValueError("status must be a non-empty string")
        body = _json(decision)
        now = datetime.now(timezone.utc).isoformat()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM intraday_decisions WHERE run_id=? AND day=? AND phase=? AND resident_id=?",
                (run_id, day, phase, resident_id),
            ).fetchone()
            if row is not None:
                if row["context_hash"] != context_hash or row["status"] != status or row["decision"] != body:
                    raise IntradayConflict("Conflicting intraday decision")
                return DecisionRecord(run_id, day, phase, resident_id, row["context_hash"], json.loads(row["decision"]), row["status"], row["committed_at"])
            db.execute(
                "INSERT INTO intraday_decisions VALUES(?,?,?,?,?,?,?,?)",
                (run_id, day, phase, resident_id, context_hash, status, body, now),
            )
        return DecisionRecord(run_id, day, phase, resident_id, context_hash, json.loads(body), status, now)

    def decisions(self, run_id: str, day: int, phase: str) -> list[DecisionRecord]:
        self._validate(run_id, day, "announcement" if phase=="daily_base" else phase)
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT * FROM intraday_decisions WHERE run_id=? AND day=? AND phase=? ORDER BY resident_id",
                (run_id, day, phase),
            ).fetchall()
        return [DecisionRecord(r["run_id"], r["day"], r["phase"], r["resident_id"], r["context_hash"], json.loads(r["decision"]), r["status"], r["committed_at"]) for r in rows]

    def save_phase(
        self,
        run_id: str,
        day: int,
        phase: str,
        payload: Any,
        *,
        before_hash: str | None = None,
        after_hash: str | None = None,
        status: str = "completed",
        expected_previous: str | None = None,
    ) -> PhaseRecord:
        """Atomically append a phase result, or accept an identical retry."""

        order = self._validate(run_id, day, phase)
        if not isinstance(status, str) or not status:
            raise ValueError("status must be a non-empty string")
        body = _json(payload)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM intraday_phases WHERE run_id=? AND day=? AND phase=?",
                (run_id, day, phase),
            ).fetchone()
            if existing is not None:
                same = all(existing[key] == value for key, value in {
                    "status": status, "payload": body, "before_hash": before_hash,
                    "after_hash": after_hash, "payload_hash": digest,
                }.items())
                if not same:
                    raise IntradayConflict("Conflicting duplicate intraday phase")
                return self._record_phase(existing)

            latest = self._latest(db, run_id)
            if latest is not None:
                previous = latest["phase"]
                if expected_previous is not None and expected_previous != previous:
                    raise IntradayOrderError(f"Expected previous phase {expected_previous}, found {previous}")
                valid_next = (day == latest["day"] and order == latest["phase_order"] + 1) or (
                    day == latest["day"] + 1 and order == 0 and previous == PHASES[-1]
                )
                if not valid_next:
                    raise IntradayOrderError(f"Expected {self.expected_previous_phase(run_id, day, phase)}, found {previous}")
            else:
                if day != 1 or phase != PHASES[0]:
                    raise IntradayOrderError("A new run must start at day 1 announcement")
                if expected_previous is not None:
                    raise IntradayOrderError("There is no committed predecessor")
            db.execute(
                "INSERT INTO intraday_phases VALUES(?,?,?,?,?,?,?,?,?,?)",
                (run_id, day, phase, order, status, body, before_hash, after_hash, digest, now),
            )
        return PhaseRecord(run_id, day, phase, status, json.loads(body), before_hash, after_hash, digest, now)

    def phase(self, run_id: str, day: int, phase: str) -> PhaseRecord | None:
        self._validate(run_id, day, phase)
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM intraday_phases WHERE run_id=? AND day=? AND phase=?", (run_id, day, phase)).fetchone()
        return None if row is None else self._record_phase(row)

    def last_phase(self, run_id: str) -> PhaseRecord | None:
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be a non-empty string")
        with self.store.connect() as db:
            row = self._latest(db, run_id)
        return None if row is None else self._record_phase(row)

    def recovery(self, run_id: str) -> dict[str, Any]:
        """Return the last committed phase and the exact next phase to run."""

        last = self.last_phase(run_id)
        if last is None:
            return {"last": None, "next_day": 1, "next_phase": PHASES[0]}
        if last.phase == PHASES[-1]:
            return {"last": last, "next_day": last.day + 1, "next_phase": PHASES[0]}
        return {"last": last, "next_day": last.day, "next_phase": PHASES[PHASE_INDEX[last.phase] + 1]}

