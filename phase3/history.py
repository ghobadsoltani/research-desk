"""Local history store and forward-outcome labels for Phase 3.

Nothing is invented here. Prices are appended from Collector rows on every run
with their own timestamp and source. A forward return is only labelled when a
later price observation actually exists near the end of the window; otherwise
the outcome stays null (censored) and the token is not called a winner.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from phase1.schemas import append_jsonl
from phase1.util import parse_ts, to_number

WINDOW_HOURS: dict[str, float] = {"24h": 24, "72h": 72, "7d": 168}
DEFAULT_TARGET_RETURN_PCTS: tuple[float, ...] = (20.0, 50.0, 100.0)


def target_key(pct: Any) -> str:
    """Stable label for a growth target, e.g. 20.0 -> '20'."""
    number = to_number(pct)
    if number is None:
        return str(pct)
    return str(int(number)) if float(number).is_integer() else str(number)


def prices_path(config: Any) -> Path:
    return config.path("storage.root") / "history" / "prices.jsonl"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            records.append(item)
    return records


def append_prices(config: Any, rows: Sequence[Mapping[str, Any]], ctx: Any) -> int:
    """Persist one price datapoint per approved token per run."""
    records: list[dict[str, Any]] = []
    for row in rows:
        token = row.get("token_id")
        price = to_number(row.get("price_usd"))
        if not token or price is None or price <= 0:
            continue
        records.append({
            "run_id": ctx.run_id,
            "token_id": token,
            "chain": row.get("chain"),
            "ts": ctx.as_of_ts,
            "price_usd": price,
            "liquidity_usd": to_number(row.get("liquidity_usd")),
            "volume_24h_usd": to_number(row.get("volume_24h_usd")),
            "age_min": to_number(row.get("age_min")),
            "universe": row.get("universe"),
            "source": row.get("source") or "collector",
            "source_url": row.get("source_url"),
        })
    return append_jsonl(prices_path(config), records)


def load_prices(config: Any) -> dict[str, list[tuple[int, float, str | None]]]:
    by_token: dict[str, list[tuple[int, float, str | None]]] = {}
    for item in load_jsonl(prices_path(config)):
        token = item.get("token_id")
        stamp = parse_ts(item.get("ts"))
        price = to_number(item.get("price_usd"))
        if not token or stamp is None or price is None or price <= 0:
            continue
        by_token.setdefault(str(token), []).append((
            int(stamp.timestamp()), price, item.get("source"),
        ))
    for series in by_token.values():
        series.sort(key=lambda item: item[0])
    return by_token


def load_signals(config: Any) -> list[dict[str, Any]]:
    return load_jsonl(config.path("storage.root") / "signals" / "signals.jsonl")


def _at_or_before(
    series: Sequence[tuple[int, float, str | None]], epoch: int,
) -> tuple[int, float, str | None] | None:
    found = None
    for item in series:
        if item[0] > epoch:
            break
        found = item
    return found


def lagged_momentum(
    by_token: Mapping[str, list[tuple[int, float, str | None]]],
    token: str, epoch: int, lag_hours: float,
) -> float | None:
    """Return of the window ending at T-lag, known at T-lag (never future data)."""
    step = int(lag_hours * 3600)
    series = by_token.get(token, [])
    at_lag = _at_or_before(series, epoch - step)
    if at_lag is None:
        return None
    previous = _at_or_before(series, at_lag[0] - step)
    if previous is None or previous[1] <= 0:
        return None
    return round(100 * (at_lag[1] / previous[1] - 1), 4)


def forward_outcome(
    by_token: Mapping[str, list[tuple[int, float, str | None]]],
    token: str, epoch: int, price_at_t: float, horizon_hours: float,
    tolerance_hours: float, winner_pct: float | None = None,
    target_pcts: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Peak return inside the window plus when it happened and when each target was first hit.

    ``return_pct`` keeps its original meaning (peak forward return within the
    window). The timing fields are labels computed only after the fact; they are
    never inputs at decision time. ``target_hit_hours`` maps each target (for
    example ``"50"``) to hours until the price first reached that level, or null
    if it did not reach it inside the window.
    """
    targets = [to_number(item) for item in (target_pcts if target_pcts is not None else DEFAULT_TARGET_RETURN_PCTS)]
    keys = [target_key(item) for item in targets if item is not None]
    end = epoch + int(horizon_hours * 3600)
    series = sorted(
        (item for item in by_token.get(str(token), []) if epoch < item[0] <= end),
        key=lambda item: item[0],
    )
    if not series or price_at_t <= 0:
        return {
            "return_pct": None, "winner": None, "complete": False,
            "last_epoch": None, "peak_price": None, "peak_epoch": None,
            "hours_to_peak": None,
            "target_hit_hours": {key: None for key in keys},
        }
    last_epoch = series[-1][0]
    complete = last_epoch >= end - int(tolerance_hours * 3600)
    peak_epoch, peak = max(series, key=lambda item: (item[1], -item[0]))[:2]
    result = round(100 * (peak / price_at_t - 1), 4)
    target_hit_hours: dict[str, float | None] = {}
    for pct, key in zip([item for item in targets if item is not None], keys):
        target_price = price_at_t * (1 + float(pct) / 100.0)
        hit = next((item for item in series if item[1] >= target_price), None)
        target_hit_hours[key] = round((hit[0] - epoch) / 3600.0, 2) if hit else None
    return {
        "return_pct": result,
        "winner": result >= winner_pct if complete and winner_pct is not None else None,
        "complete": complete,
        "last_epoch": last_epoch,
        "peak_price": peak,
        "peak_epoch": peak_epoch,
        "hours_to_peak": round((peak_epoch - epoch) / 3600.0, 2),
        "target_hit_hours": target_hit_hours,
    }


