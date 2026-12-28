"""Background worker: takes jobs from PostgreSQL and recalculates groups."""

import logging
import signal
import threading

from psycopg_pool import ConnectionPool

from .config import Settings
from .membership import BACKGROUND, recompute

log = logging.getLogger("oam.worker")
MAX_ATTEMPTS = 5


def run_one(pool: ConnectionPool, settings: Settings) -> bool:
    """Run the next due job. Returns False when there is nothing to do."""
    job = None
    try:
        with pool.connection() as conn, conn.transaction():
            job = conn.execute(
                "SELECT id, group_id, attempts FROM recompute_job "
                "WHERE NOT failed AND run_after <= now() "
                "ORDER BY priority, run_after, id FOR UPDATE SKIP LOCKED LIMIT 1"
            ).fetchone()
            if job is None:
                return False
            # Clear every due job for this group before calculating. A change made
            # from here on leaves a new job behind, so it is never lost. Jobs held
            # by another worker are skipped to avoid a deadlock.
            conn.execute(
                "DELETE FROM recompute_job WHERE id IN (SELECT id FROM recompute_job "
                "WHERE group_id = %s AND (failed OR run_after <= now()) FOR UPDATE SKIP LOCKED)",
                (job["group_id"],),
            )
            result = recompute(conn, job["group_id"], settings.guard_min, settings.guard_percent)
            log.info("group %s: %s", job["group_id"], result)
    except Exception as exc:
        if job is None:
            raise
        log.exception("group %s failed", job["group_id"])
        with pool.connection() as conn:
            conn.execute(
                "UPDATE recompute_job SET attempts = attempts + 1, last_error = %s, "
                "failed = attempts + 1 >= %s, "
                "run_after = now() + make_interval(secs => 5 * power(3, attempts)) WHERE id = %s",
                (str(exc)[:500], MAX_ATTEMPTS, job["id"]),
            )
    return True


def drain(pool: ConnectionPool, settings: Settings) -> int:
    """Run every job that is due now."""
    n = 0
    while run_one(pool, settings):
        n += 1
    return n


def tick(pool: ConnectionPool) -> None:
    """Record that the worker is alive, and queue the daily full check."""
    with pool.connection() as conn:
        conn.execute("UPDATE worker_state SET heartbeat_at = now()")
        due = conn.execute(
            "UPDATE worker_state SET full_run_at = now() "
            "WHERE full_run_at < now() - interval '1 day' RETURNING 1"
        ).fetchone()
        if due:
            conn.execute(
                "INSERT INTO recompute_job (group_id, cause, priority) "
                "SELECT id, 'daily_check', %s::int FROM access_group WHERE NOT archived",
                (BACKGROUND,),
            )


def run_forever(pool: ConnectionPool, settings: Settings) -> None:
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("worker started")
    while not stop.is_set():
        try:
            tick(pool)
            # Return to tick() regularly even when the queue never empties.
            for _ in range(50):
                if stop.is_set() or not run_one(pool, settings):
                    break
            else:
                continue
        except Exception:
            log.exception("worker loop error; retrying")
            stop.wait(5)
        stop.wait(1)
    log.info("worker stopped")
