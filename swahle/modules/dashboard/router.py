"""Dashboard routes (private zone).

Mounted at ``/app`` behind ``require_user``. Serves the dashboard page and the
control/data API the frontend calls (Shelly light/pump, WLED strips, hole/shed
camera data, Cassini decisions).
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app.deps import require_user
from app.settings import settings
from app.templating import templates
from modules.mirror import photos as mirror_photos
from modules.mirror import upload_token
from modules.mirror.upload import render_page
from shared.models import HAS_TURTLE
from shared.staticfiles import serve_file

from .controls import device_snapshots, maybe_pump_alert as _maybe_pump_alert
from .controls import device_options, set_device, toggle_device
from .pump_alert import pump_alert
from .services import hole_manager, registry, shed_manager

log = logging.getLogger("swahle.dashboard")

router = APIRouter(prefix="/app", tags=["private"], dependencies=[Depends(require_user)])

# Public (unauthenticated, LAN) router for device webhooks -> this app.
hooks_router = APIRouter(tags=["hooks"])


@hooks_router.api_route("/hooks/pump", methods=["GET", "POST"], name="pump_hook")
async def pump_hook(state: str = "", token: str = ""):
    if token != settings.hook_token:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    await pump_alert.on_event(state.lower() == "on")
    return JSONResponse({"ok": True, "pump": state})


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    return templates.TemplateResponse(request, "dashboard.html")


@router.get("/controls", response_class=HTMLResponse)
async def controls_page(request: Request):
    return templates.TemplateResponse(request, "controls.html")


# --- Mirror slideshow photos (uploaded here, shown on the smart mirror) ----

@router.get("/photos", response_class=HTMLResponse)
async def photos_page(request: Request):
    return templates.TemplateResponse(request, "photos.html")


@router.get("/api/photos")
async def photos_list():
    return JSONResponse(mirror_photos.list_photos())


@router.post("/api/photos")
async def photos_upload(files: list[UploadFile] = File(...)):
    results = []
    for f in files:
        try:
            data = await f.read(mirror_photos.MAX_UPLOAD_BYTES + 1)
            name = await run_in_threadpool(lambda: mirror_photos.save_upload(data, uploader="owner"))
            results.append({"file": f.filename, "ok": True, "name": name})
        except ValueError as exc:
            results.append({"file": f.filename, "ok": False, "error": str(exc)})
        except OSError as exc:
            log.error("photo upload %s failed: %s", f.filename, exc)
            results.append({"file": f.filename, "ok": False, "error": "could not save"})
    return JSONResponse({"results": results})


@router.delete("/api/photos")
async def photos_delete_device(device: str):
    """Remove everything one phone uploaded."""
    return JSONResponse({"removed": mirror_photos.delete_device(device)})


@router.delete("/api/photos/{name}")
async def photos_delete(name: str):
    if not mirror_photos.delete_photo(name):
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"ok": True})


@router.get("/photos/img/{path:path}", include_in_schema=False)
async def photos_img(path: str):
    safe = mirror_photos.safe_serve_path(path)
    return serve_file(mirror_photos.photos_dir(), safe) if safe else JSONResponse({"error": "not found"}, status_code=404)


@router.get("/controls/{device_id}", response_class=HTMLResponse)
async def wled_page(request: Request, device_id: str):
    try:
        dev = registry.get(device_id)
    except KeyError:
        return HTMLResponse("Unknown device", status_code=404)
    if dev.kind != "wled":
        return HTMLResponse("No extended controls for this device", status_code=404)
    return templates.TemplateResponse(request, "wled.html")


# --- Cassini (hole-cam recent detection) -----------------------------------

async def _cassini_response() -> Response:
    detection = hole_manager.recent_detection()
    if detection is None:
        try:
            await hole_manager.refresh()
        except Exception as exc:  # noqa: BLE001
            log.error("cassini refresh failed: %s", exc)
            return JSONResponse({"error": "Cassini data unavailable"}, status_code=503)
        detection = hole_manager.recent_detection()
    if detection is None:
        return Response(status_code=204)
    return JSONResponse({"detection": detection})


@router.get("/api/cassini")
async def cassini_get():
    return await _cassini_response()


@router.post("/api/cassini")
async def cassini_post():
    try:
        await hole_manager.refresh()
    except Exception as exc:  # noqa: BLE001
        log.error("cassini refresh failed: %s", exc)
        return JSONResponse({"error": "Cassini data unavailable"}, status_code=503)
    detection = hole_manager.recent_detection()
    if detection is None:
        return Response(status_code=204)
    return JSONResponse({"detection": detection})


@router.post("/api/cassini/decision")
async def cassini_decision(request: Request):
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "Invalid JSON payload"}, status_code=400)

    decision = payload.get("decision") or {}
    timestamp = decision.get("timestamp")
    has_cassini = decision.get("hasCassini")
    if timestamp is None or not isinstance(has_cassini, bool):
        return JSONResponse(
            {"error": "timestamp and hasCassini are required"}, status_code=400
        )
    try:
        await hole_manager.is_cassini(int(timestamp), has_cassini)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        log.error("failed to persist cassini decision: %s", exc)
        return JSONResponse(
            {"error": "Unable to persist cassini decision"}, status_code=500
        )
    return JSONResponse({"ok": True})


# --- Shelly relays (light + pump) ------------------------------------------

async def _relay_state(device_id: str) -> Response:
    device = registry.get(device_id)
    try:
        state = await device.state()
    except Exception as exc:  # noqa: BLE001
        log.error("%s status failed: %s", device_id, exc)
        cached = device.cached_state() if hasattr(device, "cached_state") else {"on": False}
        return JSONResponse(
            {"error": f"{device_id} status unavailable", "on": cached["on"]},
            status_code=503,
        )
    return JSONResponse({"on": state["on"]})


async def _relay_toggle(device_id: str) -> Response:
    device = registry.get(device_id)
    state = await device.toggle()
    return JSONResponse({"on": state["on"]})


@router.get("/api/light")
async def light_status():
    return await _relay_state("light")


@router.post("/api/light/toggle")
async def light_toggle():
    return await _relay_toggle("light")


@router.get("/api/pump")
async def pump_status():
    return await _relay_state("pump")


@router.post("/api/pump/toggle")
async def pump_toggle():
    return await _relay_toggle("pump")


# The BLU gateway re-POSTs the same advertisement several times per physical
# press (each advert shares one BTHome packet-id). Track the last handled pid so
# a single press toggles the pump exactly once instead of flapping.
_last_button_pid: int | None = None


async def _handle_button_payload(payload: dict) -> JSONResponse:
    """Decode a BTHome button payload → toggle pump/light (ported verbatim).

    Shared by the authenticated ``/app/api/buttons`` route and the token-gated
    ``/hooks/buttons`` webhook the LAN Shelly BLU gateway posts to.
    """
    global _last_button_pid

    # 2026-09-05: the BLU gateway sometimes posts "decoded": null for an
    # advert it couldn't parse (not just an absent key) -- `"data" not in
    # None` raised TypeError and 500'd the webhook ~4x/day. Guard the value,
    # not just its presence.
    decoded = payload.get("decoded")
    if not decoded or "data" not in decoded:
        return JSONResponse({"error": "No buttons decoded data"}, status_code=503)

    presses = []
    pid = None
    for kv in decoded["data"]:
        key = list(kv.keys())[0]
        if key == "pid":
            pid = list(kv.values())[0]
        elif key == "Button":
            presses.append(list(kv.values())[0])

    # De-dupe repeated adverts of the same press (same packet-id).
    if pid is not None and pid == _last_button_pid:
        state = await registry.get("pump").state()
        return JSONResponse({"pump_state": state["on"], "deduped": True})
    _last_button_pid = pid

    if len(presses) > 0 and presses[0] > 0:
        await registry.get("pump").toggle()
    if len(presses) > 1 and presses[1] > 0:
        await registry.get("light").toggle()

    state = await registry.get("pump").state()
    await pump_alert.on_event(bool(state["on"]))
    return JSONResponse({"pump_state": state["on"]})


@router.post("/api/buttons")
async def buttons(request: Request):
    """Hardware button decode → toggle pump/light (authenticated, /app zone)."""
    return await _handle_button_payload(await request.json())


@hooks_router.post("/hooks/buttons", name="buttons_hook")
async def buttons_hook(request: Request, token: str = ""):
    """LAN webhook for the Shelly BLU gateway (no Cloudflare Access on-device).

    Same shared-secret ``token`` pattern as ``/hooks/pump`` — the gateway can't
    present a Cloudflare Access JWT, so this stays off the authenticated router.
    """
    if token != settings.hook_token:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return await _handle_button_payload(await request.json())


# --- WLED strips ------------------------------------------------------------

@router.get("/api/wled/{device}")
async def wled_state(device: str):
    try:
        return JSONResponse(await registry.get(device).state())
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        log.error("WLED state failed for %s: %s", device, exc)
        return JSONResponse({"error": "WLED controller unavailable"}, status_code=503)


@router.post("/api/wled/{device}/power")
async def wled_power(device: str, request: Request):
    try:
        payload = await request.json()
        return JSONResponse(await registry.get(device).set(on=bool(payload.get("on", False))))
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        log.error("WLED power failed for %s: %s", device, exc)
        return JSONResponse({"error": "WLED power update failed"}, status_code=503)


@router.post("/api/wled/{device}/color")
async def wled_color(device: str, request: Request):
    try:
        payload = await request.json()
        return JSONResponse(await registry.get(device).set(color=payload.get("color")))
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        log.error("WLED color failed for %s: %s", device, exc)
        return JSONResponse({"error": "WLED color update failed"}, status_code=503)


# --- Generic device controls (registry-driven) ----------------------------

@router.get("/api/devices")
async def list_devices():
    """Every device with its current state, fetched concurrently."""
    return JSONResponse(await device_snapshots())


@router.post("/api/devices/{device_id}/set")
async def device_set(device_id: str, request: Request):
    body = await request.json()
    try:
        return JSONResponse(await set_device(device_id, **body))
    except KeyError:
        return JSONResponse({"error": f"Unknown device: {device_id}"}, status_code=404)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        log.error("device %s set failed: %s", device_id, exc)
        return JSONResponse({"error": f"{device_id} unavailable"}, status_code=503)


@router.get("/api/devices/{device_id}/options")
async def device_opts(device_id: str):
    try:
        return JSONResponse(await device_options(device_id))
    except KeyError:
        return JSONResponse({"error": f"Unknown device: {device_id}"}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        log.error("device %s options failed: %s", device_id, exc)
        return JSONResponse({"error": f"{device_id} unavailable"}, status_code=503)


@router.post("/api/devices/{device_id}/toggle")
async def device_toggle(device_id: str):
    try:
        return JSONResponse(await toggle_device(device_id))
    except KeyError:
        return JSONResponse({"error": f"Unknown device: {device_id}"}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        log.error("device %s toggle failed: %s", device_id, exc)
        return JSONResponse({"error": f"{device_id} unavailable"}, status_code=503)


# --- Webhook management (Shelly device webhooks) ---------------------------

def _shelly_devices():
    return [d for d in registry.all() if getattr(d, "kind", None) == "shelly"]


@router.get("/webhooks", response_class=HTMLResponse)
async def webhooks_page(request: Request):
    return templates.TemplateResponse(request, "webhooks.html")


@router.get("/api/webhooks")
async def api_list_webhooks():
    out = []
    for d in _shelly_devices():
        try:
            hooks = await d.list_webhooks()
            reachable = True
        except Exception as exc:  # noqa: BLE001
            log.warning("webhook list failed for %s: %s", d.id, exc)
            hooks, reachable = [], False
        out.append({"device": d.id, "reachable": reachable, "hooks": hooks})
    return JSONResponse({"devices": out, "hook_base_url": settings.hook_base_url})


@router.post("/api/webhooks/pump-alert/enable")
async def enable_pump_alert_webhooks():
    pump = registry.get(settings.pump_alert_pump)
    base = settings.hook_base_url.rstrip("/")
    tok = settings.hook_token
    try:
        for h in await pump.list_webhooks():                       # clear old ones first
            if str(h.get("name", "")).startswith("swahle-pump-alert"):
                await pump.delete_webhook(h["id"])
        await pump.create_webhook("switch.on", [f"{base}/hooks/pump?state=on&token={tok}"],
                                  name="swahle-pump-alert-on")
        await pump.create_webhook("switch.off", [f"{base}/hooks/pump?state=off&token={tok}"],
                                  name="swahle-pump-alert-off")
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse({"ok": True})


@router.post("/api/webhooks/pump-alert/disable")
async def disable_pump_alert_webhooks():
    pump = registry.get(settings.pump_alert_pump)
    try:
        for h in await pump.list_webhooks():
            if str(h.get("name", "")).startswith("swahle-pump-alert"):
                await pump.delete_webhook(h["id"])
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse({"ok": True})


# --- Camera data ------------------------------------------------------------

@router.get("/api/shed-camera")
async def shed_camera_data():
    latest = await shed_manager.latest()
    if latest is None:
        try:
            latest = await shed_manager.refresh()
        except Exception as exc:  # noqa: BLE001
            log.error("shed camera refresh failed: %s", exc)
            return JSONResponse({"error": "Shed camera data unavailable"}, status_code=503)
    return JSONResponse({"records": latest.to_dict(orient="records")})


@router.get("/api/hole-camera")
async def hole_camera_data():
    latest = await hole_manager.latest()
    if latest is None:
        try:
            latest = await hole_manager.refresh()
        except Exception as exc:  # noqa: BLE001
            log.error("hole camera refresh failed: %s", exc)
            return JSONResponse({"error": "Hole camera data unavailable"}, status_code=503)

    if latest is None or latest.empty:
        return JSONResponse({"records": []})

    # One representative row per detection group, newest first.
    latest = latest.groupby(level=0).apply(lambda x: x.loc[x["path"].idxmax()])
    latest.sort_index(level=1, ascending=False, inplace=True)

    def has_turtle_int(x: Any) -> int:
        if x == HAS_TURTLE.YES:
            return 1
        if x == HAS_TURTLE.NO:
            return 0
        return -1

    latest["hasTurtle"] = latest["hasTurtle"].apply(has_turtle_int)
    return JSONResponse({"records": latest.to_dict(orient="records")})


# --- Camera image serving ---------------------------------------------------

@router.get("/hole-cam/images/{path:path}")
async def hole_cam_image(path: str):
    return serve_file(settings.hole_cam_dir, path)


@router.get("/shed-cam/images/{path:path}")
async def shed_cam_image(path: str):
    return serve_file(settings.shed_cam_dir, path)


# --- Dashboard frontend assets (api.js, dashboard.js, fonts) ----------------

@router.get("/dashboard-static/{path:path}")
async def dashboard_static(path: str):
    return serve_file(settings.dashboard_assets_dir, path)


# --- Guest photo upload (PUBLIC -- reached via the QR on the mirror) --------
#
# Not behind Cloudflare Access: the gate is a short-lived signed token in the
# QR (see modules/mirror/upload_token.py), then a session cookie, plus optional
# Turnstile. Guests can add photos but never list or delete them.

guest_router = APIRouter(tags=["guest-upload"])
_g_short: dict[str, deque] = defaultdict(deque)   # per-IP, 10 min
_g_day: dict[str, deque] = defaultdict(deque)     # per-IP, 24 h
_EXPIRED = ("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<body style='font-family:system-ui;background:#0b0b0b;color:#eee;display:flex;min-height:100vh;"
            "align-items:center;justify-content:center;text-align:center;padding:24px'>"
            "<div><h2>This link has expired</h2><p style='color:#aaa'>Scan the QR code on the smart mirror again "
            "to add photos.</p></div>")


def _client_ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _guest_limited(ip: str) -> bool:
    now = time.monotonic()
    for q, window, cap in ((_g_short[ip], 600, 40), (_g_day[ip], 86400, 200)):
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= cap:
            return True
    _g_short[ip].append(now)
    _g_day[ip].append(now)
    return False


def _turnstile_on() -> bool:
    return bool(settings.turnstile_site_key and settings.turnstile_secret)


def _set_cookie(resp: Response, key: str, value: str, max_age: int) -> None:
    resp.set_cookie(key, value, max_age=max_age, httponly=True, samesite="lax", secure=True)


def _ensure_device(request: Request, resp: Response) -> None:
    if upload_token.device_id(request.cookies.get("up_dev")) is None:
        _set_cookie(resp, "up_dev", upload_token.new_device(), upload_token.DEVICE_TTL)


@guest_router.get("/add-photos", include_in_schema=False)
async def guest_page(request: Request, t: str = ""):
    if not upload_token.configured():
        return HTMLResponse("Photo upload isn't set up yet.", status_code=503)
    if t and upload_token.token_ok(t):               # fresh scan: start a session, drop the token from the URL
        _, verified = upload_token.session_state(request.cookies.get("up_session"))
        resp = RedirectResponse("/add-photos", status_code=303)
        _set_cookie(resp, "up_session", upload_token.make_session(verified), upload_token.SESSION_TTL)
        _ensure_device(request, resp)
        return resp
    valid, _ = upload_token.session_state(request.cookies.get("up_session"))
    if not valid:
        return HTMLResponse(_EXPIRED, status_code=403, headers={"Cache-Control": "no-store"})
    ts = _turnstile_on()
    resp = HTMLResponse(render_page("/add-photos/upload", "/add-photos/verify" if ts else "",
                                    settings.turnstile_site_key if ts else ""),
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
    _ensure_device(request, resp)
    return resp


@guest_router.post("/add-photos/verify", include_in_schema=False)
async def guest_verify(request: Request):
    """Turnstile check, once per session; upgrades the session cookie."""
    import httpx

    valid, _ = upload_token.session_state(request.cookies.get("up_session"))
    if not valid or not _turnstile_on():
        return JSONResponse({"ok": False}, status_code=403)
    body = await request.json()
    try:
        async with httpx.AsyncClient(timeout=8.0) as c:
            r = await c.post("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                             data={"secret": settings.turnstile_secret, "response": str(body.get("token", "")),
                                   "remoteip": _client_ip(request)})
        ok = bool(r.json().get("success"))
    except Exception as exc:  # noqa: BLE001
        log.warning("turnstile verify failed: %s", exc)
        ok = False
    if not ok:
        return JSONResponse({"ok": False}, status_code=403)
    resp = JSONResponse({"ok": True})
    _set_cookie(resp, "up_session", upload_token.make_session(True), upload_token.SESSION_TTL)
    return resp


@guest_router.post("/add-photos/upload", include_in_schema=False)
async def guest_upload(request: Request, files: list[UploadFile] = File(...), name: str = Form("")):
    valid, verified = upload_token.session_state(request.cookies.get("up_session"))
    if not valid or (_turnstile_on() and not verified):
        return JSONResponse({"results": [{"ok": False, "error": "this link has expired, scan the code on the mirror again"}]},
                            status_code=403)
    who = upload_token.clean_name(name)
    if not who:
        return JSONResponse({"results": [{"ok": False, "error": "please enter your name first"}]}, status_code=400)
    if _guest_limited(_client_ip(request)):
        return JSONResponse({"results": [{"ok": False, "error": "too many uploads, try again later"}]}, status_code=429)
    device = upload_token.device_id(request.cookies.get("up_dev"))
    results = []
    left = await run_in_threadpool(mirror_photos.quota_left, device, settings.mirror_photos_max,
                                   settings.mirror_photos_per_device)
    for f in files[:10]:
        if left <= 0:
            results.append({"file": f.filename, "ok": False,
                            "error": "you've sent the most photos one phone can add -- ask Scott if you need more"})
            continue
        left -= 1
        try:
            data = await f.read(mirror_photos.MAX_UPLOAD_BYTES + 1)
            saved = await run_in_threadpool(lambda: mirror_photos.save_upload(data, uploader=who, device=device))
            results.append({"file": f.filename, "ok": True, "name": saved})
        except ValueError as exc:
            results.append({"file": f.filename, "ok": False, "error": str(exc)})
        except OSError as exc:
            log.error("guest upload %s failed: %s", f.filename, exc)
            results.append({"file": f.filename, "ok": False, "error": "could not save"})
    return JSONResponse({"results": results})
