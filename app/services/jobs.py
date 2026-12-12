"""Shared job-lock helper for background jobs."""

from psycopg.errors import LockNotAvailable


def acquire_job_lock(conn, job_name: str) -> bool:
    """Locks the job's row NOWAIT. The lock lasts until the surrounding transaction ends.

    Returns False if another run holds the row. The savepoint keeps the outer transaction usable after the error.
    """
    try:
        with conn.transaction():
            conn.execute("SELECT job_name FROM job_locks WHERE job_name = %s FOR UPDATE NOWAIT", (job_name,))
        return True
    except LockNotAvailable:
        return False
