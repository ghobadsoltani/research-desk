"""Stable file contracts shared by Phase 1 agents."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

COMMON_COLUMNS = [
    "run_id", "token_id", "chain", "address", "symbol", "name", "pair_address",
    "as_of_ts", "observed_ts", "source", "source_url",
]
REASON_COLUMNS = ["reason_code", "reason_detail"]

COLLECTOR_COLUMNS = [
    "dex", "liquidity_usd", "volume_24h_usd", "price_usd", "age_min", "ingest_status", "universe",
]
SECURITY_COLUMNS = [
    "is_honeypot", "contract_verified", "owner_can_mint", "mint_authority_revoked",
    "lp_locked", "lp_lock_pct", "lp_unlock_ts", "top10_holder_pct",
    "deployer_holder_pct", "security_verdict", "security_score", "reasons",
]
ONCHAIN_COLUMNS = [
    "trades_observed", "sniper_wallet_count", "sniper_share_pct",
    "smart_money_wallet_count", "smart_money_net_usd", "deployer_sells_pct",
    "onchain_verdict", "reasons",
]
MARKET_COLUMNS = [
    "wash_trade_score", "wash_volume_pct", "unique_trader_ratio",
    "exit_slippage_buy_pct", "exit_slippage_sell_pct", "spread_pct",
    "volume_spike_ratio", "market_verdict", "reasons",
]
TECHNICAL_COLUMNS = [
    "breakout_detected", "breakout_level", "pump_duration_min", "late_pump_flag",
    "price_vs_vwap", "rsi_1h", "btc_regime", "btc_24h_change_pct",
    "technical_verdict", "reasons",
]
NARRATIVE_COLUMNS = [
    "theme_tags", "narrative_score", "catalyst_type", "catalyst_ts",
    "narrative_verdict", "reasons",
]
SOCIAL_COLUMNS = [
    "mentions_observed", "bot_score", "unique_authors_ratio", "mention_velocity",
    "sentiment_score", "social_verdict", "reasons",
]
FUNDAMENTAL_COLUMNS = [
    "website_present", "twitter_present", "telegram_present", "discord_present",
    "coingecko_listed", "total_supply", "market_cap_usd", "fdv_usd", "fdv_to_market_cap",
    "github_url", "github_stars", "github_last_push_ts", "github_archived",
    "vesting_known", "audit_known", "fundamental_score", "reasons",
]
LLM_COLUMNS = [
    "llm_provider", "llm_model", "llm_status", "thesis", "confidence_0_100",
    "entry_conditions", "invalidation_conditions", "llm_risks", "evidence_refs",
    "llm_verdict", "reasons",
]
FORECAST_COLUMNS = [
    "forecast_status", "method", "based_on_cases", "min_cases", "match_level",
    "targets", "peak_return_pct", "time_to_peak_hours", "exit_deadline_hours",
    "confidence", "calibrated", "forecast_verdict", "reasons",
]
REGIME_COLUMNS = [
    "fear_greed", "fear_greed_class", "fear_greed_change_1d",
    "btc_dominance_pct", "eth_dominance_pct", "total_market_cap_usd",
    "market_cap_change_24h_pct", "btc_24h_change_pct", "btc_7d_change_pct",
    "eth_24h_change_pct", "sol_24h_change_pct", "stablecoin_supply_usd",
    "stablecoin_change_1d_pct", "stablecoin_change_7d_pct", "risk_regime", "reasons",
]
# Phase 8: wallet tracking. One row per wallet in the approved/rejected files;
# the summary and ledger files under data/wallets/ use the extra column lists below.
WALLET_COLUMNS = [
    "wallet_id", "trades_observed", "buys", "sells", "tokens_seen", "tokens_bought",
    "tokens_sold", "buy_volume_usd", "sell_volume_usd", "net_flow_usd",
    "realized_pnl_usd", "unrealized_pnl_usd", "total_pnl_usd", "roi_pct",
    "closed_positions", "winning_positions", "win_rate_pct", "open_positions",
    "best_token_id", "best_token_symbol", "best_token_pnl_usd",
    "last_buy_ts", "last_buy_symbol", "last_sell_ts", "last_sell_symbol",
    "first_seen_ts", "last_active_ts", "pnl_basis", "wallet_confidence",
    "wallet_status", "profit_rank", "wallet_verdict", "experimental", "reasons",
]
WALLET_SUMMARY_COLUMNS = [
    "wallet_id", "wallet", "chain", "trades_observed", "buys", "sells", "tokens_seen",
    "tokens_bought", "tokens_sold", "buy_volume_usd", "sell_volume_usd", "net_flow_usd",
    "realized_pnl_usd", "unrealized_pnl_usd", "total_pnl_usd", "roi_pct",
    "closed_positions", "winning_positions", "win_rate_pct", "open_positions",
    "best_token_id", "best_token_symbol", "best_token_pnl_usd",
    "last_buy_ts", "last_buy_symbol", "last_sell_ts", "last_sell_symbol",
    "first_seen_ts", "last_active_ts", "pnl_basis", "wallet_confidence",
    "wallet_status", "profit_rank", "reason_code", "reason_detail",
]
WALLET_TRADE_COLUMNS = [
    "trade_id", "wallet_id", "wallet", "chain", "token_id", "symbol", "side",
    "volume_usd", "price_usd", "token_amount", "ts", "epoch", "tx_hash",
    "pair_address", "is_anomalous", "source", "source_url", "run_id", "observed_ts",
]
WALLET_POSITION_COLUMNS = [
    "wallet_id", "wallet", "chain", "token_id", "symbol", "buys", "sells",
    "buy_volume_usd", "sell_volume_usd", "priced_buy_volume_usd",
    "realized_pnl_usd", "unrealized_pnl_usd", "total_pnl_usd", "roi_pct",
    "token_qty_open", "cost_basis_open_usd", "mark_price_usd", "mark_price_source", "mark_price_ts",
    "market_value_usd", "avg_buy_price_usd", "avg_sell_price_usd",
    "unmatched_sell_usd", "priced_trades", "unpriced_trades", "basis", "status",
    "first_trade_ts", "last_trade_ts",
]
FOLLOWED_ACTIVITY_COLUMNS = [
    "ts", "wallet_id", "wallet", "chain", "tracked_rank", "symbol", "token_id",
    "side", "volume_usd", "price_usd", "token_amount", "tx_hash", "source", "source_url",
]
MINER_COLUMNS = [
    "rule_id", "feature", "operator", "threshold", "window", "support",
    "winner_rate", "control_rate", "lift", "p_value", "p_adjusted",
    "rule_status", "reasons",
]
BACKTEST_COLUMNS = [
    "rule_id", "split", "trades", "gross_return_pct", "net_return_pct",
    "win_rate_pct", "passed", "reasons",
]
EXIT_COLUMNS = [
    "exit_score", "exit_action", "exit_fraction", "peak_return_pct",
    "current_drawdown_pct", "stop_hit", "tp_hit_count", "emergency_flags",
    "exit_verdict", "reasons",
]
CAPITAL_COLUMNS = [
    "requested_usd", "max_size_usd", "entry_ref_price_usd", "stop_price_usd",
    "tp_ladder", "trailing_trigger_pct", "trailing_stop_pct",
    "remaining_daily_budget_usd", "realized_pnl_usd",
    "capital_verdict", "reasons",
]
STRATEGY_COLUMNS = [
    "strategy_id", "strategy_hash", "strategy_version", "strategy_status",
    "universe", "entry_rules", "min_score", "size_rules", "exit_rules", "guards",
    "backtest_trades", "backtest_net_return_pct", "backtest_win_rate_pct",
    "approval_state", "strategy_verdict", "reasons",
]
REPORT_COLUMNS = [
    "report_id", "language", "path", "signals_count", "top_signal",
    "strategy_id", "strategy_hash", "report_verdict", "reasons",
]
LEDGER_COLUMNS = [
    "event_id", "run_id", "as_of_ts", "token_id", "chain", "event",
    "amount_usd", "quantity", "price_usd", "stop_price_usd", "tp_ladder",
    "realized_pnl_usd", "fee_pct", "slippage_pct", "source",
    "observed_ts", "reason", "disclaimer",
]

AGENT_COLUMNS: dict[str, list[str]] = {
    "security": SECURITY_COLUMNS,
    "onchain": ONCHAIN_COLUMNS,
    "market": MARKET_COLUMNS,
    "technical": TECHNICAL_COLUMNS,
    "narrative": NARRATIVE_COLUMNS,
    "social": SOCIAL_COLUMNS,
    "fundamental": FUNDAMENTAL_COLUMNS,
    "llm_analyst": LLM_COLUMNS,
    "forecast": FORECAST_COLUMNS,
    "market_regime": REGIME_COLUMNS,
    "wallets": WALLET_COLUMNS,
    "pattern_miner": MINER_COLUMNS,
    "backtest": BACKTEST_COLUMNS,
    "exit_strategist": EXIT_COLUMNS,
    "capital_manager": CAPITAL_COLUMNS,
    "strategy": STRATEGY_COLUMNS,
    "reporter": REPORT_COLUMNS,
}


def ensure_agent_files(directory: Path, extra_columns: Sequence[str] = ()) -> None:
    """Create the three files an agent must always leave behind, even if empty."""
    directory.mkdir(parents=True, exist_ok=True)
    approved_cols = [*COMMON_COLUMNS, *extra_columns]
    rejected_cols = [*COMMON_COLUMNS, *REASON_COLUMNS, *extra_columns]
    for filename, columns in (("approved.csv", approved_cols), ("rejected.csv", rejected_cols)):
        path = directory / filename
        if not path.exists():
            with path.open("w", newline="", encoding="utf-8") as handle:
                csv.DictWriter(handle, fieldnames=columns).writeheader()
    raw = directory / "raw.jsonl"
    if not raw.exists():
        raw.touch()


def write_rows(path: Path, columns: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> int:
    rows = list(rows)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) for key in columns})
    return len(rows)


def append_jsonl(path: Path, records: Iterable[Mapping[str, Any]]) -> int:
    records = list(records)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return len(records)


def blank_row(columns: Sequence[str], **values: Any) -> dict[str, Any]:
    row: dict[str, Any] = {name: None for name in columns}
    row.update(values)
    return row
