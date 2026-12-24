"""Battery events derived from stored shunt readings.

The SmartShunt only broadcasts its *current* alarm bit, and its own alarm
history needs a GATT connection (VictronConnect). The gateway also browns out
when the bank sags, so an alarm can fire while nothing is listening. So we
derive the history ourselves: low-voltage episodes, shunt alarm bits and
telemetry gaps, from whatever readings did arrive. Also flags voltage steps: a
sudden jump of >= STEP_VOLTS at steady current can't be battery chemistry
(LiFePO4 holds a flat plateau), so it means a battery or connection dropped out of
or rejoined the bus.
"""
from __future__ import annotations

from app.settings import settings

# Voltage thresholds below are per 12 V battery; scale(ts) multiplies them by the number
# of batteries in series for readings taken after the 24 V changeover (see settings.bank_*).
LOW_VOLTS = 12.0          # LiFePO4 knee; episode = voltage below this
WARN_VOLTS = 12.4         # early-warning level, reported as "low"
GAP_SECONDS = 300         # no shunt reading for this long = telemetry gap
STEP_VOLTS = 0.12         # voltage change between neighbouring readings that counts as a step
STEP_MAX_DI = 0.3         # ...only if current moved less than this (A): not a load switching
STEP_MAX_AMPS = 5.0       # ...and neither reading is a big charge/discharge transient
STEP_WINDOW_MS = 120_000  # readings further apart than this are a gap, not a step


def scale(ts: int | float) -> int:
    """Batteries in series at time ts (ms): 1 before the 24 V changeover, bank_series after."""
    return settings.bank_series if ts >= settings.bank_changeover_ms else 1


def is_step(a: dict, b: dict) -> bool:
    """True if shunt reading b is a sudden voltage step from reading a at steady current."""
    if a.get("voltage") is None or b.get("voltage") is None:
        return False
    ia, ib = a.get("current"), b.get("current")
    if ia is None or ib is None:
        return False
    return (0 < b["ts"] - a["ts"] <= STEP_WINDOW_MS
            and scale(a["ts"]) == scale(b["ts"])      # not across the 12 V -> 24 V changeover
            and abs(b["voltage"] - a["voltage"]) >= STEP_VOLTS * scale(b["ts"])
            and abs(ib - ia) <= STEP_MAX_DI
            and abs(ia) < STEP_MAX_AMPS and abs(ib) < STEP_MAX_AMPS)


def _episodes(rows, pred):
    """Contiguous runs of rows where pred(row) is true -> start/end/extreme rows."""
    out, cur = [], None
    for r in rows:
        if pred(r):
            if cur is None:
                cur = {"start_ts": r["ts"], "end_ts": r["ts"], "min_v": r["voltage"],
                       "min_v_ts": r["ts"], "alarm": r.get("alarm") or 0}
            else:
                cur["end_ts"] = r["ts"]
                cur["alarm"] |= r.get("alarm") or 0
                if r["voltage"] < cur["min_v"]:
                    cur["min_v"], cur["min_v_ts"] = r["voltage"], r["ts"]
        elif cur is not None:
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return out


def _merge_gaps(events: list[dict], join_ms: int = 600_000) -> list[dict]:
    """A brown-out shows as gap, a few readings, gap...; fold those into one outage."""
    gaps = sorted((e for e in events if e["type"] == "telemetry_gap"), key=lambda e: e["start_ts"])
    others = [e for e in events if e["type"] != "telemetry_gap"]
    merged: list[dict] = []
    for g in gaps:
        prev = merged[-1] if merged else None
        if prev is not None and prev["end_ts"] is not None and g["start_ts"] - prev["end_ts"] < join_ms:
            prev["end_ts"] = g["end_ts"]
            prev["resume_v"] = g["resume_v"]
            prev["pieces"] = prev.get("pieces", 1) + 1
        else:
            merged.append(dict(g))
    return others + merged


def _merge_low(events: list[dict], join_ms: int = 3 * 3600_000) -> list[dict]:
    """Sparse readings during a brown-out split one sag into many blips; join them."""
    lows = sorted((e for e in events if e["type"] == "low_voltage"), key=lambda e: e["start_ts"])
    others = [e for e in events if e["type"] != "low_voltage"]
    merged: list[dict] = []
    for e in lows:
        prev = merged[-1] if merged else None
        if prev is not None and e["start_ts"] - prev["end_ts"] < join_ms:
            prev["end_ts"] = e["end_ts"]
            prev["alarm"] |= e["alarm"]
            if e["min_v"] < prev["min_v"]:
                prev["min_v"], prev["min_v_ts"] = e["min_v"], e["min_v_ts"]
        else:
            merged.append(dict(e))
    return others + merged


def derive_events(rows: list[dict], *, now_ms: int, low: float = LOW_VOLTS,
                  gap_seconds: int = GAP_SECONDS) -> dict:
    rows = [r for r in rows if r.get("voltage") is not None]
    events: list[dict] = []
    for e in _episodes(rows, lambda r: r["voltage"] < low * scale(r["ts"])):
        events.append({"type": "low_voltage", **e, "threshold": low * scale(e["start_ts"])})
    for e in _episodes(rows, lambda r: (r.get("alarm") or 0) != 0):
        events.append({"type": "shunt_alarm", **e})
    for a, b in zip(rows, rows[1:]):
        if is_step(a, b):
            events.append({"type": "voltage_step", "start_ts": b["ts"], "end_ts": b["ts"],
                           "from_v": a["voltage"], "to_v": b["voltage"],
                           "current": b["current"]})
        if b["ts"] - a["ts"] > gap_seconds * 1000:
            events.append({"type": "telemetry_gap", "start_ts": a["ts"], "end_ts": b["ts"],
                           "last_v": a["voltage"], "resume_v": b["voltage"]})
    if rows and now_ms - rows[-1]["ts"] > gap_seconds * 1000:
        events.append({"type": "telemetry_gap", "start_ts": rows[-1]["ts"], "end_ts": None,
                       "last_v": rows[-1]["voltage"], "resume_v": None})
    events = _merge_gaps(_merge_low(events))
    events.sort(key=lambda e: e["start_ts"], reverse=True)
    # Lowest per-12 V-battery voltage, so a 12 V-era minimum doesn't mask a 24 V-era one.
    low_row = min(rows, key=lambda r: r["voltage"] / scale(r["ts"])) if rows else None
    return {
        "events": events,
        "min_voltage": low_row["voltage"] if low_row else None,
        "min_voltage_ts": low_row["ts"] if low_row else None,
        "max_consumed_ah": max((-(r.get("consumed_ah") or 0) for r in rows), default=None),
        "readings": len(rows),
    }
