"""Процесс сверки по таймеру: python -m app.reconciler"""

import asyncio
import logging

from app.config import settings
from app.reconciliation import run_reconciliation

log = logging.getLogger("shop.reconciler")


async def main() -> None:
    while True:
        try:
            if await run_reconciliation("timer") is None:
                log.info("another reconciliation is running, skipping this tick")
        except Exception:
            log.exception("reconciliation tick failed")
        await asyncio.sleep(settings.reconcile_interval_seconds)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
