"""Small helpers for time, numbers and token identity."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

EVM_CHAINS = {"base", "bsc"}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: Any) -> datetime | None:
    """Accept ISO-8601 strings, epoch milliseconds or epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if number > 1e11:
            number /= 1000.0
        try:
            return datetime.fromtimestamp(number, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return parse_ts(int(text))
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def iso_from_epoch(value: Any) -> str | None:
    parsed = parse_ts(value)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ") if parsed else None


def iso_from_ms(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return iso_from_epoch(float(value))
    except (TypeError, ValueError):
        return None


def to_number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def to_percent(value: Any) -> float | None:
    """GoPlus uses both 1=100% and 100=100%; normalise to 0-100."""
    number = to_number(value)
    if number is None:
        return None
    if 0 <= number <= 1:
        return round(number * 100, 4)
    return round(number, 4)


def flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"1", "true", "yes"}:
        return True
    if text in {"0", "false", "no"}:
        return False
    return None


def token_key(chain: str, address: str) -> str:
    chain = chain.strip().lower()
    return f"{chain}:{address.lower() if chain in EVM_CHAINS else address}"


def age_minutes(first_seen: Any, as_of_ts: Any) -> float | None:
    first = parse_ts(first_seen)
    as_of = parse_ts(as_of_ts)
    if first is None or as_of is None:
        return None
    return round((as_of - first).total_seconds() / 60.0, 2)
