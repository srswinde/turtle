"""Slideshow pool builder.

The mirror's ambient state is a shuffle of past high-probability shed-cam
tortoise detections. People must never appear on it, so every candidate frame
is vetted three ways before it can enter the pool:

1. ``shed_camera_metadata.is_human_detected`` -- the camera's own human flag.
2. a nearby ``shed_camera_resnet_detection`` row with ``class_name='person'``.
3. an OWLv2 re-check with a "person" prompt (``mirror_slide_person_threshold``).

Verdicts are cached in ``mirror_slide`` so this only pays the cost once per
frame. ``build_pool`` runs on a slow loop in the mirror app; ``current_pool``
is what the client fetches.
"""
from __future__ import annotations

import logging

from starlette.concurrency import run_in_threadpool

from app.settings import settings
from shared.db import SessionLocal
from shared.models import (
    HAS_HUMAN,
    shed_camera_metadata,
    shed_camera_resnet_detection,
)

from .models import clean_slides, get_ok_map, get_verdicts, save_verdict
from .paths import shed_path_to_url

log = logging.getLogger("swahle.mirror.slides")

_PERSON_PROMPTS = ["a person", "people", "a man", "a woman"]
_NEAR_MS = 3000  # a resnet 'person' row this close to the frame counts as the same scene


def _candidate_rows() -> list[dict]:
    """Top tortoise detections in the window, best score first. Overfetched so
    rejections still leave a full pool."""
    import datetime as dt

    from modules.naturalist.models import shed_detection

    cutoff = int(
        (dt.datetime.now() - dt.timedelta(days=settings.mirror_slide_window_days)).timestamp()
        * 1000
    )
    session = SessionLocal()
    try:
        rows = (
            session.query(shed_detection.ts, shed_detection.score, shed_detection.path)
            .filter(shed_detection.ts >= cutoff)
            .order_by(shed_detection.score.desc())
            .limit(settings.mirror_slide_pool_size * 12)
            .all()
        )
        # Every scanner hit is logged now, so one long visit yields many
        # near-identical frames. Keep only the best-scoring frame per visit
        # (rows are score-descending, so the first seen in a visit wins).
        gap_ms = settings.shed_session_gap_seconds * 1000
        picked: list[dict] = []
        for r in rows:
            if not r.path or any(abs(r.ts - p["ts"]) <= gap_ms for p in picked):
                continue
            picked.append({"ts": r.ts, "score": r.score, "path": r.path})
        return picked[: settings.mirror_slide_pool_size * 3]
    finally:
        session.close()


def _has_person_in_db(ts: int) -> bool:
    session = SessionLocal()
    try:
        meta = (
            session.query(shed_camera_metadata.is_human_detected)
            .filter(shed_camera_metadata.timestamp == ts)
            .first()
        )
        if meta and meta.is_human_detected == HAS_HUMAN.YES:
            return True
        hit = (
            session.query(shed_camera_resnet_detection.timestamp)
            .filter(shed_camera_resnet_detection.timestamp >= ts - _NEAR_MS)
            .filter(shed_camera_resnet_detection.timestamp <= ts + _NEAR_MS)
            .filter(shed_camera_resnet_detection.class_name == "person")
            .first()
        )
        return hit is not None
    finally:
        session.close()


async def _owlv2_has_person(data: bytes) -> bool:
    from modules.naturalist.acquisition import _detect_tortoise  # reuse the ml_service call

    try:
        hit = await _detect_tortoise(data, prompts=_PERSON_PROMPTS)
    except Exception as exc:  # noqa: BLE001
        log.warning("OWLv2 person re-check failed: %s", exc)
        return True  # can't verify -> don't risk it
    return bool(hit and hit["score"] > settings.mirror_slide_person_threshold)


