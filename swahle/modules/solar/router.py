"""Solar telemetry routes: LAN webhook (Shelly BLU gateway) + private read API."""
from __future__ import annotations

import base64
import dataclasses
import logging
import time

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from app.deps import require_user
from app.settings import settings
from app.templating import templates

from .models import (
    latest_reading,
    latest_shunt_reading,
    readings_since,
    save_reading,
    save_shunt_reading,
    shunt_readings_since,
)
from .events import derive_events, is_step
from .link_check import link_monitor
from .low_voltage import low_voltage_guard
from .victron import (
    VictronDecodeError,
    decrypt_manufacturer_data,
    parse_battery_monitor,
    parse_solar_charger,
)

log = logging.getLogger("swahle.solar")

router = APIRouter(prefix="/app", tags=["private"], dependencies=[Depends(require_user)])

# Public (unauthenticated, LAN) router for the Shelly BLU gateway's webhook.
hooks_router = APIRouter(tags=["hooks"])

_last_shunt: dict[str, dict] = {}   # previous stored shunt reading per device, for step detection


def _device_for_mac(mac: str) -> str | None:
    mac = mac.lower()
    for device_id, cfg in settings.solar_devices.items():
        if cfg.get("mac", "").lower() == mac:
            return device_id
    return None


def _manufacturer_data(raw: bytes) -> bytes | None:
    """Pull the 0xFF (Manufacturer Specific Data) AD structure out of a raw advert."""
    i = 0
    mfg = None
    while i < len(raw):
        length = raw[i]
        if length == 0 or i + 1 + length > len(raw):
            break
        ad_type, value = raw[i + 1], raw[i + 2:i + 1 + length]
        if ad_type == 0xFF:
            mfg = value
        i += 1 + length
    return mfg


@hooks_router.post("/hooks/solar", name="solar_hook")
async def solar_hook(request: Request, token: str = ""):
    """LAN webhook: the Shelly BLU gateway posts the still-encrypted BLE advert here."""
    if token != settings.hook_token:
        return JSONResponse({"error": "forbidden"}, status_code=403)

    payload = await request.json()
    mac = str(payload.get("addr", ""))
    device_id = _device_for_mac(mac)
    if device_id is None:
        return JSONResponse({"error": f"unknown solar device: {mac}"}, status_code=404)

    adv_b64 = payload.get("adv_b64")
    if not adv_b64:
        return JSONResponse({"error": "missing adv_b64"}, status_code=400)

    mfg = _manufacturer_data(base64.b64decode(adv_b64))
    if mfg is None:
        return JSONResponse({"error": "no manufacturer data in advertisement"}, status_code=400)

    device_cfg = settings.solar_devices[device_id]
    kind = device_cfg.get("kind", "solar_charger")
    key = bytes.fromhex(device_cfg["aes_key"])
    try:
        plaintext = decrypt_manufacturer_data(mfg, key)
        model_id = mfg[3] | (mfg[4] << 8)
        nonce = mfg[7] | (mfg[8] << 8)
        if kind == "battery_monitor":
            reading = parse_battery_monitor(plaintext, model_id=model_id, nonce=nonce)
        else:
            reading = parse_solar_charger(plaintext, model_id=model_id, nonce=nonce)
    except VictronDecodeError as exc:
        log.warning("solar decode failed for %s: %s", device_id, exc)
        return JSONResponse({"error": str(exc)}, status_code=422)

    entry = dataclasses.asdict(reading)
    entry["rssi"] = payload.get("rssi")
    if kind == "battery_monitor":
        stored = await run_in_threadpool(save_shunt_reading, device_id, entry)
        prev = _last_shunt.get(device_id)
        _last_shunt[device_id] = stored
        link_monitor.feed_shunt(stored)
        if prev is not None and is_step(prev, stored):
            log.warning("shunt voltage step %.2f -> %.2f V at steady %.2f A: a battery or "
                        "connection dropped out/rejoined the bus", prev["voltage"],
                        stored["voltage"], stored["current"])
        try:
            await low_voltage_guard.feed(entry.get("voltage"))
        except Exception as exc:  # noqa: BLE001 - never fail the telemetry ingest
            log.error("low-voltage guard failed: %s", exc)
    else:
        stored = await run_in_threadpool(save_reading, device_id, entry)
        link_monitor.feed_mppt(stored)
    return JSONResponse({"ok": True, "reading": stored})


@router.get("/solar", response_class=HTMLResponse)
async def solar_page(request: Request):
    return templates.TemplateResponse(request, "solar.html", {
        "devices": settings.solar_devices,
        "bank_series": settings.bank_series,
    })


@router.get("/api/solar/cutoff")
async def solar_cutoff():
    return JSONResponse(low_voltage_guard.status())


@router.get("/api/solar/link")
async def solar_link():
    return JSONResponse(link_monitor.status())


@router.get("/api/solar/latest")
async def solar_latest(device: str = "mppt"):
    reading = await run_in_threadpool(latest_reading, device)
    if reading is None:
        return JSONResponse({"error": f"no readings for {device}"}, status_code=404)
    return JSONResponse(reading)


@router.get("/api/solar/history")
async def solar_history(device: str = "mppt", hours: float = Query(default=24.0, gt=0, le=24 * 30)):
    since_ms = int((time.time() - hours * 3600) * 1000)
    rows = await run_in_threadpool(readings_since, device, since_ms)
    return JSONResponse({"device": device, "hours": hours, "readings": rows})


@router.get("/api/solar/shunt/latest")
async def shunt_latest(device: str = "shunt"):
    reading = await run_in_threadpool(latest_shunt_reading, device)
    if reading is None:
        return JSONResponse({"error": f"no readings for {device}"}, status_code=404)
    return JSONResponse(reading)


@router.get("/api/solar/shunt/history")
async def shunt_history(device: str = "shunt", hours: float = Query(default=24.0, gt=0, le=24 * 30)):
    since_ms = int((time.time() - hours * 3600) * 1000)
    rows = await run_in_threadpool(shunt_readings_since, device, since_ms)
    return JSONResponse({"device": device, "hours": hours, "readings": rows})


@router.get("/api/solar/events")
async def solar_events(device: str = "shunt", hours: float = Query(default=168.0, gt=0, le=24 * 30)):
    now_ms = int(time.time() * 1000)
    rows = await run_in_threadpool(shunt_readings_since, device, now_ms - int(hours * 3600 * 1000))
    return JSONResponse({"device": device, "hours": hours, **derive_events(rows, now_ms=now_ms)})
