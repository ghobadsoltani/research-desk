"""Pattern-Miner: interpretable threshold rules from winners vs matched controls.

A rule is only proposed here. It stays experimental until Backtest confirms it
on untouched time slices after explicit costs.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

from phase1.schemas import (
    COMMON_COLUMNS, REASON_COLUMNS, MINER_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)
from phase1.util import to_number

from .history import build_cases, prices_path
from .stats import benjamini_hochberg, fisher_exact_one_sided, quantile_thresholds


def rule_id(feature: str, operator: str, threshold: float, window: str) -> str:
    raw = f"{feature}|{operator}|{threshold}|{window}".encode("utf-8")
    return "rule-" + hashlib.sha256(raw).hexdigest()[:12]


def _bucket_key(case: Mapping[str, Any], match_on: Sequence[str]) -> tuple[str, ...]:
    return tuple(str(case.get(name)) for name in match_on)


def matched_cases(
    cases: Sequence[Mapping[str, Any]], window: str, config: Any,
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Pair each winner with up to N non-winners in the same buckets."""
    winners = [case for case in cases if case["outcomes"][window]["winner"] is True]
    losers = [case for case in cases if case["outcomes"][window]["winner"] is False]
    ratio = int(config.get("miner.control_ratio", 3) or 3)
    match_on = list(config.get("miner.match_on", []) or [])
    pools: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for case in losers:
        pools.setdefault(_bucket_key(case, match_on), []).append(case)
    used: set[int] = set()
    pairs: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for winner in winners:
        pool = [
            case for case in pools.get(_bucket_key(winner, match_on), [])
            if id(case) not in used
        ]
        controls = pool[:ratio]
        used.update(id(case) for case in controls)
        pairs.append((winner, controls))
    return pairs


def condition(
    feature: str, operator: str, threshold: float, value: Any,
) -> bool:
    number = to_number(value)
    if number is None:
        return False
    return number >= threshold if operator == ">=" else number <= threshold


