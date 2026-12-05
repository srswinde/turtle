import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "swahle"))

from app.settings import settings  # noqa: E402
from modules.solar.low_voltage import LowVoltageGuard  # noqa: E402


def test_trip_latch_and_clear():
    g = LowVoltageGuard()
    t = 1000.0
    assert g.decide(12.1, t) == "none"                       # first low reading starts the timer
    assert g.decide(12.1, t + settings.lv_trip_seconds - 1) == "none"
    assert g.decide(12.1, t + settings.lv_trip_seconds) == "cut"
    assert g.latched
    assert g.decide(12.1, t + settings.lv_trip_seconds + 10) == "none"    # inside recut window
    assert g.decide(12.1, t + settings.lv_trip_seconds + settings.lv_recut_seconds + 1) == "recut"
    # Recovery needs resume volts held for resume seconds.
    base = t + 1000
    assert g.decide(13.1, base) in ("none", "recut")
    assert g.decide(13.1, base + settings.lv_resume_seconds) == "clear"
    assert not g.latched


def test_pump_sag_does_not_trip():
    g = LowVoltageGuard()
    t = 0.0
    g.decide(12.1, t)                       # momentary sag
    g.decide(12.6, t + 30)                  # recovers: timer resets
    assert g.decide(12.1, t + 31 + settings.lv_trip_seconds - 5) == "none"
    assert not g.latched


def test_status_levels():
    g = LowVoltageGuard()
    g.decide(12.3, 0.0)
    assert g.status()["level"] == "warn"
    g.decide(13.2, 1.0)
    assert g.status()["level"] == "ok"


def test_feed_switches_devices_off(monkeypatch):
    calls = []

    class Dev:
        def __init__(self, i): self.i = i
        async def state(self): return {"on": True}
        async def set(self, **kw): calls.append((self.i, kw))

    class Reg:
        def get(self, i): return Dev(i)

    import modules.dashboard.services as svc
    monkeypatch.setattr(svc, "registry", Reg())
    g = LowVoltageGuard()
    monkeypatch.setattr("modules.solar.low_voltage.time.monotonic", lambda: 5000.0)
    asyncio.run(g.feed(12.0))
    monkeypatch.setattr("modules.solar.low_voltage.time.monotonic",
                        lambda: 5000.0 + settings.lv_trip_seconds)
    asyncio.run(g.feed(12.0))
    assert sorted(calls) == [("light", {"on": False}), ("pump", {"on": False})]


def test_voltage_step_detection():
    from modules.solar.events import derive_events, is_step

    def r(ts, v, i): return {"ts": ts, "voltage": v, "current": i}

    assert is_step(r(0, 13.06, -1.57), r(15_000, 13.25, -1.57))      # up-jump, steady load
    assert not is_step(r(0, 13.06, -1.57), r(15_000, 13.25, -4.0))   # load switched: not a step
    assert not is_step(r(0, 13.06, -1.57), r(15_000, 13.10, -1.57))  # too small
    assert not is_step(r(0, 13.06, -1.57), r(600_000, 13.25, -1.57))  # gap, not a step
    assert not is_step(r(0, 13.3, 8.0), r(15_000, 13.5, 8.0))        # charge-phase transient
    ev = derive_events([r(0, 13.06, -1.5), r(15_000, 13.25, -1.5), r(30_000, 13.24, -1.5)],
                       now_ms=30_000)
    assert [e["type"] for e in ev["events"]] == ["voltage_step"]


def test_link_monitor_idle_disconnect_and_resistive():
    from modules.solar.link_check import LinkMonitor, LINK_IDLE_SECONDS, LINK_MIN_SAMPLES

    m = LinkMonitor()

    def pair(ts, mv, ma, sv, sa, state="float"):
        m.feed_shunt({"ts": ts, "voltage": sv, "current": sa})
        m.feed_mppt({"ts": ts, "battery_voltage": mv, "battery_current": ma,
                     "device_state_name": state}, now=ts / 1000)

    for k in range(0, int(LINK_IDLE_SECONDS) + 20, 10):          # float with battery cut off
        pair(k * 1000, 13.5, 0.7, 12.9, 0.0)
    assert m.status()["level"] == "disconnected"
    pair(10_000_000, 12.9, 0.7, 12.9, 0.2)                       # reconnected
    assert m.status()["level"] == "ok"

    for k in range(LINK_MIN_SAMPLES + 1):                        # 0.6 V at 11 A = 55 mOhm
        pair(20_000_000 + k * 1000, 13.9, 11.0, 13.3, 10.8, state="bulk")
    st = m.status()
    assert st["level"] == "resistive" and 50 <= st["mohm"] <= 60

    m2 = LinkMonitor()
    m2.feed_shunt({"ts": 0, "voltage": 13.3, "current": 10.0})
    for k in range(LINK_MIN_SAMPLES + 1):                        # 0.1 V at 10 A = 10 mOhm: healthy
        m2.feed_shunt({"ts": k * 1000, "voltage": 13.3, "current": 9.9})
        m2.feed_mppt({"ts": k * 1000, "battery_voltage": 13.4, "battery_current": 10.0,
                      "device_state_name": "bulk"}, now=k)
    assert m2.status()["level"] == "ok"
