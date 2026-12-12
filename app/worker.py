"""Background worker. Runs the nightly jobs at RECON_TIME_UTC: flag explanations, then reconciliation."""

import logging
import time
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.llm import get_llm
from app.migrate import migrate
from app.services.flag_explainer import explain_pending_flags
from app.services.reconciliation import run_reconciliation

log = logging.getLogger("wallet.worker")


def seconds_until_next_run(hhmm: str, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    hour, minute = (int(part) for part in hhmm.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def run_nightly(database_url: str, llm) -> dict:
    explained = explain_pending_flags(database_url, llm)
    result = run_reconciliation(database_url, actor="scheduler")
    return {"flags_explained": explained, "reconciliation": result["status"],
            "problem_count": result["problem_count"]}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    migrate(settings.database_url)
    llm = get_llm()
    log.info("worker started; nightly run at %s UTC", settings.recon_time_utc)
    while True:
        time.sleep(seconds_until_next_run(settings.recon_time_utc))
        try:
            log.info("nightly run finished: %s", run_nightly(settings.database_url, llm))
        except Exception:  # keep the worker alive; the next night retries
            log.exception("nightly run failed")


if __name__ == "__main__":
    main()
