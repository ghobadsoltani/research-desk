"""Exit Strategist: an explained exit plan for each open paper position.

The exit_score is a simple, auditable sum of documented pressures. Higher means
more reason to leave. Emergency flags found after entry override everything.
This is a plan only: nothing here sells, and every reason carries source and time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from phase1.schemas import EXIT_COLUMNS
from phase1.util import flag, iso_from_epoch, parse_ts, to_number
from .data import (
    base_row, latest_signal, load_post_entry, post_entry_flag, price_at_or_before,
    price_history, record, write_agent_files, positions_from_ledger, load_ledger,
)

DISCLAIMER = "not financial advice"

FLAG_MAP: dict[str, tuple[str, bool]] = {
    "honeypot": ("is_honeypot", True),
    "mint_active": ("owner_can_mint", True),
    "lp_unlocked": ("lp_locked", False),
    "deployer_dump": ("deployer_dump", True),
}


@dataclass
class ExitAnalysis:
    fields: dict[str, Any] = field(default_factory=dict)
    verdict: str = "unknown"
    code: str | None = None
    reasons: list[str] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)


class ExitStrategist:
    name = "exit_strategist"
    COLUMNS = EXIT_COLUMNS

    def __init__(self, config: Any):
        self.config = config

    def _weight(self, name: str, default: float) -> float:
        weights = self.config.get("risk.exit_weights", {}) or {}
        value = to_number(weights.get(name))
        return default if value is None else value

    def _threshold(self, name: str, default: float) -> float:
        thresholds = self.config.get("risk.exit_thresholds", {}) or {}
        value = to_number(thresholds.get(name))
        return default if value is None else value

    def analyse(
        self, ctx: Any, token_id: str, position: Mapping[str, Any],
        signal: Mapping[str, Any] | None,
        prices: Mapping[str, list[tuple[int, float, str | None]]],
        post_payload: Mapping[str, Any] | None,
    ) -> ExitAnalysis:
        token = str(token_id)
        source = str((signal or {}).get("source") or position.get("source") or "signals")
        observed = (signal or {}).get("observed_ts") or (signal or {}).get("as_of_ts") \
            or position.get("observed_ts")
        features = (signal or {}).get("features") or {}
        if not isinstance(features, dict):
            features = {}
        records: list[dict[str, Any]] = []
        reasons: list[str] = []

        emergency: list[str] = []
        for flag_name in (self.config.get("risk.emergency_flags") or []):
            mapping = FLAG_MAP.get(str(flag_name))
            if not mapping:
                continue
            key, active_value = mapping
            value, src, obs, null_reason = post_entry_flag(post_payload, key, ctx.as_of_ts)
            records.append(record(ctx, self.name, token, f"post_{key}", value, src, obs, null_reason))
            coerced = flag(value)
            if coerced is not None and coerced is active_value:
                emergency.append(str(flag_name))
                reasons.append(f"{flag_name} active after entry ({src}, {obs})")
        score = self._threshold("emergency", 90) if emergency else 0

        verdicts = (signal or {}).get("verdicts") or {}
        if not isinstance(verdicts, dict):
            verdicts = {}
        fails = [name for name, value in verdicts.items() if value == "fail"]
        watches = [name for name, value in verdicts.items() if value == "watch"]
        records.append(record(ctx, self.name, token, "verdict_fail_count", len(fails),
                              source, observed, None if signal else "no_data"))
        if fails or watches:
            points = self._weight("fail_verdict", 20) * len(fails) \
                + self._weight("watch_verdict", 5) * len(watches)
            score += points
            reasons.append(
                f"{len(fails)} fail and {len(watches)} watch verdict(s) "
                f"(signals, {(signal or {}).get('as_of_ts')})"
            )

        late = features.get("late_pump_flag")
        late_bool = late if isinstance(late, bool) else None
        records.append(record(ctx, self.name, token, "late_pump_flag", late_bool,
                              source, observed, None if late_bool is not None else "no_data"))
        if late_bool is True:
            score += self._weight("late_pump", 15)
            reasons.append(f"late pump flag (signals, {observed})")

        btc = to_number(features.get("btc_24h_change_pct"))
        records.append(record(ctx, self.name, token, "btc_24h_change_pct", btc,
                              source, observed, None if btc is not None else "no_data"))
        risk_off = to_number(self.config.get("agents.technical.btc_risk_off_pct"))
        if btc is not None and risk_off is not None and btc <= risk_off:
            score += self._weight("btc_risk_off", 15)
            reasons.append(f"BTC 24h {btc}% is risk_off (signals, {observed})")

        cutoff = parse_ts(ctx.as_of_ts)
        cutoff_epoch = int(cutoff.timestamp()) if cutoff else 0
        opened = parse_ts(position.get("opened_ts"))
        opened_epoch = int(opened.timestamp()) if opened else cutoff_epoch
        window = [
            item for item in prices.get(token, [])
            if opened_epoch <= item[0] <= cutoff_epoch
        ]
        current_point = price_at_or_before(window, cutoff_epoch)
        current = current_point[1] if current_point else to_number(features.get("price_usd"))
        price_source = current_point[2] if current_point and current_point[2] else source
        price_observed = iso_from_epoch(current_point[0]) if current_point else observed
        records.append(record(ctx, self.name, token, "current_price_usd", current,
                              price_source, price_observed,
                              None if current is not None else "no_data"))

        entry = to_number(position.get("entry_price_usd")) or 0.0
        peak = max((item[1] for item in window), default=None)
        if peak is None and current is not None:
            peak = current
        peak_return = round(100 * (peak / entry - 1), 4) \
            if peak is not None and entry > 0 else None
        drawdown = round(100 * (current / peak - 1), 4) \
            if current is not None and peak and peak > 0 else None
        records.append(record(ctx, self.name, token, "peak_return_pct", peak_return,
                              price_source, price_observed,
                              None if peak_return is not None else "no_data"))
        records.append(record(ctx, self.name, token, "current_drawdown_pct", drawdown,
                              price_source, price_observed,
                              None if drawdown is not None else "no_data"))

        winner_pct = to_number(self.config.get("miner.winner_return_pct")) or 50
        winner_reached = peak_return is not None and peak_return >= winner_pct
        if winner_reached:
            score += self._weight("winner_reached", 25)
            reasons.append(
                f"peak {peak_return}% reached the {winner_pct}% winner mark "
                f"({price_source}, {price_observed})"
            )
        drawdown_pct = to_number(self.config.get("risk.drawdown_exit_pct")) or 20
        drawdown_hit = drawdown is not None and -drawdown >= drawdown_pct
        if drawdown_hit:
            score += self._weight("drawdown", 20)
            reasons.append(
                f"drawdown {drawdown}% from peak ({price_source}, {price_observed})"
            )

        stop = to_number(position.get("stop_price_usd"))
        stop_hit = current is not None and stop is not None and current <= stop
        if stop_hit:
            score = max(score, self._threshold("full", 75))
            reasons.append(f"price {current} at or below stop {stop} ({price_source}, {price_observed})")

        stale_hours = to_number(self.config.get("risk.stale_hold_hours")) or 24
        hours = (cutoff - opened).total_seconds() / 3600 if cutoff and opened else None
        stale = hours is not None and hours >= stale_hours and not winner_reached
        if stale:
            score += self._weight("stale_hold", 10)
            reasons.append(f"held {round(hours, 1)}h without a winner (ledger, {ctx.as_of_ts})")

        tp_hit = 0
        for step in (position.get("tp_ladder") or []):
            level = to_number(step.get("price_usd")) if isinstance(step, Mapping) else None
            if level and peak is not None and peak >= level:
                tp_hit += 1
        if tp_hit:
            reasons.append(f"{tp_hit} TP level(s) reached ({price_source}, {price_observed})")

        if not signal and not window and not emergency:
            text = "no post-entry signal, price or flag; keeping the position unchanged"
            return ExitAnalysis(
                fields={
                    "exit_score": None, "exit_action": "HOLD", "exit_fraction": 0,
                    "peak_return_pct": None, "current_drawdown_pct": None,
                    "stop_hit": False, "tp_hit_count": 0,
                    "emergency_flags": json.dumps([]),
                    "exit_verdict": "unknown", "reasons": json.dumps([text], ensure_ascii=False),
                },
                verdict="unknown", code="NO_DATA", reasons=[text], records=records,
            )

        score = int(min(100, max(0, score)))
        if emergency:
            action, verdict = "EMERGENCY_EXIT", "fail"
        elif stop_hit or score >= self._threshold("full", 75):
            action, verdict = "FULL_SELL", "fail"
        elif score >= self._threshold("partial", 45):
            action, verdict = "PARTIAL", "fail"
        else:
            action, verdict = "HOLD", "watch"
        fraction = to_number(self.config.get("risk.partial_fraction"))
        fraction = 0.33 if fraction is None else fraction
        exit_fraction = {"HOLD": 0.0, "PARTIAL": fraction, "FULL_SELL": 1.0, "EMERGENCY_EXIT": 1.0}[action]
        reasons.append(f"exit_score {score} -> {action} ({DISCLAIMER})")
        fields = {
            "exit_score": score,
            "exit_action": action,
            "exit_fraction": exit_fraction,
            "peak_return_pct": peak_return,
            "current_drawdown_pct": drawdown,
            "stop_hit": stop_hit,
            "tp_hit_count": tp_hit,
            "emergency_flags": json.dumps(emergency, sort_keys=True),
            "exit_verdict": verdict,
            "reasons": json.dumps(reasons, ensure_ascii=False),
        }
        return ExitAnalysis(fields=fields, verdict=verdict, reasons=reasons, records=records)

    def run(
        self, ctx: Any, signals: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Write one exit plan per open paper position, plus the three agent files."""
        directory = ctx.config.path("storage.root") / self.name
        positions = positions_from_ledger(load_ledger(ctx.config))
        prices = price_history(ctx.config)
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []
        for token, position in positions.items():
            signal = latest_signal(ctx.config, token, ctx.as_of_ts)
            analysis = self.analyse(
                ctx, token, position, signal, prices, load_post_entry(ctx.config, token),
            )
            records.extend(analysis.records)
            row = {
                **base_row(ctx, token),
                **{column: None for column in self.COLUMNS},
                **analysis.fields,
                "chain": position.get("chain"),
                "source": (signal or {}).get("source") or position.get("source"),
                "observed_ts": (signal or {}).get("observed_ts") or position.get("observed_ts"),
                "exit_verdict": analysis.verdict,
            }
            if analysis.code:
                row["reason_code"] = analysis.code
                row["reason_detail"] = "; ".join(analysis.reasons)
                rejected.append(row)
            else:
                approved.append(row)
        write_agent_files(directory, self.COLUMNS, approved, rejected, records)
        return approved, rejected
