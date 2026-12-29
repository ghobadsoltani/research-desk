"""Technical agent: breakout, late-pump guard, VWAP/RSI and the BTC regime.

Candles are fetched with ``before_timestamp = as_of_ts`` and any candle whose
interval reaches past the snapshot is discarded, so a signal cannot see the
future. BTC comes from the keyless CoinGecko simple-price endpoint, once per run.
"""

from __future__ import annotations

from typing import Any

from phase1.schemas import TECHNICAL_COLUMNS
from phase1.util import to_number

from .base import Analysis, BaseAgent, reason
from .data import fetch_btc, fetch_ohlcv

NULL_FIELDS = [
    "breakout_detected", "breakout_level", "pump_duration_min", "late_pump_flag",
    "price_vs_vwap", "rsi_1h", "btc_regime", "btc_24h_change_pct",
]


def _rsi(closes: list[float], period: int) -> float | None:
    if len(closes) < period + 1 or period <= 0:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(len(closes) - period, len(closes))]
    gains = [max(0.0, change) for change in changes]
    losses = [max(0.0, -change) for change in changes]
    average_loss = sum(losses) / period
    if average_loss == 0:
        return 100.0
    average_gain = sum(gains) / period
    return round(100 - 100 / (1 + average_gain / average_loss), 4)


def _vwap(candles: list[dict[str, Any]]) -> float | None:
    priced = [item for item in candles if item["close"] is not None]
    if not priced:
        return None
    weighted = [(item["close"] or 0) * (item["volume"] or 0) for item in priced]
    weights = sum(item["volume"] or 0 for item in priced)
    return sum(weighted) / weights if weights > 0 else sum(item["close"] for item in priced) / len(priced)


class TechnicalAgent(BaseAgent):
    name = "technical"
    columns = TECHNICAL_COLUMNS

    def analyse(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> Analysis:
        token_id = candidate.get("token_id") or "unknown"
        analysis = Analysis()
        candles, gt_result = fetch_ohlcv(ctx, fetcher, candidate)
        btc, btc_result = fetch_btc(ctx, fetcher)
        analysis.records.extend([
            self.record(ctx, self.name, token_id, "geckoterminal", "candles_observed",
                        len(candles) if gt_result.ok else None, gt_result),
            self.record(ctx, self.name, token_id, "coingecko", "btc_24h_change_pct",
                        btc["change_24h_pct"] if btc_result.ok else None, btc_result),
        ])

        closes = [item["close"] for item in candles if item["close"] is not None]
        lookback = int(self.config.get("agents.technical.breakout_lookback", 24))
        period = int(self.config.get("agents.technical.rsi_period", 4))
        if len(closes) < max(3, period + 1):
            analysis.fields = {
                **self.null_fields(NULL_FIELDS, "no_data"),
                "btc_24h_change_pct": btc["change_24h_pct"] if btc_result.ok else None,
            }
            analysis.reasons = [reason(
                f"not enough candles for indicators: {len(closes)}",
                "geckoterminal", gt_result.observed_ts,
            )]
            analysis.code = "API_ERROR" if not gt_result.ok else "NO_DATA"
            return analysis

        prior_highs = [item["high"] for item in candles[:-1][-lookback:] if item["high"] is not None]
        if prior_highs and closes[-1] is not None:
            level = max(prior_highs)
            analysis.fields["breakout_detected"] = closes[-1] > level
            analysis.fields["breakout_level"] = round(level, 8)
        else:
            analysis.fields.update(self.null_fields(["breakout_detected", "breakout_level"], "no_data"))

        interval_minutes = int(self.config.get("sources.ohlcv_aggregate", 15)) * {
            "minute": 1, "hour": 60, "day": 1440,
        }.get(str(self.config.get("sources.ohlcv_timeframe", "minute")), 1)
        rising = 0
        for index in range(len(closes) - 1, 0, -1):
            if closes[index] > closes[index - 1]:
                rising += 1
            else:
                break
        analysis.fields["pump_duration_min"] = rising * interval_minutes
        analysis.fields["late_pump_flag"] = rising * interval_minutes >= float(
            self.config.get("agents.technical.late_pump_after_min", 120)
        )

        vwap = _vwap(candles[-int(self.config.get("agents.technical.vwap_lookback", 24)):])
        analysis.fields["price_vs_vwap"] = (
            round(100 * (closes[-1] - vwap) / vwap, 4) if vwap and vwap > 0 and closes[-1] is not None else None
        )
        analysis.fields["rsi_1h"] = _rsi(closes, period)

        change = to_number(btc["change_24h_pct"]) if btc_result.ok else None
        analysis.fields["btc_24h_change_pct"] = change
        on = float(self.config.get("agents.technical.btc_risk_on_pct", 1.0))
        off = float(self.config.get("agents.technical.btc_risk_off_pct", -1.0))
        if change is None:
            analysis.fields["btc_regime"] = None
        else:
            analysis.fields["btc_regime"] = "risk_on" if change >= on else "risk_off" if change <= off else "neutral"

        for field_name, value in analysis.fields.items():
            source = "coingecko" if field_name in {"btc_regime", "btc_24h_change_pct"} else "geckoterminal"
            analysis.records.append(self.record(
                ctx, self.name, token_id, source, field_name, value,
                btc_result if source == "coingecko" else gt_result,
            ))

        verdict, code = self._verdict(analysis.fields, gt_result)
        suffix = ("geckoterminal", gt_result.observed_ts)
        if verdict == "fail":
            analysis.reasons.append(reason("late pump or extended move above VWAP", *suffix))
        elif verdict == "watch":
            analysis.reasons.append(reason("BTC regime or momentum needs watching", *suffix))
        else:
            analysis.reasons.append(reason("no technical red flag in the observed candles", *suffix))
        analysis.verdict, analysis.code = verdict, code
        return analysis

    def _verdict(self, fields: dict[str, Any], result: Any) -> tuple[str, str | None]:
        if to_number(fields.get("price_vs_vwap")) is None or to_number(fields.get("rsi_1h")) is None:
            return "unknown", "DATA_INCOMPLETE"
        if fields.get("late_pump_flag") is True:
            return "fail", "LATE_PUMP"
        extended = to_number(fields.get("price_vs_vwap")) or 0
        if extended > 10:
            return "fail", "EXTENDED_ABOVE_VWAP"
        if fields.get("btc_regime") == "risk_off" or extended > 5 or (to_number(fields.get("rsi_1h")) or 0) > 70:
            return "watch", None
        return "pass", None