def _bucket(value: float | None, size: float) -> int | None:
    if value is None:
        return None
    return int(value // size)


def build_cases(config: Any) -> list[dict[str, Any]]:
    """Join signal-time features with lagged history and completed outcomes."""
    prices = load_prices(config)
    threshold = float(config.get("miner.winner_return_pct", 50) or 50)
    tolerance = float(config.get("miner.completion_tolerance_h", 6) or 6)
    target_pcts = config.get("forecast.target_return_pcts", list(DEFAULT_TARGET_RETURN_PCTS)) \
        or list(DEFAULT_TARGET_RETURN_PCTS)
    cases: list[dict[str, Any]] = []
    for signal in load_signals(config):
        stamp = parse_ts(signal.get("as_of_ts"))
        token = signal.get("token_id")
        if stamp is None or not token:
            continue
        epoch = int(stamp.timestamp())
        raw_features = signal.get("features") or {}
        if not isinstance(raw_features, dict):
            raw_features = {}
        price = to_number(raw_features.get("price_usd")) or to_number(signal.get("price_usd"))
        if price is None or price <= 0:
            continue
        features = {
            str(key): value for key, value in raw_features.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        }
        for label, hours in (("mom_1h_at_t_minus_1h", 1), ("mom_6h_at_t_minus_6h", 6), ("mom_24h_at_t_minus_24h", 24)):
            features[label] = lagged_momentum(prices, str(token), epoch, hours)
        outcomes: dict[str, Any] = {}
        for name, hours in WINDOW_HOURS.items():
            outcomes[name] = forward_outcome(
                prices, str(token), epoch, price, hours, tolerance, threshold,
                target_pcts=target_pcts,
            )
        liquidity = to_number(features.get("liquidity_usd"))
        cases.append({
            "token_id": str(token),
            "ts": signal.get("as_of_ts"),
            "epoch": epoch,
            "chain": signal.get("chain"),
            "age_bucket": _bucket(to_number(features.get("age_min")), 60),
            "liquidity_bucket": _bucket(
                math.log10(liquidity) if liquidity and liquidity > 0 else None, 1,
            ),
            "hour": stamp.hour,
            "features": features,
            "outcomes": outcomes,
            "source": "history",
        })
    cases.sort(key=lambda case: case["epoch"])
    return cases


def _signal_feature_index(config: Any) -> dict[tuple[str, int], dict[str, Any]]:
    """Signal features keyed by (token, epoch), used only to enrich watched snapshots."""
    index: dict[tuple[str, int], dict[str, Any]] = {}
    for signal in load_signals(config):
        stamp = parse_ts(signal.get("as_of_ts"))
        token = signal.get("token_id")
        raw = signal.get("features")
        if stamp is None or not token or not isinstance(raw, Mapping):
            continue
        clean = {
            str(key): value for key, value in raw.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        }
        if clean:
            index[(str(token), int(stamp.timestamp()))] = clean
    return index


def build_reference_cases(config: Any, min_liquidity_usd: float = 0.0) -> list[dict[str, Any]]:
    """Reference cases for the forecast engine, built from every watched snapshot.

    One case per (token, snapshot time) that actually appears in the price
    history written by the Collector, so tokens that never became signals still
    contribute base rates. Features come from the snapshot itself (price,
    liquidity, volume, age) and, when the token was also a signal at that exact
    time, from the signal's richer feature vector. Outcomes are forward-only
    labels computed with the same censoring rules as ``build_cases``.
    """
    prices = load_prices(config)
    rows = load_jsonl(prices_path(config))
    signal_features = _signal_feature_index(config)
    threshold = float(config.get("miner.winner_return_pct", 50) or 50)
    tolerance = float(config.get("miner.completion_tolerance_h", 6) or 6)
    target_pcts = config.get("forecast.target_return_pcts", list(DEFAULT_TARGET_RETURN_PCTS)) \
        or list(DEFAULT_TARGET_RETURN_PCTS)
    seen: set[tuple[str, int]] = set()
    cases: list[dict[str, Any]] = []
    for item in rows:
        token = item.get("token_id")
        stamp = parse_ts(item.get("ts"))
        price = to_number(item.get("price_usd"))
        if not token or stamp is None or price is None or price <= 0:
            continue
        epoch = int(stamp.timestamp())
        key = (str(token), epoch)
        if key in seen:
            continue
        seen.add(key)
        features: dict[str, Any] = {"price_usd": price}
        for name in ("liquidity_usd", "volume_24h_usd", "age_min"):
            value = to_number(item.get(name))
            if value is not None:
                features[name] = value
        liquidity = to_number(features.get("liquidity_usd"))
        if min_liquidity_usd and (liquidity is None or liquidity < min_liquidity_usd):
            continue
        features.update(signal_features.get(key, {}))
        for label, hours in (("mom_1h_at_t_minus_1h", 1), ("mom_6h_at_t_minus_6h", 6), ("mom_24h_at_t_minus_24h", 24)):
            features[label] = lagged_momentum(prices, str(token), epoch, hours)
        outcomes: dict[str, Any] = {}
        for name, hours in WINDOW_HOURS.items():
            outcomes[name] = forward_outcome(
                prices, str(token), epoch, price, hours, tolerance, threshold,
                target_pcts=target_pcts,
            )
        if not any(outcome.get("return_pct") is not None for outcome in outcomes.values()):
            continue
        cases.append({
            "token_id": str(token),
            "ts": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "epoch": epoch,
            "chain": item.get("chain"),
            "age_bucket": _bucket(to_number(features.get("age_min")), 60),
            "liquidity_bucket": _bucket(
                math.log10(liquidity) if liquidity and liquidity > 0 else None, 1,
            ),
            "hour": stamp.hour,
            "universe": item.get("universe"),
            "features": features,
            "outcomes": outcomes,
            "source": "watched_history",
        })
    cases.sort(key=lambda case: case["epoch"])
    return cases
