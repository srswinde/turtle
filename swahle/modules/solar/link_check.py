"""MPPT-to-battery link check: compares the charger's battery terminals with the shunt.

The MPPT measures voltage at its own terminals, the SmartShunt at the battery. They
should agree to a few hundredths of a volt at idle and differ by only I*R of the
wiring under charge. Two faults show up as a gap:

* disconnected: MPPT > shunt by LINK_IDLE_GAP at ~0 A shunt current for LINK_IDLE_SECONDS
  (the charger is feeding loads / floating at its own setpoint, battery cut off).
* resistive: the median gap/current over recent high-current readings exceeds
  LINK_MAX_OHMS (a bad lug, crimp or bus-bar joint dissipating I^2*R).
"""
from __future__ import annotations

import statistics
import time
from collections import deque

from app.settings import settings

LINK_IDLE_GAP = 0.4          # V per 12 V battery (x settings.bank_series: the charger setpoint scales)
LINK_IDLE_AMPS = 0.3         # A: shunt current counted as "idle"
LINK_IDLE_SECONDS = 600.0
LINK_MIN_AMPS = 7.0          # MPPT current for a resistance sample
LINK_MAX_OHMS = 0.04
LINK_MIN_SAMPLES = 30
LINK_PAIR_MS = 10_000        # shunt reading must be this fresh to pair with an MPPT one


class LinkMonitor:
    def __init__(self) -> None:
        self._shunt: dict | None = None
        self._idle_since: float | None = None
        self._ohms: deque[float] = deque(maxlen=200)
        self.gap_v: float | None = None
        self.ohms: float | None = None
        self.idle_for = 0.0

    def feed_shunt(self, reading: dict) -> None:
        self._shunt = reading

    def feed_mppt(self, reading: dict, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        s = self._shunt
        if (s is None or s.get("voltage") is None or s.get("current") is None
                or reading.get("battery_voltage") is None
                or abs(reading["ts"] - s["ts"]) > LINK_PAIR_MS):
            return
        gap = reading["battery_voltage"] - s["voltage"]
        self.gap_v = round(gap, 3)
        amps = reading.get("battery_current") or 0.0
        if amps >= LINK_MIN_AMPS and s["current"] >= LINK_MIN_AMPS * 0.8:
            self._ohms.append(gap / amps)
            if len(self._ohms) >= LINK_MIN_SAMPLES:
                self.ohms = round(statistics.median(self._ohms), 4)
        charging = reading.get("device_state_name") not in (None, "off")
        if charging and gap >= LINK_IDLE_GAP * settings.bank_series and abs(s["current"]) < LINK_IDLE_AMPS:
            if self._idle_since is None:
                self._idle_since = now
            self.idle_for = now - self._idle_since
        else:
            self._idle_since = None
            self.idle_for = 0.0

    def status(self) -> dict:
        if self.idle_for >= LINK_IDLE_SECONDS:
            level = "disconnected"
        elif self.ohms is not None and self.ohms > LINK_MAX_OHMS:
            level = "resistive"
        else:
            level = "ok"
        return {"level": level, "gap_v": self.gap_v,
                "mohm": None if self.ohms is None else round(self.ohms * 1000),
                "idle_seconds": round(self.idle_for), "max_mohm": round(LINK_MAX_OHMS * 1000),
                "idle_gap_v": LINK_IDLE_GAP * settings.bank_series}


link_monitor = LinkMonitor()
