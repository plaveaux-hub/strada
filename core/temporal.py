"""
core/temporal.py — the times of a signal, and where they sit relative to a reference date.

Four different times are attached to what STRADA learns from a document:

  knowledge   when STRADA learned it (upload, extraction). Audit only: ``created_at``.
  statement   when the author wrote it — the document's date (or the date of its revision).
              It is the point of view: "we will" written in 2023 is not "we will" written in 2026.
  validity    what the signal is ABOUT: an event (a point) or a period (an interval), stated in
              the passage, or else inherited from the period the document covers.
  position    past / present / future. Never stored: computed, relative to the statement
              (``Signal.temporality``, as the author saw it) or relative to today.

Dates are kept as the organisation writes them, with their precision, in one of these forms:
``YYYY``, ``YYYY-QN``, ``YYYY-HN``, ``YYYY-MM`` or ``YYYY-MM-DD``. ``period_bounds`` turns one
into its first and last day.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from typing import Optional

PRECISIONS = ("day", "month", "quarter", "half", "year")

# Where a signal's validity comes from (Signal.valid_source).
# observed: an event STRADA saw in its own data (an organisation change, a catalogue drift, a
# decision conflict) — dated the day it was seen.
VALID_SOURCES = ("stated", "document_coverage", "document_date", "analyst", "observed")

_YEAR = r"(19\d{2}|20\d{2}|21\d{2})"
_PATTERNS = (
    (re.compile(rf"^{_YEAR}-(\d{{1,2}})-(\d{{1,2}})$"), "day"),
    (re.compile(rf"^{_YEAR}-(\d{{1,2}})$"), "month"),
    (re.compile(rf"^{_YEAR}-?[Qq]([1-4])$"), "quarter"),
    (re.compile(rf"^{_YEAR}-?[HhSs]([12])$"), "half"),
    (re.compile(rf"^{_YEAR}$"), "year"),
)


def _parse(value) -> Optional[tuple]:
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value, value, "day"
    v = str(value).strip()
    if not v:
        return None
    v = v[:10] if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", v) else v
    for rx, precision in _PATTERNS:
        m = rx.match(v)
        if not m:
            continue
        y = int(m.group(1))
        try:
            if precision == "day":
                d = date(y, int(m.group(2)), int(m.group(3)))
                return d, d, precision
            if precision == "month":
                mo = int(m.group(2))
                return date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1]), precision
            if precision == "quarter":
                q = int(m.group(2))
                first, last = 3 * q - 2, 3 * q
                return date(y, first, 1), date(y, last, calendar.monthrange(y, last)[1]), precision
            if precision == "half":
                h = int(m.group(2))
                return (date(y, 1, 1), date(y, 6, 30), precision) if h == 1 else (date(y, 7, 1), date(y, 12, 31), precision)
            return date(y, 1, 1), date(y, 12, 31), precision
        except ValueError:
            return None
    return None


def normalize(value) -> Optional[str]:
    """Canonical form of a date written at any supported precision, or None when it is not one."""
    p = _parse(value)
    if not p:
        return None
    start, _end, precision = p
    if precision == "day":
        return start.isoformat()
    if precision == "month":
        return f"{start.year}-{start.month:02d}"
    if precision == "quarter":
        return f"{start.year}-Q{(start.month + 2) // 3}"
    if precision == "half":
        return f"{start.year}-H{1 if start.month == 1 else 2}"
    return str(start.year)


def period_bounds(value) -> Optional[tuple]:
    """(first day, last day, precision) of a date written at any supported precision."""
    return _parse(value)


def interval(valid_from, valid_to) -> Optional[tuple]:
    """(first day, last day) of the interval written by two bounds; either bound may be missing
    (an open start or an open end). None when neither bound is a date."""
    a, b = _parse(valid_from), _parse(valid_to)
    if not a and not b:
        return None
    start = a[0] if a else None
    end = b[1] if b else None
    if start and end and end < start:
        start, end = b[0], a[1]
    return start, end


def position(valid_from, valid_to, reference=None) -> Optional[str]:
    """past / present / future of an interval relative to a reference day (today by default)."""
    iv = interval(valid_from, valid_to)
    if not iv:
        return None
    ref = reference or date.today()
    if isinstance(ref, datetime):
        ref = ref.date()
    start, end = iv
    if end is not None and end < ref:
        return "past"
    if start is not None and start > ref:
        return "future"
    return "present"


def label(valid_from, valid_to) -> str:
    """Short human label: "2025-Q3", "2023 → 2026", "→ 2026", "2024-03 →"."""
    a, b = normalize(valid_from), normalize(valid_to)
    if a and b:
        return a if a == b else f"{a} → {b}"
    if a:
        return f"{a} →"
    if b:
        return f"→ {b}"
    return ""


def anchor_day(valid_from, valid_to) -> Optional[date]:
    """The single day that places an interval on a timeline: its end when it has one (what was
    true or done by then), else its start."""
    iv = interval(valid_from, valid_to)
    if not iv:
        return None
    start, end = iv
    return end or start


def as_datetime(d: Optional[date]) -> Optional[datetime]:
    return datetime(d.year, d.month, d.day) if d else None


# ── Signals ──────────────────────────────────────────────────────────────────

def inherited_validity(doc) -> tuple:
    """(valid_from, valid_to, source) a signal takes from its document when the passage states no
    date of its own: the period the document covers, else the document's own date. (None, None,
    None) when the document gives no date either — the signal is then undated."""
    if doc is None:
        return None, None, None
    start, end = normalize(getattr(doc, "coverage_start", None)), normalize(getattr(doc, "coverage_end", None))
    if start or end:
        return start, end, "document_coverage"
    d = normalize(getattr(doc, "document_date", None))
    if d:
        return d, d, "document_date"
    return None, None, None


def observed_on(day=None) -> dict:
    """Signal column values for an event STRADA observed itself on ``day`` (today by default)."""
    d = (day.date() if isinstance(day, datetime) else day) or date.today()
    v = d.isoformat()
    return {"valid_from": v, "valid_to": v, "valid_source": "observed", "stated_on": v}


def is_dated(sig) -> bool:
    return interval(getattr(sig, "valid_from", None), getattr(sig, "valid_to", None)) is not None


def signal_day(sig) -> Optional[date]:
    """Where a signal sits on the TIF timeline (its validity), None when it is undated."""
    return anchor_day(getattr(sig, "valid_from", None), getattr(sig, "valid_to", None))


def signal_stated_day(sig) -> Optional[date]:
    """When the signal was stated (its document's date), else the start of its validity."""
    p = _parse(getattr(sig, "stated_on", None))
    if p:
        return p[1]
    iv = interval(getattr(sig, "valid_from", None), getattr(sig, "valid_to", None))
    return iv[0] if iv else None
