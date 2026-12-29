"""On-chain agent: sniper concentration, labelled flows and deployer selling.

Trades come from the free GeckoTerminal pool-trades endpoint. Smart-money
labels are never inferred: they are read from an operator-supplied file and
stay null when that file is absent.
"""

from __future__ import annotations

from typing import Any

from phase1.schemas import ONCHAIN_COLUMNS
from phase1.sources import fetch_goplus
from phase1.util import parse_ts, to_number

from .base import Analysis, BaseAgent, reason
from .data import fetch_trades, load_operator_file

NULL_FIELDS = [
    "sniper_wallet_count", "sniper_share_pct", "smart_money_wallet_count",
    "smart_money_net_usd", "deployer_sells_pct",
]


class OnchainAgent(BaseAgent):
    name = "onchain"
    columns = ONCHAIN_COLUMNS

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
            analysis.fields = {**self.null_fields(NULL_FIELDS, why), "trades_observed": 0 if result.ok else None}
            analysis.reasons = [reason(f"trade history unavailable: {why}", "geckoterminal", result.observed_ts)]
            analysis.code = "API_ERROR" if not result.ok else "NO_DATA"
            return analysis
        analysis.fields["trades_observed"] = len(trades)

        first = parse_ts(candidate.get("first_seen_ts"))
        if first is None:
            analysis.fields.update(self.null_fields(
                ["sniper_wallet_count", "sniper_share_pct"], "no_data",
            ))
            analysis.reasons.append(reason(
                "pair creation time missing, sniper window cannot be computed",
                candidate.get("source") or "unknown", candidate.get("observed_ts"),
            ))
        else:
            window = float(self.config.get("agents.onchain.sniper_window_min", 15)) * 60
            snipers: dict[str, float] = {}
            buy_volume = 0.0
            for trade in trades:
                if trade["side"] != "buy" or trade["volume_usd"] is None:
                    continue
                buy_volume += trade["volume_usd"]
                if 0 <= trade["epoch"] - first.timestamp() <= window and trade["trader"]:
                    snipers[str(trade["trader"])] = snipers.get(str(trade["trader"]), 0.0) + trade["volume_usd"]
            analysis.fields["sniper_wallet_count"] = len(snipers)
            analysis.fields["sniper_share_pct"] = (
                round(100 * sum(snipers.values()) / buy_volume, 4) if buy_volume > 0 else 0.0
            )
            analysis.records.append(self.record(
                ctx, self.name, token_id, "geckoterminal", "sniper_share_pct",
                analysis.fields["sniper_share_pct"], result,
            ))

        labels = load_operator_file(self.config, "state.smart_money_labels")
        if not isinstance(labels, dict) or not labels:
            analysis.fields.update(self.null_fields(
                ["smart_money_wallet_count", "smart_money_net_usd"], "no_data",
            ))
            analysis.records.append(self.record(
                ctx, self.name, token_id, "operator", "smart_money_net_usd",
                None, null_reason="no_data",
            ))
        else:
            net: dict[str, float] = {}
            for trade in trades:
                trader = str(trade["trader"] or "")
                if trader not in labels or trade["volume_usd"] is None:
                    continue
                delta = trade["volume_usd"] if trade["side"] == "buy" else -trade["volume_usd"]
                net[trader] = net.get(trader, 0.0) + delta
            analysis.fields["smart_money_wallet_count"] = len(net)
            analysis.fields["smart_money_net_usd"] = round(sum(net.values()), 2) if net else 0.0
            analysis.records.append(self.record(
                ctx, self.name, token_id, "operator", "smart_money_net_usd",
                analysis.fields["smart_money_net_usd"],
            ))

        security, sec_result = fetch_goplus(ctx, fetcher, candidate)
        chain = str(candidate.get("chain") or "")
        creator = None
        if security:
            data = security["data"]
            creator = data.get("creator_address") if chain != "solana" else (data.get("creator") or {}).get("address")
        if not creator:
            analysis.fields["deployer_sells_pct"] = None
            analysis.records.append(self.record(
                ctx, self.name, token_id, "goplus", "deployer_sells_pct",
                None, sec_result, null_reason="no_data",
            ))
        else:
            sell_volume = sum(
                item["volume_usd"] for item in trades
                if item["side"] == "sell" and item["volume_usd"] is not None
            )
            deployer_sells = sum(
                item["volume_usd"] for item in trades
                if item["side"] == "sell" and item["trader"]
                and str(item["trader"]).lower() == str(creator).lower()
                and item["volume_usd"] is not None
            )
            analysis.fields["deployer_sells_pct"] = (
                round(100 * deployer_sells / sell_volume, 4) if sell_volume > 0 else 0.0
            )
            analysis.records.append(self.record(
                ctx, self.name, token_id, "geckoterminal", "deployer_sells_pct",
                analysis.fields["deployer_sells_pct"], result,
            ))

        verdict, code = self._verdict(analysis.fields, result)
        suffix_source, suffix_ts = "geckoterminal", result.observed_ts
        if verdict == "fail":
            analysis.reasons.append(reason("on-chain concentration or deployer selling above limit", suffix_source, suffix_ts))
        elif verdict == "watch":
            analysis.reasons.append(reason("elevated early-buyer or deployer activity", suffix_source, suffix_ts))
        else:
            analysis.reasons.append(reason("no on-chain red flag in the observed trades", suffix_source, suffix_ts))
        analysis.verdict, analysis.code = verdict, code
        return analysis

    def _verdict(self, fields: dict[str, Any], result: Any) -> tuple[str, str | None]:
        sniper = to_number(fields.get("sniper_share_pct"))
        if sniper is None:
            return "unknown", "DATA_INCOMPLETE"
        max_sniper = float(self.config.get("agents.onchain.sniper_share_max_pct", 35))
        max_deployer = float(self.config.get("agents.onchain.deployer_sell_max_pct", 25))
        deployer = to_number(fields.get("deployer_sells_pct"))
        net = to_number(fields.get("smart_money_net_usd"))
        if sniper > max_sniper or (deployer is not None and deployer > max_deployer):
            return "fail", "ONCHAIN_CONCENTRATION"
        if sniper > max_sniper * 0.7 or (deployer is not None and deployer > max_deployer * 0.7):
            return "watch", None
        if net is not None and net < 0:
            return "watch", None
        return "pass", None
