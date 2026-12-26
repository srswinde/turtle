"""Photos uploaded through /app/photos, shown in the mirror slideshow.

Written by the web container (root) and read by the mirror service on the
host (scott) over the shared NFS mount -- so every file and dir is chmodded
readable explicitly (same reason as ``camera._chmod_readable``: root-created
NFS entries can inherit an ACL the mirror user can't read).
"""
from __future__ import annotations

import io
import json
import os
import re
import time
import uuid
from pathlib import Path

from app.settings import settings

MAX_UPLOAD_BYTES = 30 * 1024 * 1024
MAX_EDGE = 2560          # plenty for a 1080p panel, keeps Wi-Fi transfers sane
THUMB_EDGE = 360
_NAME_RE = re.compile(r"^\d{13}-[0-9a-f]{8}\.jpg$")


def photos_dir() -> Path:
    return Path(settings.mirror_photos_dir)


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(name))


def _share(path: Path) -> None:
    """Make a freshly written file readable by the mirror service. The web
    container writes as root, and root-created entries on /mnt/nfs inherit an
    ACL with ``group:adm:---`` that locks out ``scott`` (a member of adm) even
    at mode 0644 -- the mirror then serves a 200 with 0 bytes. Owning the file
    as the photos dir's owner sidesteps the ACL (the owner class wins)."""
    os.chmod(path, 0o644)
    if os.geteuid() == 0:
        st = photos_dir().stat()
        os.chown(path, st.st_uid, st.st_gid)


def _ensure_dirs() -> None:
    for d in (photos_dir(), photos_dir() / "thumbs", photos_dir() / "meta"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o755)
        if os.geteuid() == 0 and d != photos_dir():
            st = photos_dir().stat()
            os.chown(d, st.st_uid, st.st_gid)


def save_upload(data: bytes, *, uploader: str | None = None, device: str | None = None) -> str:
    """Validate + normalize one uploaded image; returns its stored name.
    ``uploader`` (typed name) and ``device`` (signed phone id) are recorded in a
    sidecar so photos can be traced back to who/what sent them.
    Re-encoding applies the EXIF rotation (phone photos) and drops all EXIF,
    including GPS, before the file lands anywhere shared."""
    from PIL import Image, ImageOps

    try:   # iPhone originals are HEIC; PIL can't open them without this
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("file is larger than 30 MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:  # noqa: BLE001 - PIL raises many types, incl. decompression-bomb
        raise ValueError("not a readable image (JPEG, HEIC, PNG, WebP or GIF)") from exc
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
    thumb = img.copy()
    thumb.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.LANCZOS)

    _ensure_dirs()
    name = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}.jpg"
    for path, im, q in ((photos_dir() / "thumbs" / name, thumb, 78), (photos_dir() / name, img, 86)):
        tmp = path.with_suffix(".tmp")
        im.save(tmp, "JPEG", quality=q, optimize=True)
        _share(tmp)
        tmp.rename(path)          # the full-size file appears last, fully written
    if uploader or device:
        meta = photos_dir() / "meta" / (name + ".json")
        meta.write_text(json.dumps({"by": uploader or "", "device": device or "", "ts": int(time.time())}))
        _share(meta)
    return name


def list_photos() -> list[dict]:
    """Newest first: ``{name, ts, by, device}`` (ts = upload time, ms; ``by`` /
    ``device`` blank for photos added before uploader tracking)."""
    d = photos_dir()
    if not d.is_dir():
        return []
    out = [{"name": p.name, "ts": int(p.name.split("-")[0]), **_meta(p.name)}
           for p in d.iterdir() if valid_name(p.name)]
    return sorted(out, key=lambda x: x["ts"], reverse=True)


def _meta(name: str) -> dict:
    try:
        m = json.loads((photos_dir() / "meta" / (name + ".json")).read_text())
        return {"by": str(m.get("by", "")), "device": str(m.get("device", ""))}
    except (OSError, ValueError):
        return {"by": "", "device": ""}


def quota_left(device: str, max_total: int, per_device: int) -> int:
    """How many more photos this phone may add. Guests are limited per phone, so
    photos already in the album never lock anyone out; ``max_total`` is only a
    runaway-disk backstop."""
    items = list_photos()
    mine = sum(1 for p in items if device and p["device"] == device)
    return max(0, min(per_device - mine, max_total - len(items)))


def delete_device(device: str) -> int:
    """Remove every photo sent from one phone. Returns how many."""
    if not re.fullmatch(r"[0-9a-f]{16}", device or ""):
        return 0
    return sum(delete_photo(p["name"]) for p in list_photos() if p["device"] == device)


def safe_serve_path(path: str) -> str | None:
    """Only a photo or its thumbnail is ever served -- never meta/ or anything else."""
    parts = path.split("/")
    if len(parts) == 1 and valid_name(parts[0]):
        return path
    if len(parts) == 2 and parts[0] == "thumbs" and valid_name(parts[1]):
        return path
    return None


def delete_photo(name: str) -> bool:
    if not valid_name(name):
        return False
    gone = False
    for p in (photos_dir() / name, photos_dir() / "thumbs" / name, photos_dir() / "meta" / (name + ".json")):
        try:
            p.unlink()
            gone = True
        except FileNotFoundError:
            pass
    return gone


def photo_slides() -> list[dict]:
    """Each uploaded photo once. How often they show relative to the camera
    frames is the page's job (``mirror_photo_fraction``, sent with the
    slideshow), so the list stays small however many photos there are."""
    return [{"url": f"/mirror/img/photos/{p['name']}", "ts": p["ts"], "score": None}
            for p in list_photos()]
