"""Backtest: time-split confirmation of mined rules, after explicit costs.

Rules are re-mined on the oldest slice only, confirmed on the next slice and
reported on the final, untouched slice. Nothing from validation or test is used
to choose a rule. Everything is research output: no order is placed and no live
state is changed.
"""

from __future__ import annotations

import json
from statistics import mean
from typing import Any, Mapping, Sequence

from phase1.schemas import (
    COMMON_COLUMNS, REASON_COLUMNS, BACKTEST_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)
from phase1.util import parse_ts

from .history import build_cases, prices_path
from .miner import condition, mine_rules
from .rules import kill_switch_path


def split_cases(
    cases: Sequence[Mapping[str, Any]], config: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    split = config.get("backtest.split", {}) or {}
    train = float(split.get("train", 0.6) or 0.6)
    validation = float(split.get("validation", 0.2) or 0.2)
    count = len(cases)
    first = int(count * train)
    second = int(count * (train + validation))
    return (
        [dict(case) for case in cases[:first]],
        [dict(case) for case in cases[first:second]],
        [dict(case) for case in cases[second:]],
    )


def round_trip_cost_pct(config: Any) -> float:
    costs = config.get("backtest.cost_assumptions", {}) or {}
    per_side = float(costs.get("slippage_pct", 0) or 0) + float(costs.get("fee_pct", 0) or 0)
    return 2 * per_side


def evaluate(
    rule: Mapping[str, Any], cases: Sequence[Mapping[str, Any]], config: Any,
) -> dict[str, Any]:
    """Mean return of the trades a rule would have selected on this slice."""
    costs = round_trip_cost_pct(config)
    gross: list[float] = []
    net: list[float] = []
    window = str(rule.get("window") or "")
    for case in cases:
        if not condition(
            str(rule.get("feature") or ""), str(rule.get("operator") or ">="),
            float(rule.get("threshold") or 0), case["features"].get(rule.get("feature")),
        ):
            continue
        outcome = case["outcomes"].get(window) or {}
        if outcome.get("return_pct") is None:
            continue
        gross.append(float(outcome["return_pct"]))
        net.append(float(outcome["return_pct"]) - costs)
    if not net:
        return {"trades": 0, "gross_return_pct": None, "net_return_pct": None, "win_rate_pct": None}
    return {
        "trades": len(net),
        "gross_return_pct": round(mean(gross), 4),
        "net_return_pct": round(mean(net), 4),
        "win_rate_pct": round(100 * sum(1 for item in net if item > 0) / len(net), 4),
    }


class Backtest:
    name = "backtest"
    columns = BACKTEST_COLUMNS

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
        train, validation, test = split_cases(cases, self.config)
        mined: list[dict[str, Any]] = []
        for window in list(self.config.get("miner.windows", []) or []):
            found, _ = mine_rules(train, window, self.config)
            mined.extend({**rule, "generated_ts": ctx.as_of_ts} for rule in found)
        costs = round_trip_cost_pct(self.config)
        min_trades = int(self.config.get("backtest.min_trades", 30) or 30)
        min_validation = int(self.config.get("backtest.min_validation_trades", 3) or 3)
        min_net = float(self.config.get("backtest.min_net_return_after_costs_pct", 0) or 0)
        expire_days = float(self.config.get("backtest.expire_after_days", 14) or 14)
        decay_floor = float(self.config.get("backtest.decay_min_net_return_pct", 0) or 0)
        recent_days = float(self.config.get("miner.recent_days", 3) or 3)
        latest = max((case["epoch"] for case in cases), default=0)
        recent = [case for case in cases if case["epoch"] >= latest - int(recent_days * 86400)]
        as_of = parse_ts(ctx.as_of_ts)

        rows: list[dict[str, Any]] = []
        test_rows: dict[str, dict[str, Any]] = {}
        records: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []
        for rule in mined:
            rule_key = str(rule.get("rule_id") or "unknown")
            train_eval = evaluate(rule, train, self.config)
            validation_eval = evaluate(rule, validation, self.config)
            test_eval = evaluate(rule, test, self.config)
            recent_eval = evaluate(rule, recent, self.config)
            validation_ok = (
                validation_eval["trades"] >= min_validation
                and (validation_eval["net_return_pct"] or 0) > 0
            )
            test_ok = (
                test_eval["trades"] >= min_trades
                and (test_eval["net_return_pct"] or 0) >= min_net
            )
            generated = parse_ts(rule.get("generated_ts"))
            age_days = (
                (as_of - generated).total_seconds() / 86400
                if as_of is not None and generated is not None else None
            )
            decayed = (
                age_days is not None and age_days > expire_days
            ) or (
                recent_eval["net_return_pct"] is not None
                and recent_eval["net_return_pct"] < decay_floor
            )
            passed = validation_ok and test_ok and not decayed
            if not validation_ok:
                code = "VALIDATION_FAILED"
            elif not test_ok:
                code = "INSUFFICIENT_TEST_TRADES" if test_eval["trades"] < min_trades else "NEGATIVE_NET_RETURN"
            elif decayed:
                code = "DECAYED"
            else:
                code = "VALIDATED"
            status = "validated" if passed else "decayed" if decayed else "experimental"
            results.append({
                **rule,
                "status": status,
                "reason_code": code,
                "cost_pct": costs,
                "train": train_eval,
                "validation": validation_eval,
                "test": test_eval,
                "recent": recent_eval,
                "age_days": round(age_days, 2) if age_days is not None else None,
            })
            for label, metrics in (("train", train_eval),
                                   ("validation", validation_eval),
                                   ("test", test_eval),
                                   ("recent", recent_eval)):
                records.append(self._record(
                    ctx, rule_key, f"{label}_trades", metrics["trades"],
                    "no_trades" if not metrics["trades"] else None,
                ))
                records.append(self._record(
                    ctx, rule_key, f"{label}_net_return_pct", metrics["net_return_pct"],
                    "no_trades" if metrics["net_return_pct"] is None else None,
                ))
                row = {
                    **blank_row([*COMMON_COLUMNS, *self.columns]),
                    "run_id": ctx.run_id,
                    "token_id": rule_key,
                    "chain": None,
                    "as_of_ts": ctx.as_of_ts,
                    "observed_ts": ctx.as_of_ts,
                    "source": "history",
                    "source_url": str(prices_path(self.config)),
                    "rule_id": rule_key,
                    "split": label,
                    "trades": metrics["trades"],
                    "gross_return_pct": metrics["gross_return_pct"],
                    "net_return_pct": metrics["net_return_pct"],
                    "win_rate_pct": metrics["win_rate_pct"],
                    "passed": passed if label == "test" else None,
                    "reasons": json.dumps([f"{code} (history, {ctx.as_of_ts})"], ensure_ascii=False),
                }
                rows.append(row)
                if label == "test":
                    test_rows[rule_key] = row

        kill_switch = kill_switch_path(self.config).is_file()
        active_rules = [item["rule_id"] for item in results if item["status"] == "validated"]
        active = bool(active_rules) and not kill_switch
        registry = {
            "generated_ts": ctx.as_of_ts,
            "run_id": ctx.run_id,
            "backtest_passed": active,
            "active": active,
            "active_rule_ids": active_rules if active else [],
            "cost_pct": costs,
            "kill_switch": kill_switch,
            "splits": {"train": len(train), "validation": len(validation), "test": len(test)},
            "rules": results,
        }
        registry_path = self.config.path("storage.root") / "state" / "rule_registry.json"
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text(
            json.dumps(registry, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8",
        )

        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *self.columns], [
            test_rows[item["rule_id"]] for item in results
            if item["status"] == "validated" and item["rule_id"] in test_rows
        ])
        write_rows(
            directory / "rejected.csv",
            [*COMMON_COLUMNS, *REASON_COLUMNS, *self.columns],
            [
                {
                    **test_rows[item["rule_id"]],
                    "reason_code": item["reason_code"],
                    "reason_detail": f"net after costs {item['test']['net_return_pct']}",
                }
                for item in results
                if item["status"] != "validated" and item["rule_id"] in test_rows
            ],
        )
        append_jsonl(directory / "raw.jsonl", records)
        return {
            "cases": len(cases),
            "splits": registry["splits"],
            "rules": len(results),
            "validated": len(active_rules),
            "backtest_passed": active,
            "kill_switch": kill_switch,
        }