async def _vet_one(path: str, ts: int, score: float | None) -> None:
    """Judge one frame and cache the verdict (same table the slideshow uses)."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        reason, ok = "unreadable", False
    else:
        if await run_in_threadpool(_has_person_in_db, ts):
            reason, ok = "meta", False
        elif await _owlv2_has_person(data):
            reason, ok = "owlv2", False
        else:
            reason, ok = "clean", True
    await run_in_threadpool(save_verdict, path=path, ts=ts, score=score or 0.0, ok=ok, reason=reason)


def _recent_shed_frames(since_ms: int) -> list[dict]:
    """Every shed frame Cassini's day can show since ``since_ms``: all scanner
    hits plus the entry-walk frames."""
    from modules.naturalist.models import shed_detection, shed_session_entry

    session = SessionLocal()
    try:
        frames = {
            r.path: {"path": r.path, "ts": r.ts, "score": r.score}
            for r in session.query(shed_detection.path, shed_detection.ts, shed_detection.score)
            .filter(shed_detection.ts >= since_ms).all() if r.path
        }
        for r in session.query(shed_session_entry).filter(shed_session_entry.session_start >= since_ms).all():
            for p, t in ((r.entry_path, r.entry_ts), (r.empty_path, r.empty_ts)):
                if p and p not in frames and t:
                    frames[p] = {"path": p, "ts": t, "score": r.entry_score}
        return list(frames.values())
    finally:
        session.close()


def recent_cutoff_ms() -> int:
    import datetime as dt

    midnight = dt.datetime.combine(dt.date.today(), dt.time.min)
    return int((midnight - dt.timedelta(days=1)).timestamp() * 1000)


async def vet_recent_shed(limit: int = 400) -> int:
    """Person-check yesterday's and today's Cassini's-day frames. Returns the
    number newly judged (capped per call so one tick stays short)."""
    frames = await run_in_threadpool(_recent_shed_frames, recent_cutoff_ms())
    known = await run_in_threadpool(get_ok_map, [f["path"] for f in frames])
    todo = sorted((f for f in frames if f["path"] not in known), key=lambda f: -f["ts"])[:limit]
    for f in todo:
        await _vet_one(f["path"], f["ts"], f["score"])
    if todo:
        log.info("shed day vet: judged %d frame(s)", len(todo))
    return len(todo)


def filter_shed_day(detections: list[dict], entries: dict[int, dict]) -> None:
    """Drop frames with a person from Cassini's day, in place. A frame is shown
    only if vetted clean; for yesterday/today (the vetted window) an unvetted
    frame is hidden too until the vetter catches up. Older days are shown unless
    a verdict says otherwise."""
    cutoff = recent_cutoff_ms()
    paths = [d["path"] for d in detections if d.get("path")]
    for e in entries.values():
        paths += [p for p in (e.get("entry_path"), e.get("empty_path")) if p]
    ok = get_ok_map(paths)

    def shown(path: str | None, ts: int | None) -> bool:
        if not path:
            return True
        if path in ok:
            return ok[path]
        return not (ts is not None and ts >= cutoff)

    detections[:] = [d for d in detections if shown(d.get("path"), d.get("ts"))]
    for e in entries.values():
        if not shown(e.get("entry_path"), e.get("ts")):
            e["ts"] = None
            e["image_url"] = ""
        if not shown(e.get("empty_path"), e.get("empty_ts")):
            e["empty_ts"] = None
            e["empty_image_url"] = ""


async def build_pool() -> int:
    """Vet any not-yet-settled candidates. Returns the count newly judged.

    ``unreadable`` verdicts are retried on every build (a frame the ingest
    wrote with the wrong perms becomes readable once that's fixed); every other
    reason is final."""
    candidates = await run_in_threadpool(_candidate_rows)
    known = await run_in_threadpool(get_verdicts, [c["path"] for c in candidates])
    judged = 0
    for c in candidates:
        if known.get(c["path"], "unreadable") != "unreadable":
            continue
        try:
            with open(c["path"], "rb") as fh:
                data = fh.read()
        except OSError:
            reason, ok = "unreadable", False
        else:
            if await run_in_threadpool(_has_person_in_db, c["ts"]):
                reason, ok = "meta", False
            elif await _owlv2_has_person(data):
                reason, ok = "owlv2", False
            else:
                reason, ok = "clean", True
        await run_in_threadpool(
            save_verdict, path=c["path"], ts=c["ts"], score=c["score"], ok=ok, reason=reason
        )
        judged += 1
    if judged:
        log.info("slide pool: judged %d frame(s)", judged)
    return judged


def current_pool(limit: int | None = None) -> list[dict]:
    """Showable slides as ``{url, ts, score}``, highest score first."""
    return [
        {"url": shed_path_to_url(s["path"]), "ts": s["ts"], "score": s["score"]}
        for s in clean_slides(limit or settings.mirror_slide_pool_size)
        if shed_path_to_url(s["path"])
    ]
