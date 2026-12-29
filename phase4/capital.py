"""Capital Manager: size plans, stop rules, TP ladder and a paper PnL ledger.

This agent never sends an order and never touches a wallet. A buy or sell is
only an operator intent written to ledger.csv as a paper event. Stops can move
up but never down: a lower value is rejected with STOP_LOWER_DENIED.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from phase1.schemas import CAPITAL_COLUMNS
from phase1.util import parse_ts, to_number
from phase3.rules import kill_switch_path
from .data import (
    append_ledger, base_row, load_ledger, positions_from_ledger, record,
    write_agent_files,
)

DISCLAIMER = "not financial advice"


class CapitalManager:
    name = "capital_manager"
    COLUMNS = CAPITAL_COLUMNS

    def __init__(self, config: Any):
        self.config = config

    def cost_rates(self) -> tuple[float, float]:
        """Execution assumptions already declared for the Backtest, not invented here."""
        costs = self.config.get("backtest.cost_assumptions", {}) or {}
        fee = to_number(costs.get("fee_pct"))
        slip = to_number(costs.get("slippage_pct"))
        return (fee if fee is not None else 0.25, slip if slip is not None else 0.8)

    def remaining_budget(self, ledger: Sequence[Mapping[str, Any]], as_of_ts: str) -> float:
        """Daily loss budget minus today's realized losses and open risk at stop."""
        budget = to_number(self.config.get("risk.daily_loss_budget_usd")) or 0.0
        day = parse_ts(as_of_ts)
        day_key = day.date() if day else None
        used = 0.0
        for row in ledger:
            if str(row.get("event")) != "SELL":
                continue
            stamp = parse_ts(row.get("as_of_ts"))
            if day_key and stamp and stamp.date() != day_key:
                continue
            loss = to_number(row.get("realized_pnl_usd")) or 0.0
            if loss < 0:
                used += -loss
        stop_default = to_number(self.config.get("risk.stop.initial_stop_pct")) or 12
        for position in positions_from_ledger(ledger).values():
            entry = position["entry_price_usd"] or 0.0
            stop = position["stop_price_usd"]
            stop = stop if stop is not None else entry * (1 - stop_default / 100)
            used += max(0.0, entry - stop) * position["qty"]
        return round(max(0.0, budget - used), 2)

    def plan(
        self, ctx: Any, request: Mapping[str, Any],
        signal: Mapping[str, Any] | None, ledger: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Turn an operator buy intent into an explicit paper plan."""
        token = str(request.get("token_id") or (signal or {}).get("token_id") or "")
        req_ts = request.get("as_of_ts") or request.get("ts")
        source = str((signal or {}).get("source") or "signals")
        observed = (signal or {}).get("observed_ts") or (signal or {}).get("as_of_ts")
        features = (signal or {}).get("features") or {}
        if not isinstance(features, dict):
            features = {}
        records: list[dict[str, Any]] = []

        def fail(code: str, text: str) -> dict[str, Any]:
            return {
                "ok": False, "code": code, "reasons": [text], "records": records,
                "fields": {}, "token_id": token, "source": source, "observed_ts": observed,
            }

        requested = to_number(request.get("amount_usd"))
        records.append(record(ctx, self.name, token, "requested_usd", requested, "operator", req_ts))
        if requested is None or requested <= 0:
            return fail("INVALID_AMOUNT", "buy amount is missing or not positive")
        if not signal:
            return fail("NO_SIGNAL", "no signal for this token; nothing to plan")
        if kill_switch_path(self.config).is_file():
            return fail("KILL_SWITCH_ACTIVE", "operator kill switch is present")
        score = to_number(signal.get("score"))
        min_score = to_number(self.config.get("risk.min_signal_score"))
        if score is not None and min_score is not None and score < min_score:
            return fail("BELOW_SIGNAL_THRESHOLD", f"signal score {score} below {min_score}")

        price = to_number(features.get("price_usd"))
        records.append(record(ctx, self.name, token, "entry_ref_price_usd", price, source, observed))
        if price is None or price <= 0:
            return fail("NO_PRICE", "reference price is null; size cannot be planned")

        liquidity_cap = to_number(signal.get("max_size_usd"))
        if liquidity_cap is None:
            liquidity = to_number(features.get("liquidity_usd"))
            max_position = to_number(self.config.get("risk.max_position_usd")) or 0.0
            pct = to_number(self.config.get("risk.max_liquidity_pct")) or 0.0
            liquidity_cap = min(max_position, liquidity * pct / 100) if liquidity else max_position
        remaining = self.remaining_budget(ledger, ctx.as_of_ts)
        size = round(min(requested, liquidity_cap, remaining), 2)
        records.extend([
            record(ctx, self.name, token, "max_size_usd", liquidity_cap, source, observed),
            record(ctx, self.name, token, "remaining_daily_budget_usd", remaining,
                   "ledger", ctx.as_of_ts),
        ])
        if size <= 0:
            return fail("RISK_BUDGET_EXHAUSTED", "no size left after liquidity and daily budget caps")

        existing = positions_from_ledger(ledger).get(token)
        stop_pct = to_number(self.config.get("risk.stop.initial_stop_pct")) or 12
        stop = round(price * (1 - stop_pct / 100), 12)
        records.append(record(ctx, self.name, token, "stop_price_usd", stop, source, observed))
        if existing and existing["stop_price_usd"] is not None and stop < existing["stop_price_usd"]:
            return fail(
                "STOP_LOWER_DENIED",
                f"attempted stop {stop} below stored stop {existing['stop_price_usd']}",
            )

        ladder: list[dict[str, Any]] = []
        for step in (self.config.get("risk.tp_ladder") or []):
            if not isinstance(step, dict):
                continue
            target = to_number(step.get("target_pct"))
            if target is None:
                continue
            ladder.append({
                "fraction": to_number(step.get("fraction")),
                "target_pct": target,
                "price_usd": round(price * (1 + target / 100), 12),
            })
        records.append(record(ctx, self.name, token, "tp_ladder", len(ladder), source, observed))
        reasons = [
            f"size {size} USD = min(request {requested}, liquidity cap {liquidity_cap}, "
            f"daily budget {remaining}) (ledger, {ctx.as_of_ts})",
            f"stop {stop} USD from price {price} USD (source {source}, {observed})",
        ]
        fields = {
            "requested_usd": requested,
            "max_size_usd": size,
            "entry_ref_price_usd": price,
            "stop_price_usd": stop,
            "tp_ladder": json.dumps(ladder, sort_keys=True),
            "trailing_trigger_pct": to_number(self.config.get("risk.stop.trailing_trigger_pct")),
            "trailing_stop_pct": to_number(self.config.get("risk.stop.trailing_stop_pct")),
            "remaining_daily_budget_usd": remaining,
            "realized_pnl_usd": None,
            "capital_verdict": "pass",
            "reasons": json.dumps(reasons, ensure_ascii=False),
        }
        return {
            "ok": True, "code": None, "reasons": reasons, "records": records,
            "fields": fields, "token_id": token,
            "chain": signal.get("chain"), "symbol": signal.get("symbol"),
            "source": source, "observed_ts": observed,
        }

    def run(
        self, ctx: Any, signals: Sequence[Mapping[str, Any]],
        requests: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Write approved.csv, rejected.csv and raw.jsonl. The ledger is untouched."""
        directory = ctx.config.path("storage.root") / self.name
        ledger = load_ledger(ctx.config)
        by_token = {str(item.get("token_id")): item for item in signals}
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []
        for request in requests or []:
            token = str(request.get("token_id") or "")
            result = self.plan(ctx, request, by_token.get(token), ledger)
            records.extend(result["records"])
            row = {
                **base_row(ctx, token),
                **{column: None for column in self.COLUMNS},
                **result["fields"],
                "source": result["source"],
                "observed_ts": result["observed_ts"],
                "chain": (by_token.get(token) or {}).get("chain"),
                "symbol": (by_token.get(token) or {}).get("symbol"),
            }
            if result["ok"]:
                approved.append(row)
            else:
                row["reason_code"] = result["code"]
                row["reason_detail"] = "; ".join(result["reasons"])
                row["capital_verdict"] = "fail"
                rejected.append(row)
        write_agent_files(directory, self.COLUMNS, approved, rejected, records)
        return approved, rejected

    def record_buy(self, ctx: Any, result: Mapping[str, Any]) -> dict[str, Any]:
        """Append a paper BUY intent. No execution, no wallet, no key."""
        fields = result["fields"]
        price = to_number(fields.get("entry_ref_price_usd")) or 0.0
        amount = to_number(fields.get("max_size_usd")) or 0.0
        fee, slip = self.cost_rates()
        row = {
            "event_id": f"buy-{ctx.run_id}-{result['token_id']}",
            "run_id": ctx.run_id,
            "as_of_ts": ctx.as_of_ts,
            "token_id": result["token_id"],
            "chain": result.get("chain"),
            "event": "BUY",
            "amount_usd": amount,
            "quantity": round(amount / price, 8) if price > 0 else None,
            "price_usd": price,
            "stop_price_usd": fields.get("stop_price_usd"),
            "tp_ladder": fields.get("tp_ladder"),
            "realized_pnl_usd": None,
            "fee_pct": fee,
            "slippage_pct": slip,
            "source": result.get("source"),
            "observed_ts": result.get("observed_ts"),
            "reason": f"paper plan only; {DISCLAIMER}",
            "disclaimer": DISCLAIMER,
        }
        append_ledger(self.config, [row])
        return row

    def record_sell(
        self, ctx: Any, token_id: str, exit_price: Any,
        fraction: float = 1.0, source: str = "operator",
        observed_ts: str | None = None,
    ) -> dict[str, Any]:
        """Append a paper SELL intent and its realized PnL after explicit costs."""
        parsed_observed = parse_ts(observed_ts) if observed_ts else None
        cutoff = parse_ts(ctx.as_of_ts)
        if parsed_observed and cutoff and parsed_observed > cutoff:
            return {"ok": False, "code": "LATE_DATA", "reasons": ["sell timestamp is later than as_of_ts"]}
        share = to_number(fraction)
        price = to_number(exit_price)
        if share is None or share <= 0 or share > 1 or price is None or price <= 0:
            return {"ok": False, "code": "INVALID_SELL", "reasons": ["price or fraction is invalid"]}
        position = positions_from_ledger(load_ledger(self.config)).get(str(token_id))
        if not position:
            return {"ok": False, "code": "NO_OPEN_POSITION", "reasons": ["no open paper position"]}
        quantity = position["qty"] * share
        entry = position["entry_price_usd"] or price
        proceeds = quantity * price
        fee, slip = self.cost_rates()
        cost = quantity * (entry + price) * (fee + slip) / 100
        realized = round(proceeds - quantity * entry - cost, 2)
        row = {
            "event_id": f"sell-{ctx.run_id}-{token_id}",
            "run_id": ctx.run_id,
            "as_of_ts": ctx.as_of_ts,
            "token_id": str(token_id),
            "chain": position.get("chain"),
            "event": "SELL",
            "amount_usd": round(proceeds, 2),
            "quantity": round(quantity, 8),
            "price_usd": price,
            "stop_price_usd": None,
            "tp_ladder": None,
            "realized_pnl_usd": realized,
            "fee_pct": fee,
            "slippage_pct": slip,
            "source": source,
            "observed_ts": observed_ts,
            "reason": f"paper exit after {fee}% fee and {slip}% slippage per side; {DISCLAIMER}",
            "disclaimer": DISCLAIMER,
        }
        append_ledger(self.config, [row])
        return {"ok": True, "code": None, "row": row, "realized_pnl_usd": realized}

    def raise_stop(
        self, ctx: Any, token_id: str, new_stop: Any,
        source: str = "operator", observed_ts: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """A stop can only move up. A lower value is logged as a denial."""
        stop = to_number(new_stop)
        if stop is None or stop <= 0:
            return {"ok": False, "code": "INVALID_STOP", "reasons": ["stop price is invalid"]}
        position = positions_from_ledger(load_ledger(self.config)).get(str(token_id))
        stored = position["stop_price_usd"] if position else None
        never_lower = self.config.get("risk.stop.never_lower", True) is not False
        if stored is not None and stop < stored and never_lower:
            denial = {
                "event_id": f"stop-denied-{ctx.run_id}-{token_id}",
                "run_id": ctx.run_id, "as_of_ts": ctx.as_of_ts,
                "token_id": str(token_id), "event": "STOP_UPDATE_DENIED",
                "stop_price_usd": stop, "source": source, "observed_ts": observed_ts,
                "reason": f"STOP_LOWER_DENIED: attempted {stop} below stored {stored}",
                "disclaimer": DISCLAIMER,
            }
            append_ledger(self.config, [denial])
            return {"ok": False, "code": "STOP_LOWER_DENIED", "row": denial,
                    "reasons": [denial["reason"]]}
        row = {
            "event_id": f"stop-{ctx.run_id}-{token_id}",
            "run_id": ctx.run_id, "as_of_ts": ctx.as_of_ts,
            "token_id": str(token_id), "chain": (position or {}).get("chain"),
            "event": "STOP_UPDATE", "stop_price_usd": stop,
            "source": source, "observed_ts": observed_ts,
            "reason": reason or f"stop raised to {stop}; {DISCLAIMER}",
            "disclaimer": DISCLAIMER,
        }
        append_ledger(self.config, [row])
        return {"ok": True, "code": None, "row": row}


def trailing_stop(
    manager: CapitalManager, ctx: Any, token_id: str, current_price: Any,
    source: str = "price", observed_ts: str | None = None,
) -> dict[str, Any]:
    """Raise the stop only after the configured trigger, never lower it."""
    price = to_number(current_price)
    position = positions_from_ledger(load_ledger(manager.config)).get(str(token_id))
    if price is None or not position or not position["entry_price_usd"]:
        return {"ok": False, "code": "NO_DATA", "reasons": ["price or position missing"]}
    trigger = to_number(manager.config.get("risk.stop.trailing_trigger_pct")) or 18
    tail = to_number(manager.config.get("risk.stop.trailing_stop_pct")) or 9
    if price < position["entry_price_usd"] * (1 + trigger / 100):
        return {"ok": False, "code": "TRIGGER_NOT_MET", "reasons": ["trailing trigger not reached"]}
    candidate = round(price * (1 - tail / 100), 12)
    return manager.raise_stop(
        ctx, token_id, candidate, source, observed_ts,
        reason=f"trailing stop at {candidate} after +{trigger}% trigger; not financial advice",
    )


def pnl_summary(config: Any) -> dict[str, Any]:
    """Read the paper ledger: realized PnL, open count and open exposure."""
    ledger = load_ledger(config)
    realized = round(sum(
        to_number(row.get("realized_pnl_usd")) or 0.0
        for row in ledger if str(row.get("event")) == "SELL"
    ), 2)
    positions = positions_from_ledger(ledger)
    exposure = round(sum(
        (position["entry_price_usd"] or 0.0) * position["qty"]
        for position in positions.values()
    ), 2)
    return {
        "realized_pnl_usd": realized,
        "closed_trades": sum(1 for row in ledger if str(row.get("event")) == "SELL"),
        "open_positions": len(positions),
        "open_exposure_usd": exposure,
        "disclaimer": DISCLAIMER,
    }
