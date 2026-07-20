"""Durable provisioning job queue with atomic claim + lease locking.

Two workers must never execute the same job. Claiming happens inside a
``BEGIN IMMEDIATE`` (write-locked) transaction, so concurrent claims serialize
at the database and only one worker wins a given row. A crashed worker's lease
expires and the job becomes re-claimable — enabling resume-after-crash without
double execution (the provisioner's per-step idempotency prevents repeats).
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import control_plane as cp
from control_plane import ProvisioningState as S

# States a worker may pick up and drive forward (or resume).
CLAIMABLE_STATES = (
    S.QUEUED.value, S.PAYMENT_CONFIRMED.value, S.VALIDATING_REQUEST.value,
    S.CREATING_PROJECT.value, S.WAITING_FOR_PROJECT.value,
    S.APPLYING_MIGRATIONS.value, S.CONFIGURING_STORAGE.value,
    S.CONFIGURING_SECURITY.value, S.DEPLOYING_FUNCTIONS.value,
    S.CREATING_ADMIN.value, S.SENDING_USER_INVITES.value,
    S.FAILED_RETRYABLE.value,
)
DEFAULT_LEASE_SECONDS = 300
DEFAULT_MAX_ATTEMPTS = 5


class ProvisioningQueue:
    def __init__(self, db_path: str | Path, *,
                 lease_seconds: int = DEFAULT_LEASE_SECONDS,
                 max_attempts: int = DEFAULT_MAX_ATTEMPTS):
        self._path = str(db_path)
        self._lease = int(lease_seconds)
        self._max_attempts = int(max_attempts)
        self._conn = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def claim_next(self, worker_id: str) -> str | None:
        """Atomically claim one due job; return its id or None.

        Guaranteed single-winner via the write-locked transaction below.
        """
        now = cp.now_utc()
        lease_cutoff = (now - timedelta(seconds=self._lease)).isoformat()
        now_iso = now.isoformat()
        placeholders = ",".join("?" for _ in CLAIMABLE_STATES)
        claimed: str | None = None
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                f"SELECT id, attempts FROM provisioning_jobs "
                f"WHERE current_state IN ({placeholders}) "
                f"AND (locked_by IS NULL OR locked_at IS NULL OR locked_at < ?) "
                f"AND (next_retry_at IS NULL OR next_retry_at <= ?) "
                f"ORDER BY created_at LIMIT 1",
                (*CLAIMABLE_STATES, lease_cutoff, now_iso)).fetchone()
            if row is not None:
                # Attempts cap → dead-letter into manual_review, do not hand out.
                if int(row["attempts"]) >= self._max_attempts:
                    self._conn.execute(
                        "UPDATE provisioning_jobs SET current_state=?, "
                        "locked_by=NULL, locked_at=NULL, updated_at=? WHERE id=?",
                        (S.MANUAL_REVIEW.value, now_iso, row["id"]))
                else:
                    self._conn.execute(
                        "UPDATE provisioning_jobs SET locked_by=?, locked_at=?, "
                        "updated_at=? WHERE id=?",
                        (worker_id, now_iso, now_iso, row["id"]))
                    claimed = row["id"]
            self._conn.execute("COMMIT")
        except sqlite3.OperationalError:
            # Another worker holds the write lock; treat as "nothing claimed".
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            return None
        return claimed

    def heartbeat(self, job_id: str, worker_id: str) -> bool:
        """Extend the lease iff this worker still owns the job."""
        cursor = self._conn.execute(
            "UPDATE provisioning_jobs SET locked_at=? "
            "WHERE id=? AND locked_by=?",
            (cp.now_utc().isoformat(), job_id, worker_id))
        return cursor.rowcount > 0

    def release(self, job_id: str, worker_id: str) -> None:
        self._conn.execute(
            "UPDATE provisioning_jobs SET locked_by=NULL, locked_at=NULL, "
            "updated_at=? WHERE id=? AND locked_by=?",
            (cp.now_utc().isoformat(), job_id, worker_id))

    def schedule_retry(self, job_id: str, worker_id: str, *,
                       delay_seconds: int) -> None:
        retry_at = (cp.now_utc() + timedelta(seconds=max(1, int(delay_seconds)))
                    ).isoformat()
        self._conn.execute(
            "UPDATE provisioning_jobs SET current_state=?, next_retry_at=?, "
            "locked_by=NULL, locked_at=NULL, updated_at=? "
            "WHERE id=? AND locked_by=?",
            (S.FAILED_RETRYABLE.value, retry_at, cp.now_utc().isoformat(),
             job_id, worker_id))

    def backoff_seconds(self, attempts: int) -> int:
        """Bounded exponential backoff (cap 15 min)."""
        return min(900, 5 * (2 ** max(0, int(attempts) - 1)))


__all__ = ["ProvisioningQueue", "CLAIMABLE_STATES", "DEFAULT_LEASE_SECONDS",
           "DEFAULT_MAX_ATTEMPTS"]
