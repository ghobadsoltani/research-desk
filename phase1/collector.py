"""Collector: discover new tokens, gate them by age and liquidity, keep all history."""

from __future__ import annotations

from typing import Any

from .infra import make_record
from .schemas import (
    COLLECTOR_COLUMNS, COMMON_COLUMNS, REASON_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)
from .sources import DISCOVERERS
from .util import age_minutes, to_number


class Collector:
    def __init__(self, config: Any):
        self.config = config

    def run(self, ctx: Any, fetcher: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        directory = ctx.config.path("storage.root") / "collector"
        ensure_agent_files(directory, COLLECTOR_COLUMNS)
        records: list[dict[str, Any]] = []
        discovered: list[dict[str, Any]] = []

        for name in self.config.get("sources.fallback_order", []) or []:
            settings = self.config.get(f"sources.{name}", {}) or {}
            if settings.get("enabled", True) is False:
                continue
            discoverer = DISCOVERERS.get(name)
            if discoverer is None:
                continue
            try:
                discovered.extend(discoverer(fetcher, ctx, records))
            except Exception as exc:  # one source failing must not kill the run
                records.append(make_record(
                    ctx.run_id, "collector", "*", ctx.as_of_ts, str(name), "discovery",
                    None, null_reason="api_error",
                ))
                records[-1]["detail"] = str(exc)[:300]

        unique: dict[str, dict[str, Any]] = {}
        duplicates: list[dict[str, Any]] = []
        for candidate in discovered:
            key = candidate.get("token_id")
            if not key:
                continue
            current = unique.get(key)
            if current is None:
                unique[key] = candidate
                continue
            duplicates.append(self._reject(candidate, "DUPLICATE", "same token seen from another source"))
            if (to_number(candidate.get("liquidity_usd")) or -1) > (to_number(current.get("liquidity_usd")) or -1):
                unique[key] = candidate

        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = duplicates
        min_age = float(self.config.get("token_age.min_min", 10))
        max_age = float(self.config.get("token_age.max_min", 20160))
        established_cfg = self.config.get("discovery.established", {}) or {}
        est_enabled = bool(established_cfg.get("enabled", False))
        est_min = float(established_cfg.get("min_age_days", 14)) * 1440.0
        est_max = float(established_cfg.get("max_age_days", 1825)) * 1440.0
        est_min_liq = float(established_cfg.get("min_liquidity_usd", 0) or 0)

        for candidate in unique.values():
            from_trending = bool(candidate.pop("_established_candidate", False))
            age = age_minutes(candidate.get("first_seen_ts"), ctx.as_of_ts)
            candidate["age_min"] = age
            candidate["universe"] = "new"
            liquidity = to_number(candidate.get("liquidity_usd")) or 0
            if age is None:
                rejected.append(self._reject(candidate, "AGE_UNKNOWN", "no source timestamp for pair creation"))
            elif from_trending and est_enabled and age >= est_min:
                # Established universe: older coins from the trending source only.
                if age > est_max:
                    rejected.append(self._reject(
                        candidate, "TOO_OLD",
                        f"age {age} min is above established max_age_days ({est_max} min)",
                    ))
                elif liquidity < max(est_min_liq, 1.0):
                    rejected.append(self._reject(
                        candidate, "LIQUIDITY_BELOW_MIN",
                        f"liquidity {liquidity} USD is below established minimum {est_min_liq} USD",
                    ))
                else:
                    candidate["universe"] = "established"
                    approved.append({**blank_row([*COMMON_COLUMNS, *COLLECTOR_COLUMNS]), **candidate})
            elif age < min_age:
                rejected.append(self._reject(candidate, "TOO_YOUNG", f"age {age} min is below {min_age} min"))
            elif age > max_age:
                rejected.append(self._reject(candidate, "TOO_OLD", f"age {age} min is above {max_age} min"))
            elif liquidity <= 0:
                rejected.append(self._reject(candidate, "NO_LIQUIDITY_DATA", "liquidity missing or zero at source"))
            else:
                approved.append({**blank_row([*COMMON_COLUMNS, *COLLECTOR_COLUMNS]), **candidate})

        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *COLLECTOR_COLUMNS], approved)
        write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *COLLECTOR_COLUMNS], rejected)
        append_jsonl(directory / "raw.jsonl", records)
        return approved, rejected

    @staticmethod
    def _reject(candidate: dict[str, Any], code: str, detail: str) -> dict[str, Any]:
        return {**candidate, "reason_code": code, "reason_detail": detail}
