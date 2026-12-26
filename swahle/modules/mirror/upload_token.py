"""Signed, expiring credentials for guest photo upload.

Used by BOTH the LAN-only mirror app (which renders the QR) and the public web
app (which accepts the upload) -- two processes, so everything is stateless
HMACs over one shared secret file. Nothing here is a login; it only proves
"this visitor scanned the QR on the mirror recently".

* QR token   ``<slot>.<mac>``  -- rotates every ``SLOT`` seconds; the current
  and previous slot are accepted, so a scanned link is good for 10-20 min and
  a copied-and-shared one goes stale on its own.
* Session    ``<exp>.<verified>.<mac>`` -- set when a valid token is scanned,
  lets the guest keep uploading a batch after the QR rotates. ``verified`` is
  1 once a Cloudflare Turnstile check passed (only enforced if configured).
* Device id  ``<id>.<mac>`` -- long-lived; tags every photo with the phone
  that sent it.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from pathlib import Path

from app.settings import settings

SLOT = 600
SESSION_TTL = 2 * 3600
DEVICE_TTL = 2 * 365 * 24 * 3600

_secret: bytes | None = None


def _secret_bytes(create: bool) -> bytes | None:
    """The shared secret. Only the mirror app (``create=True``, runs as the
    file's owner) ever creates it; the web container just reads it."""
    global _secret
    if _secret:
        return _secret
    path = Path(settings.mirror_upload_secret_path)
    try:
        _secret = path.read_bytes().strip() or None
    except OSError:
        _secret = None
    if _secret is None and create:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(secrets.token_hex(32).encode())
        except FileExistsError:
            pass
        _secret = path.read_bytes().strip() or None
    return _secret


def configured() -> bool:
    return _secret_bytes(False) is not None


def _mac(kind: str, payload: str, create: bool = False) -> str:
    key = _secret_bytes(create)
    if key is None:
        raise RuntimeError("upload secret not set up yet")
    return hmac.new(key, f"{kind}:{payload}".encode(), hashlib.sha256).hexdigest()


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# --- QR token -----------------------------------------------------------

def make_token(now: float | None = None) -> str:
    slot = int((now or time.time()) // SLOT)
    return f"{slot}.{_mac('tok', str(slot), create=True)[:24]}"


def token_ok(token: str, now: float | None = None) -> bool:
    try:
        slot_s, mac = token.split(".", 1)
        slot = int(slot_s)
        cur = int((now or time.time()) // SLOT)
        return slot in (cur, cur - 1) and _eq(mac, _mac("tok", slot_s)[:24])
    except (ValueError, RuntimeError):
        return False


# --- session ------------------------------------------------------------

def make_session(verified: bool = False, now: float | None = None) -> str:
    exp = int((now or time.time()) + SESSION_TTL)
    v = "1" if verified else "0"
    return f"{exp}.{v}.{_mac('sess', f'{exp}:{v}')}"


def session_state(value: str | None, now: float | None = None) -> tuple[bool, bool]:
    """(valid, verified) for a session cookie value."""
    try:
        exp_s, v, mac = (value or "").split(".", 2)
        if int(exp_s) < (now or time.time()) or v not in ("0", "1"):
            return False, False
        return (True, v == "1") if _eq(mac, _mac("sess", f"{exp_s}:{v}")) else (False, False)
    except (ValueError, RuntimeError):
        return False, False


# --- device id ----------------------------------------------------------

def new_device(create: bool = False) -> str:
    did = secrets.token_hex(8)
    return f"{did}.{_mac('dev', did, create=create)[:20]}"


def device_id(value: str | None) -> str | None:
    """The bare id if the cookie is one we issued, else None."""
    try:
        did, mac = (value or "").split(".", 1)
        return did if re.fullmatch(r"[0-9a-f]{16}", did) and _eq(mac, _mac("dev", did)[:20]) else None
    except (ValueError, RuntimeError):
        return None


def clean_name(raw: str | None) -> str:
    """Display name a guest typed: printable, single-spaced, max 40 chars."""
    s = re.sub(r"[\x00-\x1f\x7f<>]", "", raw or "")
    return re.sub(r"\s+", " ", s).strip()[:40]