def mine_rules(
    cases: Sequence[Mapping[str, Any]], window: str, config: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (significant rules, every tested rule) for one outcome window."""
    pairs = matched_cases(cases, window, config)
    winners = [winner for winner, _ in pairs]
    controls = [case for _, group in pairs for case in group]
    if not winners or not controls:
        return [], []
    features = list(config.get("miner.features", []) or [])
    cut_count = int(config.get("miner.threshold_count", 4) or 4)
    tests: list[dict[str, Any]] = []
    for feature in features:
        values = [
            to_number(case["features"].get(feature))
            for case in [*winners, *controls]
        ]
        values = [value for value in values if value is not None]
        if len(values) < 4:
            continue
        for threshold in quantile_thresholds(values, cut_count):
            for operator in (">=", "<="):
                a = sum(condition(feature, operator, threshold, item["features"].get(feature)) for item in winners)
                b = len(winners) - a
                c = sum(condition(feature, operator, threshold, item["features"].get(feature)) for item in controls)
                d = len(controls) - c
                if a + c == 0 or b + d == 0:
                    continue
                winner_rate = a / (a + b)
                control_rate = c / (c + d)
                tests.append({
                    "rule_id": rule_id(feature, operator, threshold, window),
                    "feature": feature,
                    "operator": operator,
                    "threshold": round(float(threshold), 8),
                    "window": window,
                    "support": a + c,
                    "exposed_winners": a,
                    "winner_rate": round(winner_rate, 4),
                    "control_rate": round(control_rate, 4),
                    "lift": round(winner_rate / control_rate, 4) if control_rate > 0 else None,
                    "p_value": round(fisher_exact_one_sided(a, b, c, d), 8),
                    "cases_count": len(winners) + len(controls),
                })
    adjusted = benjamini_hochberg(tests)
    for index, value in enumerate(adjusted):
        tests[index]["p_adjusted"] = round(value, 8)
    alpha = float(config.get("miner.alpha", 0.05) or 0.05)
    min_support = int(config.get("miner.min_support", 8) or 8)
    min_winners = int(config.get("miner.min_exposed_winners", 3) or 3)
    kept = [
        test for test in tests
        if test["support"] >= min_support
        and test["exposed_winners"] >= min_winners
        and test["p_adjusted"] < alpha
        and (test["lift"] or 0) > 1
    ]
    kept.sort(key=lambda item: (-(item["lift"] or 0), item["p_adjusted"]))
    max_rules = int(config.get("miner.max_rules", 20) or 20)
    return kept[:max_rules], tests


class PatternMiner:
    name = "pattern_miner"
    columns = MINER_COLUMNS

    def __init__(self, config: Any):
        self.config = config

    def _record(
        self, ctx: Any, token_id: str, field: str, value: Any,
        null_reason: str | None = None,
    ) -> dict[str, Any]:
        return {
            "run_id": ctx.run_id,
            "agent": self.name,
            "token_id": token_id,
            "as_of_ts": ctx.as_of_ts,
            "observed_ts": ctx.as_of_ts,
            "source": "history",
            "source_url": str(prices_path(self.config)),
            "http_status": 200,
            "raw_hash": None,
            "field": field,
            "value": value,
            "null_reason": null_reason,
        }

    def run(self, ctx: Any) -> dict[str, Any]:
        directory = self.config.path("storage.root") / self.name
        ensure_agent_files(directory, self.columns)
        cases = build_cases(self.config)
        all_rules: list[dict[str, Any]] = []
        all_tests: list[dict[str, Any]] = []
        summaries: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []

        for window in list(self.config.get("miner.windows", []) or []):
            found, tests = mine_rules(cases, window, self.config)
            pairs = matched_cases(cases, window, self.config)
            summaries.append({
                "window": window,
                "cases": len(cases),
                "winners": len(pairs),
                "controls": sum(len(group) for _, group in pairs),
                "tested": len(tests),
                "significant": len(found),
                "complete_outcomes": sum(
                    1 for case in cases if case["outcomes"][window]["complete"]
                ),
            })
            for test in tests:
                chosen = any(item["rule_id"] == test["rule_id"] for item in found)
                all_tests.append({**test, "significant": chosen})
                records.extend([
                    self._record(ctx, test["rule_id"], "p_value", test["p_value"]),
                    self._record(ctx, test["rule_id"], "p_adjusted", test["p_adjusted"]),
                    self._record(ctx, test["rule_id"], "window", window),
                ])
                if not chosen:
                    records.append(self._record(
                        ctx, test["rule_id"], "rule", None, "NOT_SIGNIFICANT",
                    ))
            for item in found:
                all_rules.append({
                    **item,
                    "significant": True,
                    "status": str(self.config.get("miner.new_rule_status", "experimental")),
                    "generated_ts": ctx.as_of_ts,
                })

        common = {
            "run_id": ctx.run_id,
            "as_of_ts": ctx.as_of_ts,
            "observed_ts": ctx.as_of_ts,
            "source": "history",
            "source_url": str(prices_path(self.config)),
        }
        approved = [
            {
                **blank_row([*COMMON_COLUMNS, *self.columns]),
                **common,
                "token_id": item["rule_id"],
                **{key: item.get(key) for key in self.columns if key != "reasons"},
                "reasons": json.dumps([
                    f"winner rate {item['winner_rate']} vs control {item['control_rate']} "
                    f"(history, {ctx.as_of_ts})"
                ], ensure_ascii=False),
            }
            for item in all_rules
        ]
        rejected = [
            {
                **blank_row([*COMMON_COLUMNS, *REASON_COLUMNS, *self.columns]),
                **common,
                "token_id": item["rule_id"],
                **{key: item.get(key) for key in self.columns if key != "reasons"},
                "reason_code": "NOT_SIGNIFICANT",
                "reason_detail": f"adjusted p={item['p_adjusted']}, lift={item['lift']}",
                "reasons": "[]",
            }
            for item in all_tests if not item["significant"]
        ]
        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *self.columns], approved)
        write_rows(
            directory / "rejected.csv",
            [*COMMON_COLUMNS, *REASON_COLUMNS, *self.columns], rejected,
        )
        append_jsonl(directory / "raw.jsonl", records)

        registry = {
            "generated_ts": ctx.as_of_ts,
            "run_id": ctx.run_id,
            "cases": len(cases),
            "windows": summaries,
            "rules": all_rules,
            "tested": len(all_tests),
        }
        registry_path = self.config.path("storage.root") / "state" / "mined_rules.json"
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text(
            json.dumps(registry, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8",
        )
        return {
            "cases": len(cases),
            "tested": len(all_tests),
            "significant": len(all_rules),
            "windows": summaries,
        }
