"""Guest photo upload for the smart mirror -- the QR on screen and its LAN page.

The QR encodes a short-lived signed link to the PUBLIC upload page on the web
app (``dashboard.router.guest_router``) when ``mirror_public_upload_base`` is
set, so guests don't need to be on the Wi-Fi; the signing key is shared with
that process (see :mod:`.upload_token`). The page below, on this LAN-only app,
stays as a fallback for people already on the network.

Every upload records who sent it (a typed name) and from which phone (a signed
device cookie). Rate-limited and capped so it can't be used to fill the disk.
"""
from __future__ import annotations

import io
import time
from collections import defaultdict, deque

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from app.settings import settings

from . import photos, upload_token

router = APIRouter()

_WINDOW_S, _MAX_PER_WINDOW = 600, 40
_hits: dict[str, deque] = defaultdict(deque)


def upload_url() -> str:
    """What the QR encodes: the public page + a fresh signed token, else the LAN page."""
    base = settings.mirror_public_upload_base.rstrip("/")
    if base:
        return f"{base}/add-photos?t={upload_token.make_token()}"
    return settings.mirror_upload_url or \
        f"http://{settings.mirror_bind_host}:{settings.mirror_port}/mirror/upload"


def render_page(upload: str, verify: str = "", ts_key: str = "") -> str:
    html = (settings.mirror_static_dir / "upload.html").read_text()
    return html.replace("__UPLOAD__", upload).replace("__VERIFY__", verify).replace("__TS_KEY__", ts_key)


def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    q = _hits[ip]
    while q and now - q[0] > _WINDOW_S:
        q.popleft()
    if len(q) >= _MAX_PER_WINDOW:
        return True
    q.append(now)
    return False


@router.get("/mirror/upload", include_in_schema=False)
async def upload_page(request: Request):
    resp = HTMLResponse(render_page("/mirror/api/upload"), headers={"Cache-Control": "no-store"})
    if upload_token.device_id(request.cookies.get("up_dev")) is None:
        resp.set_cookie("up_dev", upload_token.new_device(create=True), max_age=upload_token.DEVICE_TTL,
                        httponly=True, samesite="lax", secure=False)   # LAN http://<ip>:8800
    return resp


@router.get("/mirror/qr.svg", include_in_schema=False)
async def qr_svg():
    import segno

    buf = io.BytesIO()
    segno.make(upload_url(), error="m").save(buf, kind="svg", scale=8, border=2,
                                             dark="#000000", light="#ffffff", xmldecl=False)
    # the token inside rotates, so the browser must re-fetch this, not cache it
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.post("/mirror/api/upload", include_in_schema=False)
async def upload(request: Request, files: list[UploadFile] = File(...), name: str = Form("")):
    who = upload_token.clean_name(name)
    if not who:
        return JSONResponse({"results": [{"ok": False, "error": "please enter your name first"}]}, status_code=400)
    ip = request.client.host if request.client else "?"
    if _rate_limited(ip):
        return JSONResponse({"results": [{"ok": False, "error": "too many uploads, try again in a few minutes"}]},
                            status_code=429)
    device = upload_token.device_id(request.cookies.get("up_dev"))
    results = []
    left = await run_in_threadpool(photos.quota_left, device, settings.mirror_photos_max,
                                   settings.mirror_photos_per_device)
    for f in files[:10]:
        if left <= 0:
            results.append({"file": f.filename, "ok": False,
                            "error": "you've sent the most photos one phone can add -- ask Scott if you need more"})
            continue
        left -= 1
        try:
            data = await f.read(photos.MAX_UPLOAD_BYTES + 1)
            saved = await run_in_threadpool(lambda: photos.save_upload(data, uploader=who, device=device))
            results.append({"file": f.filename, "ok": True, "name": saved})
        except ValueError as exc:
            results.append({"file": f.filename, "ok": False, "error": str(exc)})
        except OSError:
            results.append({"file": f.filename, "ok": False, "error": "could not save"})
    return JSONResponse({"results": results})
