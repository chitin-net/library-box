"""Hard provider spend cap (F3). Absence of a cap is treated as zero-spend allowed
only when the env is unset? No: unset means no remote spend (fail closed) unless
LIBRARYBOX_SPEND_CAP_USD is set. A missing key also means no remote calls.

Estimates are conservative per-call placeholders, not billed tokens. Record the
estimate at send time so a flapping link cannot blow the cap by retrying forever.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

log = logging.getLogger("librarybox.spend")

# USD per remote call, by family. Deliberately high so the cap trips early.
_RATES = (("opus", 0.20), ("sonnet", 0.04), ("haiku", 0.008))
_DEFAULT_RATE = 0.04

SPEND_SCHEMA = """
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    job_id TEXT NOT NULL,
    model TEXT NOT NULL,
    usd REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spend_ts ON spend(ts);
"""


def estimate_usd(model: str) -> float:
    m = (model or "").lower()
    for name, rate in _RATES:
        if name in m:
            return rate
    return _DEFAULT_RATE


class SpendCapExceeded(RuntimeError):
    pass


class SpendLedger:
    def __init__(self, db, lock, cap_usd: float):
        self._db = db
        self._lock = lock
        self.cap_usd = float(cap_usd)
        with self._lock:
            self._db.executescript(SPEND_SCHEMA)
            self._db.commit()

    def spent(self) -> float:
        with self._lock:
            row = self._db.execute("SELECT COALESCE(SUM(usd), 0) FROM spend").fetchone()
        return float(row[0])

    def remaining(self) -> float:
        return self.cap_usd - self.spent()

    def allow(self, model: str, n: int = 1, pending: float = 0.0) -> bool:
        if self.cap_usd <= 0:
            return False
        need = estimate_usd(model) * n
        return self.spent() + pending + need <= self.cap_usd + 1e-9

    def record(self, job_id: str, model: str) -> float:
        usd = estimate_usd(model)
        with self._lock:
            self._db.execute(
                "INSERT INTO spend (ts, job_id, model, usd) VALUES (?,?,?,?)",
                (time.time(), job_id, model, usd),
            )
            self._db.commit()
        return usd

    def already_recorded(self, job_id: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM spend WHERE job_id=? LIMIT 1", (job_id,)
            ).fetchone()
        return row is not None
