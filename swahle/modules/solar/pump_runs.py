"""Pump run log + fast shunt capture.

PumpAlert (modules/dashboard/pump_alert.py) tells this tracker every time it
learns the pump's state (webhook, app toggle, 8 s poll). The tracker:

* records each on -> off in the ``pump_run`` table, and
* asks the BLU gateway's SmartShunt relay script for ~1 Hz readings while the
  pump runs (and for a short tail after), instead of the usual one per 15 s.

Everything is idempotent and best-effort: a failed DB write or an unreachable
gateway is logged and never raised, so it can't disturb the pump alert itself.
"""
from __future__ import annotations

import logging
import time

import httpx
from starlette.concurrency import run_in_threadpool

from app.settings import settings

from .models import close_pump_run, open_pump_run

log = logging.getLogger("swahle.solar.pump_runs")


class PumpRunTracker:
    def __init__(self) -> None:
        self._on: bool | None = None     # None = state not yet seen since startup
        self._last_arm = 0.0             # monotonic time of the last gateway arm

    async def _arm_gateway(self, seconds: int) -> None:
        url = (f"{settings.gateway_url}/script/{settings.gateway_shunt_script_id}"
               f"/fast?secs={int(seconds)}")
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(url)
            if r.status_code != 200:
                log.warning("gateway fast-log arm(%ss) -> HTTP %s", seconds, r.status_code)
        except Exception as exc:  # noqa: BLE001 - gateway may be down; telemetry only
            log.warning("gateway fast-log arm(%ss) failed: %s", seconds, exc)

    async def update(self, on: bool, source: str) -> None:
        if not settings.pump_run_log_enabled:
            return
        first_seen = self._on is None
        changed = self._on is not None and on != self._on
        self._on = on

        if on:
            if first_seen or changed:
                try:
                    run_id = await run_in_threadpool(open_pump_run, source)
                    log.info("pump run %s (start via %s)", run_id, source)
                except Exception as exc:  # noqa: BLE001
                    log.error("pump_run open failed: %s", exc)
                self._last_arm = 0.0
            now = time.monotonic()
            if now - self._last_arm >= settings.pump_fast_log_rearm_seconds:
                self._last_arm = now
                await self._arm_gateway(settings.pump_fast_log_arm_seconds)
        elif first_seen or changed:
            try:
                n = await run_in_threadpool(
                    close_pump_run, "recover" if first_seen else source)
                if n:
                    log.info("pump run closed (%s) via %s", n, source)
            except Exception as exc:  # noqa: BLE001
                log.error("pump_run close failed: %s", exc)
            self._last_arm = 0.0
            await self._arm_gateway(settings.pump_fast_log_tail_seconds)


pump_run_tracker = PumpRunTracker()
