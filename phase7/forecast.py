"""Growth-and-timing forecast from historical reference cases.

For every new signal this module answers two questions with historical base
rates instead of a single score:

* how much could it grow inside a few days (peak return distribution), and
* when: probability of reaching +X% inside a window and the median time until
  that target was first hit, plus an experimental time-based exit deadline.

It is deterministic, point-in-time and experimental. The reference cases are
past watched snapshots (every token in the price history, or only signals when
configured) with completed forward outcomes, filtered so a case is only used
after its whole horizon has elapsed. Nothing here changes a signal score, veto,
rule or the strategy hash, and nothing is a guarantee or financial advice.
"""

from __future__ import annotations

import json
import math
from typing import Any, Mapping, Sequence

from phase1.infra import make_record
from phase1.schemas import (
    COMMON_COLUMNS, FORECAST_COLUMNS, REASON_COLUMNS,
    append_jsonl, ensure_agent_files, write_rows,
)
from phase1.util import parse_ts, to_number
from phase3.history import WINDOW_HOURS, build_cases, build_reference_cases, target_key

METHOD = "empirical_reference_cases_v1"
NOTE = "Historical base rates from similar past cases; not a guarantee and not financial advice."
TIME_DEFINITION = "hours from snapshot time to the highest price inside the peak window"
CALIBRATION_NOTE = "raw historical base rate; probability calibration is pending more completed cases"
Z_90 = 1.6448536269514722


def _percentile(values: Sequence[float], quantile: float) -> float | None:
    clean = sorted(float(item) for item in values if item is not None and math.isfinite(float(item)))
    if not clean:
        return None
    if len(clean) == 1:
        return round(clean[0], 4)
    position = (len(clean) - 1) * quantile
    low = int(math.floor(position))
    high = int(math.ceil(position))
    value = clean[low] + (clean[high] - clean[low]) * (position - low)
    return round(value, 4)


def _summary(values: Sequence[float]) -> dict[str, Any]:
    clean = [float(item) for item in values if item is not None and math.isfinite(float(item))]
    return {
        "median": _percentile(clean, 0.5),
        "p25": _percentile(clean, 0.25),
        "p75": _percentile(clean, 0.75),
        "n": len(clean),
    }


def wilson_interval(hits: int, total: int, z: float = Z_90) -> tuple[float | None, float | None]:
    """Wilson score interval for a share; returns (low, high) or (None, None)."""
    if total <= 0:
        return None, None
    phat = hits / total
    denom = 1 + z * z / total
    centre = (phat + z * z / (2 * total)) / denom
    margin = z * math.sqrt((phat * (1 - phat) + z * z / (4 * total)) / total) / denom
    low = max(0.0, centre - margin)
    high = min(1.0, centre + margin)
    return round(low, 4), round(high, 4)


def _confidence(n_cases: int, calibration_min_cases: int) -> str:
    if n_cases <= 0:
        return "none"
    if n_cases < calibration_min_cases:
        return "low"
    if n_cases < calibration_min_cases * 3:
        return "medium"
    return "high"


def target_specs(config: Any) -> list[dict[str, Any]]:
    """Parsed [{'pct': 20, 'window': '72h'}, ...] from config."""
    raw = config.get("forecast.targets")
    specs: list[dict[str, Any]] = []
    if isinstance(raw, list) and raw:
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            pct = to_number(item.get("pct"))
            window = str(item.get("window") or "")
            if pct is None or pct <= 0 or window not in WINDOW_HOURS:
                continue
            specs.append({"pct": pct, "window": window})
    if not specs:
        specs = [
            {"pct": 20.0, "window": "72h"},
            {"pct": 50.0, "window": "7d"},
            {"pct": 100.0, "window": "7d"},
        ]
    return specs


def _targets_template(specs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "target_pct": spec["pct"],
            "window": spec["window"],
            "probability": None,
            "probability_ci_low": None,
            "probability_ci_high": None,
            "confidence": "none",
            "cases": 0,
            "hit_cases": 0,
            "median_hours_to_hit": None,
            "p25_hours_to_hit": None,
            "p75_hours_to_hit": None,
        }
        for spec in specs
    ]


def _empty_summary() -> dict[str, Any]:
    return {"median": None, "p25": None, "p75": None, "n": 0}


