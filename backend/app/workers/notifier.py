"""Run the durable notification scheduler independently from the web process.

Usage:
    python -m app.workers.notifier --loop
    python -m app.workers.notifier --once
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable

from app.db.session import SessionLocal
from app.services.notifications import run_worker_once

logger = logging.getLogger("yicun.notifier")


def run_loop(
    *,
    interval: float = 15.0,
    limit: int = 20,
    stop_event: threading.Event | None = None,
    session_factory: Callable = SessionLocal,
) -> None:
    stop_event = stop_event or threading.Event()
    logger.info("notification worker started interval=%ss", interval)
    while not stop_event.is_set():
        try:
            with session_factory() as db:
                summary = run_worker_once(db, limit=limit)
            if summary.get("claimed"):
                logger.info("notification worker cycle %s", summary)
        except Exception as exc:  # keep serving after transient DB errors, without secrets
            logger.error("notification worker cycle failed: %s", type(exc).__name__)
            try:
                session_factory().close()
            except Exception:
                pass
        stop_event.wait(max(1.0, float(interval)))
    logger.info("notification worker stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description="Yicun durable reminder worker")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="deliver due reminders once and exit")
    mode.add_argument("--loop", action="store_true", help="poll until stopped")
    parser.add_argument("--interval", type=float, default=15.0, help="poll interval seconds")
    parser.add_argument("--limit", type=int, default=20, help="max notifications per cycle")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if args.loop:
        stop_event = threading.Event()

        def _stop(_signum, _frame) -> None:
            stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass
        run_loop(interval=args.interval, limit=args.limit, stop_event=stop_event)
    else:
        with SessionLocal() as db:
            summary = run_worker_once(db, limit=args.limit)
        logger.info("notification worker summary %s", summary)


if __name__ == "__main__":
    main()
