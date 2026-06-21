"""Request normalization: natural-language-ish parsing + structured fallback.

Both a deterministic free-text parser and an explicit structured dict produce the
SAME ``BloodRequest`` shape, so the demo works whether ASI:One parsing succeeds
or a structured fallback form is used. No LLM is involved — parsing is regex +
keyword based and fully deterministic.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .enums import BloodType, Component, OrderMode
from .models import BloodRequest

_BLOOD_TYPE_RE = re.compile(r"\b(AB|A|B|O)\s*([+-]|pos(?:itive)?|neg(?:ative)?)", re.IGNORECASE)
_UNITS_RE = re.compile(r"(\d+)\s*units?", re.IGNORECASE)
_DURATION_RE = re.compile(
    r"(?:within|in|next)\s+(\d+)\s*(min(?:ute)?s?|h(?:ou)?rs?|hours?|days?)",
    re.IGNORECASE,
)
_EMERGENCY_RE = re.compile(r"\b(emergency|urgent|stat|asap)\b", re.IGNORECASE)


class NormalizationError(ValueError):
    """Raised when free text cannot be parsed into a complete BloodRequest."""


def _parse_blood_type(text: str) -> BloodType:
    m = _BLOOD_TYPE_RE.search(text)
    if not m:
        raise NormalizationError("Could not parse blood type from request text")
    group = m.group(1).upper()
    sign_raw = m.group(2).lower()
    sign = "+" if sign_raw.startswith("p") or sign_raw == "+" else "-"
    return BloodType(f"{group}{sign}")


def _parse_units(text: str) -> int:
    m = _UNITS_RE.search(text)
    if not m:
        raise NormalizationError("Could not parse unit count from request text")
    return int(m.group(1))


def _parse_deadline(text: str, now: datetime) -> datetime:
    m = _DURATION_RE.search(text)
    if not m:
        raise NormalizationError("Could not parse deadline from request text")
    qty = int(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("min"):
        delta = timedelta(minutes=qty)
    elif unit.startswith("h"):
        delta = timedelta(hours=qty)
    else:  # days
        delta = timedelta(days=qty)
    return now + delta


def _coerce_blood_type(value: str | BloodType) -> BloodType:
    return value if isinstance(value, BloodType) else BloodType(value)


def _coerce_component(value: str | Component | None) -> Component:
    if value is None:
        return Component.WHOLE
    return value if isinstance(value, Component) else Component(value)


def _coerce_mode(value: str | OrderMode | None, *, text_is_emergency: bool) -> OrderMode:
    if isinstance(value, OrderMode):
        return value
    if value is not None:
        return OrderMode(value)
    return OrderMode.EMERGENCY if text_is_emergency else OrderMode.NORMAL


def normalize_text_request(
    text: str,
    hospital_id: str,
    now: datetime,
) -> BloodRequest:
    """Parse a free-text request such as 'Need 5 units B+ whole blood within 72 hours'."""
    mode = OrderMode.EMERGENCY if _EMERGENCY_RE.search(text) else OrderMode.NORMAL
    return BloodRequest(
        hospital_id=hospital_id,
        blood_type=_parse_blood_type(text),
        component=Component.WHOLE,
        units_needed=_parse_units(text),
        deadline=_parse_deadline(text, now),
        mode=mode,
    )


def normalize_structured_request(
    data: dict,
    now: datetime,
) -> BloodRequest:
    """Build a ``BloodRequest`` from a structured fallback form.

    Accepts either an absolute ``deadline`` (ISO 8601 string or datetime) or a
    relative ``deadline_hours`` / ``deadline_minutes``.
    """
    if "hospital_id" not in data:
        raise NormalizationError("structured request missing 'hospital_id'")

    deadline = _structured_deadline(data, now)
    return BloodRequest(
        hospital_id=str(data["hospital_id"]),
        blood_type=_coerce_blood_type(data["blood_type"]),
        component=_coerce_component(data.get("component")),
        units_needed=int(data["units_needed"]),
        deadline=deadline,
        mode=_coerce_mode(data.get("mode"), text_is_emergency=False),
    )


def _structured_deadline(data: dict, now: datetime) -> datetime:
    if "deadline" in data and data["deadline"] is not None:
        value = data["deadline"]
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(str(value))
    if "deadline_hours" in data:
        return now + timedelta(hours=float(data["deadline_hours"]))
    if "deadline_minutes" in data:
        return now + timedelta(minutes=float(data["deadline_minutes"]))
    raise NormalizationError(
        "structured request needs 'deadline', 'deadline_hours', or 'deadline_minutes'"
    )


def normalize_request(
    raw: str | dict,
    now: datetime,
    hospital_id: str | None = None,
) -> BloodRequest:
    """Normalize either free text or a structured dict into a ``BloodRequest``."""
    if isinstance(raw, dict):
        return normalize_structured_request(raw, now)
    if hospital_id is None:
        raise NormalizationError("hospital_id is required when normalizing text input")
    return normalize_text_request(raw, hospital_id, now)