def _buckets(features: Mapping[str, Any]) -> tuple[int | None, int | None]:
    age = to_number(features.get("age_min"))
    liquidity = to_number(features.get("liquidity_usd"))
    age_bucket = int(age // 60) if age is not None and age >= 0 else None
    liquidity_bucket = int(math.floor(math.log10(liquidity))) if liquidity and liquidity > 0 else None
    return age_bucket, liquidity_bucket


def _match_tiers(chain: str | None, features: Mapping[str, Any], cases: Sequence[Mapping[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    age_bucket, liquidity_bucket = _buckets(features)
    chain = str(chain or "")

    def select(predicate: Any) -> list[dict[str, Any]]:
        return [dict(case) for case in cases if predicate(case)]

    tiers: list[tuple[str, list[dict[str, Any]]]] = []
    if chain and age_bucket is not None and liquidity_bucket is not None:
        tiers.append(("same_chain_age_liquidity", select(
            lambda c: str(c.get("chain") or "") == chain
            and c.get("age_bucket") == age_bucket
            and c.get("liquidity_bucket") == liquidity_bucket
        )))
    if chain and age_bucket is not None:
        tiers.append(("same_chain_age", select(
            lambda c: str(c.get("chain") or "") == chain and c.get("age_bucket") == age_bucket
        )))
    if chain:
        tiers.append(("same_chain", select(lambda c: str(c.get("chain") or "") == chain)))
    tiers.append(("all_chains", list(cases)))
    return tiers


class ForecastEngine:
    """Build the per-signal growth and timing outlook from completed history."""

    name = "forecast"

    def __init__(self, config: Any):
        self.config = config

    def reference_pool(self, now_epoch: int, peak_window: str) -> list[dict[str, Any]]:
        lookback_days = float(self.config.get("forecast.lookback_days", 45) or 45)
        peak_hours = WINDOW_HOURS.get(peak_window, 168.0)
        cutoff = now_epoch - int(lookback_days * 86400)
        universe = str(self.config.get("forecast.reference_universe", "watched") or "watched").lower()
        source_cases = build_reference_cases(self.config) if universe == "watched" else build_cases(self.config)
        pool: list[dict[str, Any]] = []
        for case in source_cases:
            epoch = int(case.get("epoch") or 0)
            if epoch <= 0 or epoch >= now_epoch or epoch < cutoff:
                continue
            outcome = (case.get("outcomes") or {}).get(peak_window) or {}
            if not outcome.get("complete") or outcome.get("return_pct") is None:
                continue
            # A case is only visible after its whole horizon has already elapsed.
            if epoch + int(peak_hours * 3600) > now_epoch:
                continue
            pool.append(case)
        return pool

    def forecast_signal(
        self, signal: Mapping[str, Any], pool: Sequence[Mapping[str, Any]],
        as_of_ts: str,
    ) -> dict[str, Any]:
        peak_window = str(self.config.get("forecast.peak_window", "7d") or "7d")
        if peak_window not in WINDOW_HOURS:
            peak_window = "7d"
        specs = target_specs(self.config)
        min_cases = int(self.config.get("forecast.min_cases", 10) or 10)
        calibration_n = int(self.config.get("forecast.calibration_min_cases", 30) or 30)
        base: dict[str, Any] = {
            "status": "experimental",
            "result": "insufficient_history",
            "as_of_ts": as_of_ts,
            "method": METHOD,
            "reference_universe": str(self.config.get("forecast.reference_universe", "watched") or "watched"),
            "peak_window": peak_window,
            "lookback_days": to_number(self.config.get("forecast.lookback_days", 45)),
            "based_on_cases": 0,
            "min_cases": min_cases,
            "match_level": None,
            "confidence": "none",
            "calibrated": False,
            "calibration_note": CALIBRATION_NOTE,
            "targets": _targets_template(specs),
            "peak_return_pct": _empty_summary(),
            "time_to_peak_hours": _empty_summary(),
            "time_to_peak_definition": TIME_DEFINITION,
            "exit_deadline_hours": None,
            "exit_deadline_note": "75th percentile of historical time to peak; holding longer had weaker odds in reference cases",
            "note": NOTE,
        }
        if not pool:
            return {**base, "reason": "no completed reference cases yet"}

        features = signal.get("features") if isinstance(signal.get("features"), Mapping) else {}
        tiers = _match_tiers(signal.get("chain"), features, pool)
        chosen: tuple[str, list[dict[str, Any]]] | None = None
        for label, matched in tiers:
            if len(matched) >= min_cases:
                chosen = (label, matched)
                break
        if chosen is None:
            return {
                **base,
                "based_on_cases": len(pool),
                "reason": f"fewer completed cases than forecast.min_cases ({min_cases}); widest pool has {len(pool)}",
            }
        label, references = chosen
        base["match_level"] = label
        base["based_on_cases"] = len(references)
        base["confidence"] = _confidence(len(references), calibration_n)

        targets_out: list[dict[str, Any]] = []
        for spec in specs:
            window = spec["window"]
            key = target_key(spec["pct"])
            eligible = [
                case for case in references
                if (case.get("outcomes") or {}).get(window, {}).get("complete")
                and ((case.get("outcomes") or {}).get(window) or {}).get("target_hit_hours") is not None
            ]
            hits: list[float] = []
            for case in eligible:
                hit = ((case["outcomes"][window].get("target_hit_hours") or {}).get(key))
                if hit is not None:
                    hits.append(float(hit))
            total = len(eligible)
            hit_count = len(hits)
            low, high = wilson_interval(hit_count, total)
            targets_out.append({
                "target_pct": spec["pct"],
                "window": window,
                "probability": round(hit_count / total, 4) if total else None,
                "probability_ci_low": low,
                "probability_ci_high": high,
                "confidence": _confidence(total, calibration_n),
                "cases": total,
                "hit_cases": hit_count,
                "median_hours_to_hit": _percentile(hits, 0.5),
                "p25_hours_to_hit": _percentile(hits, 0.25),
                "p75_hours_to_hit": _percentile(hits, 0.75),
            })
        peak_returns: list[float] = []
        peak_times: list[float] = []
        for case in references:
            outcome = (case.get("outcomes") or {}).get(peak_window) or {}
            if not outcome.get("complete"):
                continue
            if outcome.get("return_pct") is not None:
                peak_returns.append(float(outcome["return_pct"]))
            if outcome.get("hours_to_peak") is not None:
                peak_times.append(float(outcome["hours_to_peak"]))
        time_summary = _summary(peak_times)
        deadline = time_summary.get("p75")
        return {
            **base,
            "result": "ok",
            "targets": targets_out,
            "peak_return_pct": _summary(peak_returns),
            "time_to_peak_hours": time_summary,
            "exit_deadline_hours": round(float(deadline), 2) if deadline is not None else None,
        }

    def apply(self, ctx: Any, signals: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Attach a forecast dict to each signal; never changes its score."""
        if not self.config.get("forecast.enabled", True):
            return [{**dict(signal), "forecast": {"status": "disabled", "result": "disabled"}} for signal in signals]
        now = parse_ts(ctx.as_of_ts)
        now_epoch = int(now.timestamp()) if now else 0
        peak_window = str(self.config.get("forecast.peak_window", "7d") or "7d")
        pool = self.reference_pool(now_epoch, peak_window) if now_epoch else []
        directory = ctx.config.path("storage.root") / self.name
        ensure_agent_files(directory, FORECAST_COLUMNS)
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []
        enriched: list[dict[str, Any]] = []
        for signal in signals:
            forecast = self.forecast_signal(signal, pool, ctx.as_of_ts)
            enriched.append({**dict(signal), "forecast": forecast})
            token_id = str(signal.get("token_id") or "*")
            row = {
                "run_id": ctx.run_id,
                "token_id": token_id,
                "chain": signal.get("chain"),
                "symbol": signal.get("symbol"),
                "as_of_ts": ctx.as_of_ts,
                "observed_ts": ctx.as_of_ts,
                "source": METHOD,
                "source_url": None,
                "forecast_status": forecast["result"],
                "method": forecast["method"],
                "based_on_cases": forecast["based_on_cases"],
                "min_cases": forecast["min_cases"],
                "match_level": forecast["match_level"],
                "targets": json.dumps(forecast["targets"], ensure_ascii=False, sort_keys=True),
                "peak_return_pct": json.dumps(forecast["peak_return_pct"], ensure_ascii=False, sort_keys=True),
                "time_to_peak_hours": json.dumps(forecast["time_to_peak_hours"], ensure_ascii=False, sort_keys=True),
                "exit_deadline_hours": forecast["exit_deadline_hours"],
                "confidence": forecast["confidence"],
                "calibrated": forecast["calibrated"],
                "forecast_verdict": "ok" if forecast["result"] == "ok" else "experimental",
                "reasons": json.dumps([forecast.get("reason") or NOTE], ensure_ascii=False),
            }
            records.append(make_record(
                ctx.run_id, self.name, token_id, ctx.as_of_ts, METHOD, "forecast",
                {key: forecast[key] for key in (
                    "result", "based_on_cases", "match_level", "confidence", "calibrated",
                    "targets", "peak_return_pct", "time_to_peak_hours", "exit_deadline_hours",
                )},
            ))
            if forecast["result"] == "ok":
                approved.append(row)
            else:
                rejected.append({
                    **row,
                    "reason_code": "INSUFFICIENT_HISTORY" if forecast["result"] == "insufficient_history" else "FORECAST_UNAVAILABLE",
                    "reason_detail": forecast.get("reason") or "not enough completed historical cases",
                })
        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *FORECAST_COLUMNS], approved)
        write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *FORECAST_COLUMNS], rejected)
        append_jsonl(directory / "raw.jsonl", records)
        return enriched
