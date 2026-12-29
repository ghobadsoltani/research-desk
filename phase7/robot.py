"""Machine-readable strategy package for a future execution bot.

One JSON document per run: the hash-bound strategy card, the macro regime, the
forecast policy and every current signal with its growth-and-timing outlook.
It is a research artifact. ``live_ready`` stays false until the rules are
validated, the operator approved the current hash and the mode is LIVE. No
order, wallet or exchange key is touched here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

SCHEMA = "research-desk-bot-strategy/v1"
DISCLAIMER = "not financial advice"
EXECUTION_NOTE = (
    "Research signal only. No order, wallet or exchange key is used. "
    "LIVE requires validated rules, operator approval of the current hash and all live gates."
)


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _signal_item(signal: Mapping[str, Any]) -> dict[str, Any]:
    features = signal.get("features") if isinstance(signal.get("features"), Mapping) else {}
    status = signal.get("rule_status") or "experimental"
    return {
        "signal_id": signal.get("signal_id"),
        "token_id": signal.get("token_id"),
        "chain": signal.get("chain"),
        "symbol": signal.get("symbol"),
        "observed_ts": signal.get("observed_ts"),
        "score": _num(signal.get("score")),
        "rule_status": status,
        "price_usd": _num(features.get("price_usd")),
        "liquidity_usd": _num(features.get("liquidity_usd")),
        "volume_24h_usd": _num(features.get("volume_24h_usd")),
        "max_size_usd": _num(signal.get("max_size_usd")),
        "risk_flags": list(signal.get("risks") or []),
        "forecast": signal.get("forecast"),
    }


def _wallet_block(wallets: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Wallet leaderboard snapshot from the Phase 8 tracker, or null when absent."""
    if not isinstance(wallets, Mapping):
        return None
    return {
        "status": wallets.get("status"),
        "method": wallets.get("method"),
        "note": wallets.get("note"),
        "experimental": True,
        "counts": wallets.get("counts") or {},
        "top_wallets": list(wallets.get("top_wallets") or []),
        "recent_activity": list(wallets.get("recent_activity") or []),
    }


def build_robot_payload(
    config: Any, ctx: Any, signals: Sequence[Mapping[str, Any]],
    card: Mapping[str, Any], regime: Mapping[str, Any] | None = None,
    wallets: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    mode = str(config.get("telegram.mode", "RESEARCH")).upper()
    approval = card.get("approval") or {}
    approved = bool(approval.get("approved"))
    status = card.get("status")
    validated = status == "validated"
    regime_keys = (
        "status", "as_of_ts", "observed_ts", "risk_regime", "fear_greed",
        "fear_greed_class", "fear_greed_change_1d", "btc_dominance_pct",
        "btc_24h_change_pct", "btc_7d_change_pct", "eth_24h_change_pct",
        "sol_24h_change_pct", "market_cap_change_24h_pct",
        "stablecoin_change_1d_pct", "stablecoin_change_7d_pct", "reasons",
    )
    return {
        "schema": SCHEMA,
        "generated_ts": ctx.as_of_ts,
        "run_id": ctx.run_id,
        "mode": mode,
        "strategy_id": card.get("strategy_id"),
        "strategy_hash": card.get("strategy_hash"),
        "status": status,
        "approval": {"approved": approved, "reason": approval.get("reason")},
        "execution": {
            "research_only": True,
            "paper_ready": mode in {"PAPER", "LIVE"} and validated,
            "live_ready": mode == "LIVE" and validated and approved,
            "note": EXECUTION_NOTE,
        },
        "entry": card.get("entry"),
        "size": card.get("size"),
        "exit": card.get("exit"),
        "guards": card.get("guards"),
        "forecast_policy": card.get("forecast"),
        "regime": {key: regime.get(key) for key in regime_keys} if isinstance(regime, Mapping) else None,
        "wallets": _wallet_block(wallets),
        "signals": [_signal_item(signal) for signal in signals],
        "disclaimer": DISCLAIMER,
    }


def write_robot_payload(
    config: Any, ctx: Any, signals: Sequence[Mapping[str, Any]],
    card: Mapping[str, Any], regime: Mapping[str, Any] | None = None,
    wallets: Mapping[str, Any] | None = None,
) -> Path:
    directory = config.path("storage.root") / "strategy"
    archive = directory / "bot_payloads"
    directory.mkdir(parents=True, exist_ok=True)
    archive.mkdir(parents=True, exist_ok=True)
    payload = build_robot_payload(config, ctx, signals, card, regime, wallets)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    current = directory / "bot_payload.json"
    current.write_text(text, encoding="utf-8")
    (archive / f"bot_payload-{ctx.run_id}.json").write_text(text, encoding="utf-8")
    return current
