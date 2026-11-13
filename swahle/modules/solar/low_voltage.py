"""Low-voltage load cutoff driven by the SmartShunt voltage.

``LowVoltageGuard.feed()`` is called from the shunt webhook after each reading.
All decisions are pure in-memory state; the only I/O is switching the configured
devices off, which is best-effort (an unreachable relay is retried on the next
reading, never raised into the webhook).
"""
from __future__ import annotations

import logging
import time

from app.settings import settings

log = logging.getLogger("swahle.solar.low_voltage")


class LowVoltageGuard:
    def __init__(self) -> None:
        self.latched = False
        self.tripped_at: float | None = None      # wall clock of the cut
        self.tripped_volts: float | None = None
        self.last_volts: float | None = None
        self.last_seen: float | None = None
        self._below_since: float | None = None    # monotonic: first reading < cut volts
        self._above_since: float | None = None    # monotonic: first reading >= resume volts
        self._last_cut = 0.0                      # monotonic: last "off" sweep
        self.cut_failures: dict[str, str] = {}

    def decide(self, volts: float, now: float) -> str:
        """Pure state machine. Returns "cut", "recut", "clear" or "none"."""
        self.last_volts, self.last_seen = volts, time.time()

        if volts < settings.lv_cut_volts:
            self._above_since = None
            if self._below_since is None:
                self._below_since = now
            if not self.latched and now - self._below_since >= settings.lv_trip_seconds:
                self.latched = True
                self.tripped_at, self.tripped_volts = time.time(), volts
                self._last_cut = now
                return "cut"
        else:
            self._below_since = None

        if self.latched:
            if volts >= settings.lv_resume_volts:
                if self._above_since is None:
                    self._above_since = now
                if now - self._above_since >= settings.lv_resume_seconds:
                    self.latched = False
                    self._above_since = None
                    return "clear"
            else:
                self._above_since = None
            if now - self._last_cut >= settings.lv_recut_seconds:
                self._last_cut = now
                return "recut"
        return "none"

    async def _switch_off(self, only_if_on: bool) -> None:
        from modules.dashboard.services import registry   # lazy: dashboard imports solar

        for dev_id in settings.lv_cut_devices:
            try:
                dev = registry.get(dev_id)
                if only_if_on and not (await dev.state()).get("on"):
                    self.cut_failures.pop(dev_id, None)
                    continue
                await dev.set(on=False)
                self.cut_failures.pop(dev_id, None)
                log.warning("low-voltage cutoff: %s switched off", dev_id)
            except Exception as exc:  # noqa: BLE001 - offline relay: retry next sweep
                self.cut_failures[dev_id] = str(exc) or type(exc).__name__
                log.error("low-voltage cutoff: could not switch off %s: %s", dev_id, exc)

    async def feed(self, volts: float | None) -> None:
        if not settings.lv_cutoff_enabled or volts is None or volts <= 0:
            return
        action = self.decide(float(volts), time.monotonic())
        if action == "cut":
            log.warning("LOW VOLTAGE: shunt %.2f V < %.2f V for %.0fs -- cutting %s",
                        volts, settings.lv_cut_volts, settings.lv_trip_seconds,
                        settings.lv_cut_devices)
            await self._switch_off(only_if_on=False)
        elif action == "recut":
            await self._switch_off(only_if_on=True)
        elif action == "clear":
            log.warning("low-voltage latch cleared (%.2f V held for %.0fs); loads stay off "
                        "until switched on manually", volts, settings.lv_resume_seconds)

    def status(self) -> dict:
        v = self.last_volts
        if self.latched:
            level = "cut"
        elif v is not None and v < settings.lv_warn_volts:
            level = "warn"
        else:
            level = "ok"
        return {
            "enabled": settings.lv_cutoff_enabled,
            "level": level,                      # ok | warn | cut
            "latched": self.latched,
            "volts": v,
            "last_seen": self.last_seen,
            "tripped_at": self.tripped_at,
            "tripped_volts": self.tripped_volts,
            "cut_volts": settings.lv_cut_volts,
            "warn_volts": settings.lv_warn_volts,
            "resume_volts": settings.lv_resume_volts,
            "devices": settings.lv_cut_devices,
            "failures": dict(self.cut_failures),
        }


low_voltage_guard = LowVoltageGuard()
