"""
arrival_service — the arrival timeline and latency panel (V75-1 step 4, SPEC-arrival-journal-and-replay §3, §4.4).

Three times of a piece of evidence are kept apart: WRITTEN (the source's own date), RECEIVED (the journal's
`received` event, with its channel) and the signal's life in STRADA (created by a run, validated by the analyst).

- ``timeline``: documents received per ISO week, stacked by channel, with the signals created and validated per
  week. Back-filled arrivals (m120) are counted apart, so the curve never pretends to know when they came.
- ``latencies``: per channel, the median and 90th percentile of written → received (when the source gives a day)
  and of signal created → validated.
Read-only.
"""
from __future__ import annotations

from core.ai_json import safe_json_field
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session


def week_of(d) -> str:
    """ISO week label, e.g. 2026-W50."""
    y, w, _ = (d.date() if isinstance(d, datetime) else d).isocalendar()
    return f"{y}-W{w:02d}"


def _week_start(label: str) -> date:
    y, w = label.split("-W")
    return date.fromisocalendar(int(y), int(w), 1)


def _weeks_between(first: str, last: str) -> list:
    out, d, end = [], _week_start(first), _week_start(last)
    while d <= end:
        out.append(week_of(d))
        d += timedelta(days=7)
    return out


def _backfilled(detail) -> bool:
    return bool(safe_json_field(detail, default={}, expect_type=dict).get("backfilled"))


def timeline(db: Session, project_id: int, since: Optional[date] = None) -> dict:
    """{"weeks": [...], "channels": {channel: [count per week]}, "created": [...], "validated": [...],
    "backfilled": n} — weeks with no activity in between are kept, so the time axis is honest."""
    from core.models import IngestionEvent, Signal
    q = db.query(IngestionEvent.occurred_at, IngestionEvent.channel, IngestionEvent.detail).filter(
        IngestionEvent.project_id == project_id, IngestionEvent.event == "received")
    if since:
        q = q.filter(IngestionEvent.occurred_at >= datetime.combine(since, datetime.min.time()))
    received, backfilled = {}, 0
    for at, channel, detail in q.all():
        if _backfilled(detail):
            backfilled += 1
            continue
        if at is None:
            continue
        received.setdefault(channel or "unknown", {}).setdefault(week_of(at), 0)
        received[channel or "unknown"][week_of(at)] += 1
    created, validated = {}, {}
    for c_at, r_at, status in db.query(Signal.created_at, Signal.reviewed_at, Signal.status).filter(
            Signal.project_id == project_id).all():
        if c_at and (not since or c_at.date() >= since):
            created[week_of(c_at)] = created.get(week_of(c_at), 0) + 1
        if r_at and status in ("validated", "reformulated") and (not since or r_at.date() >= since):
            validated[week_of(r_at)] = validated.get(week_of(r_at), 0) + 1
    labels = set(created) | set(validated) | {w for per in received.values() for w in per}
    if not labels:
        return {"weeks": [], "channels": {}, "created": [], "validated": [], "backfilled": backfilled}
    weeks = _weeks_between(min(labels), max(labels))
    return {"weeks": weeks,
            "channels": {ch: [per.get(w, 0) for w in weeks] for ch, per in sorted(received.items())},
            "created": [created.get(w, 0) for w in weeks], "validated": [validated.get(w, 0) for w in weeks],
            "backfilled": backfilled}


def _written_day(value) -> Optional[date]:
    """A day from the source's own date, when it gives one (a year or a month alone is not a day)."""
    v = str(value or "")
    try:
        return date.fromisoformat(v[:10]) if len(v) >= 10 else None
    except ValueError:
        return None


def _stats(values: list) -> Optional[dict]:
    if not values:
        return None
    v = sorted(values)
    p90 = v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))]
    mid = len(v) // 2
    median = v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2
    return {"n": len(v), "median": round(median, 1), "p90": round(p90, 1)}


def latencies(db: Session, project_id: int) -> dict:
    """{"written_to_received": {channel: stats}, "created_to_validated": stats} in days."""
    from core.models import IngestionEvent, Signal
    by_channel: dict = {}
    for at, channel, written, detail in db.query(
            IngestionEvent.occurred_at, IngestionEvent.channel, IngestionEvent.written_at, IngestionEvent.detail
    ).filter(IngestionEvent.project_id == project_id, IngestionEvent.event == "received").all():
        day = _written_day(written)
        if at is None or day is None or _backfilled(detail):
            continue
        by_channel.setdefault(channel or "unknown", []).append(max(0, (at.date() - day).days))
    review = [max(0.0, (r - c).total_seconds() / 86400)
              for c, r, s in db.query(Signal.created_at, Signal.reviewed_at, Signal.status)
              .filter(Signal.project_id == project_id, Signal.reviewed_at.isnot(None)).all()
              if c and r and s in ("validated", "reformulated", "rejected")]
    return {"written_to_received": {ch: _stats(v) for ch, v in sorted(by_channel.items())},
            "created_to_validated": _stats(review)}


# ── silent channels (V75-1 step 5, §4.4) ─────────────────────────────────────

MIN_ARRIVAL_DAYS = 5          # a channel needs this many days with arrivals before its rhythm can be read


def silent_channels(db: Session, project_id: int, today: Optional[date] = None) -> list:
    """Channels that went quiet: no `received` event for longer than the channel usually stays quiet. The usual
    interval is learned from the channel's own history — the longest of its 90th-percentile gap and twice its median
    gap between days with arrivals — so no fixed threshold applies. Back-filled arrivals are ignored; a channel with
    fewer than MIN_ARRIVAL_DAYS days of arrivals is not judged. Returns
    [{"channel", "last", "days_silent", "usual_gap", "arrival_days"}], the longest silence first."""
    from core.models import IngestionEvent
    today = today or date.today()
    days: dict = {}
    for at, channel, detail in db.query(IngestionEvent.occurred_at, IngestionEvent.channel, IngestionEvent.detail
                                        ).filter(IngestionEvent.project_id == project_id,
                                                 IngestionEvent.event == "received").all():
        if at is None or _backfilled(detail):
            continue
        days.setdefault(channel or "unknown", set()).add(at.date() if isinstance(at, datetime) else at)
    out = []
    for channel, ds in days.items():
        ordered = sorted(ds)
        if len(ordered) < MIN_ARRIVAL_DAYS:
            continue
        gaps = _stats([(b - a).days for a, b in zip(ordered, ordered[1:])])
        usual = max(gaps["p90"], 2 * gaps["median"], 1)
        silent = (today - ordered[-1]).days
        if silent > usual:
            out.append({"channel": channel, "last": ordered[-1].isoformat(), "days_silent": silent,
                        "usual_gap": usual, "arrival_days": len(ordered)})
    out.sort(key=lambda r: -r["days_silent"])
    return out
