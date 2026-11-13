"""Solar telemetry table — kept on its own declarative metadata (like the
naturalist perception tables) so we never touch the legacy ``turtle_db.db``
schema shared with the Tornado app. ``ensure_tables()`` creates it idempotently
(CREATE TABLE IF NOT EXISTS semantics) at module startup.
"""
from __future__ import annotations

import time

from sqlalchemy import BigInteger, Column, Float, Integer, String
from sqlalchemy.orm import declarative_base

from shared.db import SessionLocal, engine

SolarBase = declarative_base()


class solar_reading(SolarBase):
    __tablename__ = "solar_reading"
    id = Column(Integer, primary_key=True, autoincrement=True)
    device = Column(String(32), index=True)
    # Unix ms, when this app received the reading. BigInteger (not Float/Double) —
    # a MySQL FLOAT is 4-byte single precision (~7 sig figs) and a unix-seconds
    # timestamp already consumes all of those, so every row would round to the
    # same value and collapse onto one x position in any time-series chart.
    ts = Column(BigInteger, index=True)
    model_id = Column(Integer)
    nonce = Column(Integer)
    device_state = Column(Integer)
    device_state_name = Column(String(32))
    charger_error = Column(Integer)
    battery_voltage = Column(Float)
    battery_current = Column(Float)
    yield_today = Column(Float)
    pv_power = Column(Float)
    load_current = Column(Float, nullable=True)
    rssi = Column(Integer, nullable=True)


class shunt_reading(SolarBase):
    __tablename__ = "shunt_reading"
    id = Column(Integer, primary_key=True, autoincrement=True)
    device = Column(String(32), index=True)
    ts = Column(BigInteger, index=True)   # unix ms — see solar_reading.ts note above
    model_id = Column(Integer)
    nonce = Column(Integer)
    remaining_mins = Column(Integer, nullable=True)
    voltage = Column(Float, nullable=True)
    alarm = Column(Integer)
    aux_mode = Column(Integer)
    aux_mode_name = Column(String(32))
    current = Column(Float, nullable=True)
    consumed_ah = Column(Float, nullable=True)
    soc = Column(Float, nullable=True)
    rssi = Column(Integer, nullable=True)


class pump_run(SolarBase):
    """One row per pump run (relay on -> off). end_ts is NULL while it is running.
    Join against shunt_reading on ts to pull the current trace for a run."""
    __tablename__ = "pump_run"
    id = Column(Integer, primary_key=True, autoincrement=True)
    start_ts = Column(BigInteger, index=True)   # unix ms
    end_ts = Column(BigInteger, nullable=True)
    start_source = Column(String(16))           # event | poll | recover
    end_source = Column(String(16), nullable=True)


def open_pump_run(source: str) -> int:
    """Start a run unless one is already open (idempotent). Returns the run id."""
    session = SessionLocal()
    try:
        row = (session.query(pump_run).filter(pump_run.end_ts.is_(None))
               .order_by(pump_run.start_ts.desc()).first())
        if row is None:
            row = pump_run(start_ts=int(time.time() * 1000), start_source=source)
            session.add(row)
            session.commit()
        return row.id
    finally:
        session.close()


def close_pump_run(source: str) -> int:
    """Close every open run. Returns how many were closed."""
    session = SessionLocal()
    try:
        now = int(time.time() * 1000)
        n = (session.query(pump_run).filter(pump_run.end_ts.is_(None))
             .update({pump_run.end_ts: now, pump_run.end_source: source}))
        session.commit()
        return n
    finally:
        session.close()


def ensure_tables() -> None:
    SolarBase.metadata.create_all(engine, checkfirst=True)


def _row_to_dict(row: solar_reading) -> dict:
    return {
        "device": row.device,
        "ts": row.ts,
        "model_id": row.model_id,
        "nonce": row.nonce,
        "device_state": row.device_state,
        "device_state_name": row.device_state_name,
        "charger_error": row.charger_error,
        "battery_voltage": row.battery_voltage,
        "battery_current": row.battery_current,
        "battery_power": round(row.battery_voltage * row.battery_current, 2),
        "yield_today": row.yield_today,
        "pv_power": row.pv_power,
        "load_current": row.load_current,
        "rssi": row.rssi,
    }


def save_reading(device: str, reading: dict) -> dict:
    session = SessionLocal()
    try:
        row = solar_reading(device=device, ts=int(time.time() * 1000), **reading)
        session.add(row)
        session.commit()
        return _row_to_dict(row)
    finally:
        session.close()


def latest_reading(device: str) -> dict | None:
    session = SessionLocal()
    try:
        row = (
            session.query(solar_reading)
            .filter(solar_reading.device == device)
            .order_by(solar_reading.ts.desc())
            .first()
        )
        return _row_to_dict(row) if row else None
    finally:
        session.close()


def readings_since(device: str, since_ts_ms: int) -> list[dict]:
    session = SessionLocal()
    try:
        rows = (
            session.query(solar_reading)
            .filter(solar_reading.device == device)
            .filter(solar_reading.ts >= since_ts_ms)
            .order_by(solar_reading.ts.asc())
            .all()
        )
        return [_row_to_dict(r) for r in rows]
    finally:
        session.close()


def _shunt_row_to_dict(row: shunt_reading) -> dict:
    return {
        "device": row.device,
        "ts": row.ts,
        "model_id": row.model_id,
        "nonce": row.nonce,
        "remaining_mins": row.remaining_mins,
        "voltage": row.voltage,
        "alarm": row.alarm,
        "aux_mode": row.aux_mode,
        "aux_mode_name": row.aux_mode_name,
        "current": row.current,
        "power": round(row.voltage * row.current, 2) if row.voltage is not None and row.current is not None else None,
        "consumed_ah": row.consumed_ah,
        "soc": row.soc,
        "rssi": row.rssi,
    }


def save_shunt_reading(device: str, reading: dict) -> dict:
    session = SessionLocal()
    try:
        row = shunt_reading(device=device, ts=int(time.time() * 1000), **reading)
        session.add(row)
        session.commit()
        return _shunt_row_to_dict(row)
    finally:
        session.close()


def latest_shunt_reading(device: str) -> dict | None:
    session = SessionLocal()
    try:
        row = (
            session.query(shunt_reading)
            .filter(shunt_reading.device == device)
            .order_by(shunt_reading.ts.desc())
            .first()
        )
        return _shunt_row_to_dict(row) if row else None
    finally:
        session.close()


def shunt_readings_since(device: str, since_ts_ms: int) -> list[dict]:
    session = SessionLocal()
    try:
        rows = (
            session.query(shunt_reading)
            .filter(shunt_reading.device == device)
            .filter(shunt_reading.ts >= since_ts_ms)
            .order_by(shunt_reading.ts.asc())
            .all()
        )
        return [_shunt_row_to_dict(r) for r in rows]
    finally:
        session.close()
