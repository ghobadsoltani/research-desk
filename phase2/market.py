"""Market agent: wash-trading heuristics, trader diversity and exit slippage.

All metrics come from the free GeckoTerminal trades endpoint plus the pair
liquidity already captured by the Collector. The slippage model is a simple,
explicit approximation, not a quoted execution price.
"""

from __future__ import annotations

from typing import Any

from phase1.schemas import MARKET_COLUMNS
from phase1.util import to_number

from .base import Analysis, BaseAgent, reason
from .data import fetch_trades, provider_result, spread_pct

NULL_FIELDS = [
    "wash_trade_score", "wash_volume_pct", "unique_trader_ratio",
    "exit_slippage_buy_pct", "exit_slippage_sell_pct", "spread_pct",
    "volume_spike_ratio",
]


class MarketAgent(BaseAgent):
    name = "market"
    columns = MARKET_COLUMNS

    def analyse(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> Analysis:
        token_id = candidate.get("token_id") or "unknown"
        analysis = Analysis()
        trades, result = fetch_trades(ctx, fetcher, candidate)
        analysis.records.append(self.record(
            ctx, self.name, token_id, "geckoterminal", "trades_observed",
            len(trades) if result.ok else None, result,
        ))
        if not result.ok or not trades:
            why = result.error or "no_data"
            analysis.fields = self.null_fields(NULL_FIELDS, why)
            analysis.reasons = [reason(f"trade history unavailable: {why}", "geckoterminal", result.observed_ts)]
            analysis.code = "API_ERROR" if not result.ok else "NO_DATA"
            return analysis

        volumes = [item["volume_usd"] for item in trades if item["volume_usd"] is not None]
        total_volume = sum(volumes)
        step = float(self.config.get("agents.market.wash_round_step_usd", 100) or 100)
        counts: dict[float, int] = {}
        for volume in volumes:
            key = round(volume, 2)
            counts[key] = counts.get(key, 0) + 1
        suspicious = 0
        suspicious_volume = 0.0
        for trade in trades:
            volume = trade["volume_usd"]
            if volume is None:
                continue
            round_multiple = round(volume / step) * step
            is_round = step > 0 and abs(volume - round_multiple) <= step * 0.005
            is_repeated = counts.get(round(volume, 2), 0) >= 3
            if is_round or is_repeated or trade["is_anomalous"] is True:
                suspicious += 1
                suspicious_volume += volume
        analysis.fields["wash_trade_score"] = round(100 * suspicious / len(trades), 4)
        analysis.fields["wash_volume_pct"] = (
            round(100 * suspicious_volume / total_volume, 4) if total_volume > 0 else None
        )
        traders = {str(item["trader"]) for item in trades if item["trader"]}
        analysis.fields["unique_trader_ratio"] = round(len(traders) / len(trades), 4)
        analysis.fields["spread_pct"] = spread_pct(trades)

        window_hours = max(1.0, (max(item["epoch"] for item in trades) - min(item["epoch"] for item in trades)) / 3600)
        recent_cutoff = max(item["epoch"] for item in trades) - 3600
        recent = sum(
            item["volume_usd"] for item in trades
            if item["epoch"] >= recent_cutoff and item["volume_usd"] is not None
        )
        analysis.fields["volume_spike_ratio"] = (
            round(recent / (total_volume / window_hours), 4) if total_volume > 0 else None
        )

        liquidity = to_number(candidate.get("liquidity_usd"))
        if liquidity and liquidity > 0:
            size = min(
                float(self.config.get("agents.market.slippage_size_usd", 250) or 0),
                float(self.config.get("risk.max_position_usd", 0) or 0),
                liquidity * float(self.config.get("risk.max_liquidity_pct", 2) or 0) / 100,
            )
            slip = round(100 * size / (liquidity + size), 4)
            analysis.fields["exit_slippage_buy_pct"] = slip
            analysis.fields["exit_slippage_sell_pct"] = slip
        else:
            analysis.fields["exit_slippage_buy_pct"] = None
            analysis.fields["exit_slippage_sell_pct"] = None

        provenance = provider_result(candidate)
        for field_name, value in analysis.fields.items():
            analysis.records.append(self.record(
                ctx, self.name, token_id, provenance.source, field_name, value, provenance,
            ))

        verdict, code = self._verdict(analysis.fields, result)
        suffix_source, suffix_ts = "geckoterminal", result.observed_ts
        if verdict == "fail":
            analysis.reasons.append(reason("market quality below the configured limits", suffix_source, suffix_ts))
        elif verdict == "watch":
            analysis.reasons.append(reason("market quality needs watching", suffix_source, suffix_ts))
        else:
            analysis.reasons.append(reason("no wash or slippage flag in the observed trades", suffix_source, suffix_ts))
        analysis.verdict, analysis.code = verdict, code
        return analysis

    def _verdict(self, fields: dict[str, Any], result: Any) -> tuple[str, str | None]:
        wash = to_number(fields.get("wash_volume_pct"))
        unique = to_number(fields.get("unique_trader_ratio"))
        if wash is None or unique is None:
            return "unknown", "DATA_INCOMPLETE"
        max_wash = float(self.config.get("agents.market.wash_volume_max_pct", 30))
        min_unique = float(self.config.get("agents.market.min_unique_trader_ratio", 0.35))
        max_slip = float(self.config.get("agents.market.max_exit_slippage_pct", 3.0))
        slippages = [
            to_number(fields.get("exit_slippage_buy_pct")),
            to_number(fields.get("exit_slippage_sell_pct")),
        ]
        if wash > max_wash or unique < min_unique or any(value is not None and value > max_slip for value in slippages):
            return "fail", "MARKET_QUALITY"
        if wash > max_wash * 0.7 or unique < min_unique * 1.3:
            return "watch", None
        return "pass", None
