"""Perception tables — the *high-level story* of Cassini's day.

These are new tables the naturalist module owns, kept on their own declarative
metadata so we never touch the legacy ``turtle_db.db`` schema shared with the
Tornado app. ``ensure_tables()`` creates them idempotently (CREATE TABLE IF NOT
EXISTS semantics) at module startup.

Phase 1 adds ``cassini_departure``: the cached result of the Claude-vision
analysis of how Cassini left the hole-cam frame, keyed by the session's end
timestamp so each departure is analyzed at most once.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger, Column, Float, Integer, String
from sqlalchemy.orm import declarative_base

from app.settings import settings
from shared.db import SessionLocal, engine

PerceptionBase = declarative_base()


class cassini_departure(PerceptionBase):
    __tablename__ = "cassini_departure"
    session_end = Column(BigInteger, primary_key=True)   # last high-prob frame ms
    session_start = Column(BigInteger)
    direction = Column(String(32))          # left/right/up/down/toward-camera/...
    confidence = Column(Float)
    present = Column(Integer, default=1)     # was a tortoise actually visible
    description = Column(String(512))
    toward_shed = Column(Integer)            # 1/0 vs shed_unreachable_directions; NULL=unknown
    model_name = Column(String(64))
    frames_used = Column(Integer)
    created = Column(BigInteger)




class shed_sighting(PerceptionBase):
    """Historical record of the old reactive-only v1 acquisition scans (kept
    read-only for past dates; nothing writes new rows here -- see
    ``shed_detection`` for the continuous scanner that replaced it).
    Keyed by the departure's session_end.
    """
    __tablename__ = "shed_sighting"
    departure_end = Column(BigInteger, primary_key=True)
    triggered_at = Column(BigInteger)        # when the scan started
    completed_at = Column(BigInteger)        # when it stopped (found or timed out)
    found = Column(Integer, default=0)       # 1/0
    score = Column(Float)
    path = Column(String(512))
    box_x1 = Column(Float)
    box_y1 = Column(Float)
    box_x2 = Column(Float)
    box_y2 = Column(Float)
    pan = Column(Float)                      # best-effort ptz_status() read; NULL if unavailable
    tilt = Column(Float)
    lag_seconds = Column(Float)              # departure -> found frame (NULL if not found)
    frames_checked = Column(Integer)


class cassini_session_check(PerceptionBase):
    """Phase 3: OWLv2 second-opinion verification of a hole-cam presence
    session -- catches whole-frame VGG classifier false positives (shadow
    flicker on the empty hole interior, lens debris) that a localized,
    differently-trained detector isn't fooled by. Computed once per session
    (keyed by session_end) by ``SessionVerifier``, cached here so
    day_sessions/recent_sessions don't need a live OWLv2 call on every page
    view. Phase 1 (2026-08-23): flag-only -- ``verified`` is surfaced in the
    UI but does not filter anything out of the timeline yet (no calibration
    data for OWLv2 on this close-up hole-cam domain). See naturalist memory.
    """
    __tablename__ = "cassini_session_check"
    session_end = Column(BigInteger, primary_key=True)
    session_start = Column(BigInteger)
    verified = Column(Integer)          # 1 confirmed / 0 rejected / NULL = ml_service unavailable
    score = Column(Float)               # OWLv2 score at the checked frame (NULL if no hit at all)
    checked_path = Column(String(512))  # which frame was sent (peak-prob frame)
    box_x1 = Column(Float)
    box_y1 = Column(Float)
    box_x2 = Column(Float)
    box_y2 = Column(Float)
    created = Column(BigInteger)


class shed_detection(PerceptionBase):
    """Phase 2 (continuous v2): a confirmed OWLv2 hit from the always-on
    daylight-hours shed-cam scan. Not tied to a hole-cam departure -- see
    naturalist memory (2026-07-16) for why the departure-triggered v1 was
    replaced: it silently missed real sightings whenever the departure's
    exit-direction classification was wrong.
    """
    __tablename__ = "shed_detection"
    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(BigInteger)                  # shed_camera frame timestamp (ms)
    score = Column(Float)
    path = Column(String(512))
    box_x1 = Column(Float)
    box_y1 = Column(Float)
    box_x2 = Column(Float)
    box_y2 = Column(Float)
    pan = Column(Float)
    tilt = Column(Float)
    created = Column(BigInteger)


class shed_session_entry(PerceptionBase):
    """Backward-walk result for a shed-cam visit: the earliest saved frame in
    which OWLv2 still finds him, found by stepping back from the visit's first
    scanner hit (which lags his real arrival -- the scanner samples ~1 frame in
    10). Keyed by the visit's first-hit ts (``session_start``), which is fixed
    once the visit exists. ``entry_*`` is the true entry frame; ``empty_*`` is
    the frame just before it, where he is not found.
    """
    __tablename__ = "shed_session_entry"
    session_start = Column(BigInteger, primary_key=True)
    entry_ts = Column(BigInteger)
    entry_path = Column(String(512))
    entry_score = Column(Float)
    empty_ts = Column(BigInteger)
    empty_path = Column(String(512))
    frames_checked = Column(Integer)
    reached_limit = Column(Integer)   # 1 = track ran to the walk window's limit: already there, not arriving
    created = Column(BigInteger)


def ensure_tables() -> None:
    PerceptionBase.metadata.create_all(engine, checkfirst=True)


def _row_to_dict(row: cassini_departure) -> dict:
    return {
        "session_end": row.session_end,
        "direction": row.direction,
        "confidence": row.confidence,
        "present": bool(row.present) if row.present is not None else None,
        "description": row.description,
        "toward_shed": (bool(row.toward_shed) if row.toward_shed is not None else None),
        "model": row.model_name,
        "frames_used": row.frames_used,
    }


def get_departure(session_end: int) -> dict | None:
    session = SessionLocal()
    try:
        row = session.get(cassini_departure, int(session_end))
        return _row_to_dict(row) if row else None
    finally:
        session.close()


def get_departures_for_day(start_ms: int, end_ms: int) -> dict[int, dict]:
    session = SessionLocal()
    try:
        rows = (
            session.query(cassini_departure)
            .filter(cassini_departure.session_end >= start_ms)
            .filter(cassini_departure.session_end < end_ms)
            .all()
        )
        return {r.session_end: _row_to_dict(r) for r in rows}
    finally:
        session.close()


def save_departure(*, session_end: int, session_start: int, analysis: dict,
                   toward_shed: int | None, model_name: str, frames_used: int) -> dict:
    session = SessionLocal()
    try:
        row = session.get(cassini_departure, int(session_end))
        if row is None:
            row = cassini_departure(session_end=int(session_end))
            session.add(row)
        row.session_start = int(session_start)
        row.direction = analysis.get("direction")
        row.confidence = float(analysis.get("confidence", 0.0) or 0.0)
        row.present = 1 if analysis.get("present", True) else 0
        row.description = (analysis.get("description") or "")[:512]
        row.toward_shed = toward_shed
        row.model_name = model_name
        row.frames_used = frames_used
        row.created = int(dt.datetime.now().timestamp() * 1000)
        session.commit()
        return get_departure(session_end)  # re-read as plain dict
    finally:
        session.close()


def _shed_path_to_url(path: str | None) -> str | None:
    if not path:
        return None
    root = str(settings.shed_cam_dir).rstrip("/") + "/"
    if not path.startswith(root):
        return None
    return "/app/shed-cam/images/" + path[len(root):]


def _sighting_to_dict(row: shed_sighting) -> dict:
    box = None
    if row.box_x1 is not None:
        box = [row.box_x1, row.box_y1, row.box_x2, row.box_y2]
    return {
        "departure_end": row.departure_end,
        "triggered_at": row.triggered_at,
        "completed_at": row.completed_at,
        "found": bool(row.found),
        "score": row.score,
        "path": row.path,
        "image_url": _shed_path_to_url(row.path),
        "box": box,
        "pan": row.pan,
        "tilt": row.tilt,
        "lag_seconds": row.lag_seconds,
        "frames_checked": row.frames_checked,
    }


def get_sighting(departure_end: int) -> dict | None:
    session = SessionLocal()
    try:
        row = session.get(shed_sighting, int(departure_end))
        return _sighting_to_dict(row) if row else None
    finally:
        session.close()


def get_sightings_for_day(start_ms: int, end_ms: int) -> dict[int, dict]:
    session = SessionLocal()
    try:
        rows = (
            session.query(shed_sighting)
            .filter(shed_sighting.departure_end >= start_ms)
            .filter(shed_sighting.departure_end < end_ms)
            .all()
        )
        return {r.departure_end: _sighting_to_dict(r) for r in rows}
    finally:
        session.close()


def _detection_to_dict(row: shed_detection) -> dict:
    box = None
    if row.box_x1 is not None:
        box = [row.box_x1, row.box_y1, row.box_x2, row.box_y2]
    return {
        "id": row.id,
        "ts": row.ts,
        "score": row.score,
        "path": row.path,
        "image_url": _shed_path_to_url(row.path),
        "box": box,
        "pan": row.pan,
        "tilt": row.tilt,
    }


def get_shed_detections_for_day(start_ms: int, end_ms: int) -> list[dict]:
    session = SessionLocal()
    try:
        rows = (
            session.query(shed_detection)
            .filter(shed_detection.ts >= start_ms)
            .filter(shed_detection.ts < end_ms)
            .order_by(shed_detection.ts)
            .all()
        )
        return [_detection_to_dict(r) for r in rows]
    finally:
        session.close()


def shed_sessions(detections: list[dict], gap_seconds: float) -> list[dict]:
    """Group time-ordered shed-cam hits into visits, like the hole-cam
    sessionizer: a gap over ``gap_seconds`` starts a new session. Hits are
    sparse (the scanner samples ~1 frame in 10 and OWLv2 misses some), so
    ``start``/``end`` mean first/last *detected*, not true arrival/departure."""
    sessions: list[dict] = []
    for d in detections:
        cur = sessions[-1] if sessions else None
        if cur is None or d["ts"] - cur["end"] > gap_seconds * 1000:
            cur = {"start": d["ts"], "end": d["ts"], "hits": [], "away_before_s": None}
            if sessions:
                cur["away_before_s"] = (d["ts"] - sessions[-1]["end"]) / 1000.0
            sessions.append(cur)
        cur["end"] = d["ts"]
        cur["hits"].append(d)
    out = []
    for s in sessions:
        hits = s.pop("hits")
        peak = max(hits, key=lambda h: h["score"] or 0)
        s.update(
            duration_s=(s["end"] - s["start"]) / 1000.0,
            frames=len(hits),
            first_path=hits[0]["path"], first_score=hits[0]["score"],
            peak_score=peak["score"],
            keyframes={"first": hits[0]["image_url"], "peak": peak["image_url"],
                       "last": hits[-1]["image_url"]},
        )
        out.append(s)
    return out


def get_shed_entries(start_ms: int, end_ms: int) -> dict[int, dict]:
    """Walk results for visits whose first hit is in [start_ms, end_ms), by session_start."""
    session = SessionLocal()
    try:
        rows = (
            session.query(shed_session_entry)
            .filter(shed_session_entry.session_start >= start_ms)
            .filter(shed_session_entry.session_start < end_ms)
            .all()
        )
        return {r.session_start: {
            "ts": r.entry_ts, "score": r.entry_score,
            "image_url": _shed_path_to_url(r.entry_path),
            "entry_path": r.entry_path, "empty_path": r.empty_path,
            "empty_ts": r.empty_ts,
            "empty_image_url": _shed_path_to_url(r.empty_path),
            "frames_checked": r.frames_checked,
            "already_there": bool(r.reached_limit),
        } for r in rows}
    finally:
        session.close()


def save_shed_entry(*, session_start: int, entry_ts: int, entry_path: str, entry_score: float,
                    empty_ts: int | None, empty_path: str | None, frames_checked: int,
                    reached_limit: int = 0) -> None:
    session = SessionLocal()
    try:
        row = session.get(shed_session_entry, int(session_start))
        if row is None:
            row = shed_session_entry(session_start=int(session_start))
            session.add(row)
        row.entry_ts, row.entry_path, row.entry_score = int(entry_ts), entry_path, entry_score
        row.empty_ts, row.empty_path = empty_ts, empty_path
        row.frames_checked, row.reached_limit = frames_checked, reached_limit
        row.created = int(dt.datetime.now().timestamp() * 1000)
        session.commit()
    finally:
        session.close()


def apply_shed_entries(sessions: list[dict], entries: dict[int, dict]) -> None:
    """Fold backward-walk results into shed sessions in place: ``start`` becomes
    the true entry time, the first keyframe the entry frame, and the frame
    before it (if any) is exposed as ``keyframes["before"]``. Sessions without
    a walk yet (or whose walk found nothing earlier) are left as the first hit."""
    for s in sessions:
        e = entries.get(s["start"])
        if not e or not e.get("image_url"):
            continue
        s["first_hit"] = s["start"]
        s["entry"] = e
        s["already_there"] = e.get("already_there", False)
        # A track that ran to the walk limit means he was sitting there, not
        # arriving -- keep "first seen" honest and let the UI say so.
        if e["ts"] and e["ts"] < s["start"] and not s["already_there"]:
            s["start"] = e["ts"]
            s["duration_s"] = (s["end"] - s["start"]) / 1000.0
        s["keyframes"]["first"] = e["image_url"]
        s["keyframes"]["before"] = e.get("empty_image_url")


def get_last_shed_detection_created() -> int | None:
    """Wall-clock time of the most recent logged hit, for cooldown gating."""
    session = SessionLocal()
    try:
        row = (
            session.query(shed_detection.created)
            .order_by(shed_detection.created.desc())
            .first()
        )
        return row.created if row else None
    finally:
        session.close()


def save_shed_detection(*, ts: int, score: float, path: str,
                        box: list[float] | None, pan: float | None,
                        tilt: float | None) -> dict:
    session = SessionLocal()
    try:
        row = shed_detection(ts=int(ts), score=score, path=path,
                             pan=pan, tilt=tilt,
                             created=int(dt.datetime.now().timestamp() * 1000))
        if box:
            row.box_x1, row.box_y1, row.box_x2, row.box_y2 = box
        session.add(row)
        session.commit()
        return _detection_to_dict(row)
    finally:
        session.close()


def _check_to_dict(row: cassini_session_check) -> dict:
    box = None
    if row.box_x1 is not None:
        box = [row.box_x1, row.box_y1, row.box_x2, row.box_y2]
    return {
        "session_end": row.session_end,
        "verified": (bool(row.verified) if row.verified is not None else None),
        "score": row.score,
        "checked_path": row.checked_path,
        "box": box,
    }


def get_session_check(session_end: int) -> dict | None:
    session = SessionLocal()
    try:
        row = session.get(cassini_session_check, int(session_end))
        return _check_to_dict(row) if row else None
    finally:
        session.close()


def get_session_checks_for_day(start_ms: int, end_ms: int) -> dict[int, dict]:
    session = SessionLocal()
    try:
        rows = (
            session.query(cassini_session_check)
            .filter(cassini_session_check.session_end >= start_ms)
            .filter(cassini_session_check.session_end < end_ms)
            .all()
        )
        return {r.session_end: _check_to_dict(r) for r in rows}
    finally:
        session.close()


def save_session_check(*, session_end: int, session_start: int, verified: int | None,
                       score: float | None, checked_path: str | None,
                       box: list[float] | None) -> dict:
    session = SessionLocal()
    try:
        row = session.get(cassini_session_check, int(session_end))
        if row is None:
            row = cassini_session_check(session_end=int(session_end))
            session.add(row)
        row.session_start = int(session_start)
        row.verified = verified
        row.score = score
        row.checked_path = checked_path
        if box:
            row.box_x1, row.box_y1, row.box_x2, row.box_y2 = box
        row.created = int(dt.datetime.now().timestamp() * 1000)
        session.commit()
        return get_session_check(session_end)
    finally:
        session.close()
