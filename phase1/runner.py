"""Orchestration: one run, all enabled agents, no trading and no lookahead."""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from phase3.history import append_prices
from phase3.miner import condition
from phase3.rules import active_rules, validation_state

from .collector import Collector
from .infra import HttpFetcher
from .schemas import append_jsonl
from .security import SecurityAnalyzer
from .util import to_number

DISCLAIMER = "not financial advice"

AGENT_CLASSES = {
    "onchain": ("phase2.onchain", "OnchainAgent"),
    "market": ("phase2.market", "MarketAgent"),
    "technical": ("phase2.technical", "TechnicalAgent"),
    "narrative": ("phase2.narrative", "NarrativeAgent"),
    "social": ("phase2.social", "SocialAgent"),
    "fundamental": ("phase2.fundamental", "FundamentalAgent"),
}

RISK_RULES = {
    "top10_holder_pct": ("max_top10_pct", "agents.security", "top10 holders"),
    "deployer_holder_pct": ("max_deployer_pct", "agents.security", "deployer holds"),
    "sniper_share_pct": ("sniper_share_max_pct", "agents.onchain", "sniper share"),
    "deployer_sells_pct": ("deployer_sell_max_pct", "agents.onchain", "deployer sell share"),
    "wash_volume_pct": ("wash_volume_max_pct", "agents.market", "wash volume"),
    "exit_slippage_sell_pct": ("max_exit_slippage_pct", "agents.market", "exit slippage"),
}

FEATURE_FIELDS = [
    "score", "price_usd", "liquidity_usd", "volume_24h_usd", "age_min",
    "top10_holder_pct", "deployer_holder_pct", "sniper_share_pct",
    "deployer_sells_pct", "smart_money_net_usd", "wash_volume_pct",
    "unique_trader_ratio", "spread_pct", "volume_spike_ratio",
    "exit_slippage_sell_pct", "breakout_detected", "pump_duration_min",
    "late_pump_flag", "price_vs_vwap", "rsi_1h", "btc_24h_change_pct",
    "narrative_score", "bot_score", "unique_authors_ratio",
    "mention_velocity", "sentiment_score", "fundamental_score",
]


def collect_features(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, float | None]:
    """Snapshot numeric, decision-time features so the Miner can reuse them."""
    features: dict[str, float | None] = {}
    for name in FEATURE_FIELDS:
        value = None
        for row in rows.values():
            if name in row and row[name] is not None:
                value = row[name]
                break
        if isinstance(value, bool):
            features[name] = 1.0 if value else 0.0
        else:
            features[name] = to_number(value)
    return features


@dataclass
class RunContext:
    config: Any
    run_id: str
    as_of_ts: str


def create_context(config: Any, now: datetime | None = None) -> RunContext:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    lag = float(config.get("runtime.as_of_lag_min", 1) or 0)
    as_of = (current - timedelta(minutes=lag)).astimezone(timezone.utc)
    return RunContext(config, as_of.strftime("%Y%m%dT%H%M%SZ"), as_of.strftime("%Y-%m-%dT%H:%M:%SZ"))


def load_agent(name: str, config: Any) -> Any:
    if name == "security":
        return SecurityAnalyzer(config)
    module_name, class_name = AGENT_CLASSES[name]
    return getattr(importlib.import_module(module_name), class_name)(config)


def run_phase2(
    ctx: RunContext, fetcher: Any, candidates: list[dict[str, Any]],
) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Run every enabled Phase 2 agent on the collector-approved universe."""
    results: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    for name in AGENT_CLASSES:
        if not ctx.config.get(f"agents.enabled.{name}", False):
            continue
        results[name] = load_agent(name, ctx.config).run(ctx, fetcher, candidates)
    return results


def _risk_notes(row: Mapping[str, Any], config: Any) -> list[str]:
    notes: list[str] = []
    suffix = f"{row.get('source') or 'unknown'}, {row.get('observed_ts') or 'unknown'}"
    for field_name, (key, section, label) in RISK_RULES.items():
        value = to_number(row.get(field_name))
        limit = config.get(f"{section}.{key}")
        if value is None or limit is None:
            continue
        if value > float(limit) * 0.7:
            notes.append(f"{label} {value}% ({suffix})")
    if row.get("lp_locked") is False:
        notes.append(f"LP not marked locked ({suffix})")
    if row.get("contract_verified") is False:
        notes.append(f"contract source not verified ({suffix})")
    if row.get("btc_regime") == "risk_off":
        notes.append(f"BTC regime risk_off ({suffix})")
    if row.get("late_pump_flag") is True:
        notes.append(f"late pump ({suffix})")
    return notes


def build_signals(
    ctx: RunContext,
    agent_results: Mapping[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    config = ctx.config
    weights = config.get("agents.weights", {}) or {}
    verdict_values = config.get("agents.verdict_value", {}) or {}
    enabled = [name for name in weights if config.get(f"agents.enabled.{name}", False)]
    total_weight = sum(float(weights[name]) for name in enabled)
    threshold = float(config.get("agents.thresholds.min_score_to_signal", 50))
    veto = set(config.get("agents.veto_on_fail", ["security", "onchain", "market", "technical"]) or [])
    validated, validated_ids, registry = validation_state(config)
    rule_defs = active_rules(config)
    rule_bonus = float(config.get("backtest.rule_score_bonus", 0) or 0)

    by_token: dict[Any, dict[str, dict[str, Any]]] = {}
    for name, (approved, rejected) in agent_results.items():
        for row in [*approved, *rejected]:
            token = row.get("token_id")
            if token:
                by_token.setdefault(token, {})[name] = row

    signals: list[dict[str, Any]] = []
    for token_id, rows in by_token.items():
        verdicts = {
            name: str(rows.get(name, {}).get(f"{name}_verdict") or "unknown") for name in enabled
        }
        if any(verdicts.get(name) == "fail" for name in veto):
            continue
        raw = sum(
            float(weights[name]) * float(verdict_values.get(verdicts[name], 0)) for name in enabled
        )
        score = round(100 * raw / total_weight) if total_weight else 0
        features = collect_features(rows)
        matched_rules = [
            str(rule.get("rule_id")) for rule in rule_defs
            if condition(
                str(rule.get("feature") or ""),
                str(rule.get("operator") or ">="),
                float(rule.get("threshold") or 0),
                features.get(rule.get("feature")),
            )
        ]
        if matched_rules and rule_bonus:
            score = min(100, score + rule_bonus)
        if score < threshold:
            continue

        primary = rows.get("security") or next(iter(rows.values()))
        liquidity = to_number(primary.get("liquidity_usd"))
        cap = float(config.get("risk.max_position_usd", 0) or 0)
        liquidity_cap = liquidity * float(config.get("risk.max_liquidity_pct", 0) or 0) / 100.0 if liquidity else None
        max_size = min(cap, liquidity_cap) if liquidity_cap is not None else None
        reasons: list[str] = []
        risks: list[str] = []
        for name, row in rows.items():
            try:
                reasons.extend(json.loads(row.get("reasons") or "[]"))
            except json.JSONDecodeError:
                pass
            risks.extend(_risk_notes(row, config))
        signals.append({
            "signal_id": f"sig-{ctx.run_id}-{token_id}",
            "run_id": ctx.run_id,
            "as_of_ts": ctx.as_of_ts,
            "token_id": token_id,
            "chain": primary.get("chain"),
            "symbol": primary.get("symbol"),
            "source": primary.get("source") or "signals",
            "observed_ts": primary.get("observed_ts") or ctx.as_of_ts,
            "score": score,
            "score_breakdown": {name: verdicts[name] for name in enabled},
            "verdicts": verdicts,
            "features": features,
            "matched_rule_ids": matched_rules,
            "rule_score_bonus": rule_bonus if matched_rules else 0,
            "reasons": reasons,
            "risks": risks,
            "max_size_usd": round(max_size, 2) if max_size is not None else None,
            "rule_status": "validated" if validated else "experimental",
            "validated_rule_ids": validated_ids,
            "experimental_notes": [] if validated else [
                "Phase 2 agent rules are unvalidated until Pattern-Miner and Backtest pass."
            ],
            "unvalidated_rules": not validated,
            "validation_run_id": registry.get("run_id") if validated else None,
            "disclaimer": DISCLAIMER,
        })
    return signals


def run_phase4(
    ctx: RunContext, signals: list[dict[str, Any]],
) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Plan exits and capital from signals and operator intents. Never trades."""
    results: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    config = ctx.config
    if config.get("agents.enabled.exit_strategist", False):
        from phase4.exit import ExitStrategist

        results["exit_strategist"] = ExitStrategist(config).run(ctx, signals)
    if config.get("agents.enabled.capital_manager", False):
        from phase4.capital import CapitalManager
        from phase4.data import load_buy_requests

        requests = load_buy_requests(config, ctx.as_of_ts)
        results["capital_manager"] = CapitalManager(config).run(ctx, signals, requests)
    return results


def run_phase5(
    ctx: RunContext, signals: list[dict[str, Any]],
    phase4_results: Mapping[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]],
) -> tuple[dict[str, Any] | None, dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]]:
    """Compose the strategy card and write the reports. Nothing is sent or traded."""
    config = ctx.config
    results: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    should_compose = bool(config.get("agents.enabled.strategy", True)) \
        or bool(config.get("agents.enabled.reporter", False)) \
        or bool(config.get("agents.enabled.llm_analyst", False))
    if not should_compose:
        return None, results
    from phase5.strategy import StrategyComposer

    card = StrategyComposer(config).run(ctx)
    if config.get("agents.enabled.llm_analyst", False):
        from phase6.analyst import LLMAnalyst

        results["llm_analyst"] = LLMAnalyst(config).run(ctx, signals, card)
    if config.get("agents.enabled.reporter", False):
        from phase5.reporter import Reporter

        results["reporter"] = Reporter(config).run(ctx, signals, card, phase4_results)
    return card, results


def _write_json(path: Any, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def run_once(config: Any, now: datetime | None = None, fetcher: Any | None = None) -> dict[str, Any]:
    ctx = create_context(config, now)
    active = fetcher or HttpFetcher(config)
    active.as_of_ts = ctx.as_of_ts

    approved, collector_rejected = Collector(config).run(ctx, active)
    append_prices(config, approved, ctx)

    # Phase 7 macro regime: one free keyless snapshot per run, never blocks the run.
    regime_context: dict[str, Any] | None = None
    if config.get("agents.enabled.market_regime", False) and config.get("regime.enabled", True):
        from phase7.regime import MarketRegimeAgent

        try:
            regime_context = MarketRegimeAgent(config).run(ctx, active)
        except Exception as exc:  # a broken macro source must not lose the run
            regime_context = {"status": "unavailable", "as_of_ts": ctx.as_of_ts, "reason": str(exc)[:200]}

    # Only tokens that enter Phase 2 can ever become signals, so Security runs
    # on that shortlist and spares the GoPlus free-tier rate limit.
    limit = int(config.get("runtime.max_tokens_per_run", 0) or 0)
    est_enabled = bool(config.get("discovery.established.enabled", False))
    est_limit = int(config.get("discovery.established.max_tokens_per_run", 0) or 0)
    ranked = sorted(
        (row for row in approved if row.get("universe") != "established"),
        key=lambda row: (to_number(row.get("liquidity_usd")) or 0),
        reverse=True,
    )
    universe = ranked[:limit] if limit > 0 else ranked
    if est_enabled and est_limit > 0:
        established_ranked = sorted(
            (row for row in approved if row.get("universe") == "established"),
            key=lambda row: (to_number(row.get("liquidity_usd")) or 0),
            reverse=True,
        )
        universe = universe + established_ranked[:est_limit]

    security_approved, security_rejected = SecurityAnalyzer(config).run(ctx, active, universe)
    results: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {
        "security": (security_approved, security_rejected),
    }
    results.update(run_phase2(ctx, active, universe))

    # Phase 8 wallet tracking: observe wallet buys/sells on the analysed tokens and
    # rank profitable wallets. Reuses the cached trades, never affects scores.
    wallet_result: dict[str, Any] | None = None
    if config.get("agents.enabled.wallets", False) and config.get("wallet_tracking.enabled", True):
        from phase8.wallets import WalletTracker

        try:
            wallet_result = WalletTracker(config).run(ctx, active, universe)
        except Exception as exc:  # wallet research must never lose the run
            wallet_result = {"status": "unavailable", "error": str(exc)[:200], "counts": {}}

    signals = build_signals(ctx, results)
    # Phase 7 growth-and-timing outlook: attached as an extra field, never scored.
    from phase7.forecast import ForecastEngine

    signals = ForecastEngine(config).apply(ctx, signals)
    root = config.path("storage.root")
    append_jsonl(root / "signals" / "signals.jsonl", signals)
    phase4_results = run_phase4(ctx, signals)
    card, phase5_results = run_phase5(ctx, signals, phase4_results)
    robot_payload_path: str | None = None
    if card is not None:
        from phase7.robot import write_robot_payload

        payload = write_robot_payload(config, ctx, signals, card, regime_context, wallet_result)
        robot_payload_path = str(payload)
    rule_validated, rule_ids, _ = validation_state(config)
    summary: dict[str, Any] = {
        "run_id": ctx.run_id,
        "as_of_ts": ctx.as_of_ts,
        "mode": str(config.get("telegram.mode", "RESEARCH")).upper(),
        "rule_status": "validated" if rule_validated else "experimental",
        "validated_rule_ids": rule_ids,
        "collector": {"approved": len(approved), "rejected": len(collector_rejected)},
        "signals": len(signals),
        "sources": [name for name in (config.get("sources.fallback_order", []) or [])],
    }
    for name, (agent_approved, agent_rejected) in results.items():
        summary[name] = {"approved": len(agent_approved), "rejected": len(agent_rejected)}
    for name, (agent_approved, agent_rejected) in phase4_results.items():
        summary[name] = {"approved": len(agent_approved), "rejected": len(agent_rejected)}
    if card:
        summary["strategy"] = {
            "strategy_id": card["strategy_id"],
            "strategy_hash": card["strategy_hash"],
            "status": card["status"],
        }
    for name, (agent_approved, agent_rejected) in phase5_results.items():
        summary[name] = {"approved": len(agent_approved), "rejected": len(agent_rejected)}
    if regime_context is not None:
        summary["market_regime"] = {
            "status": regime_context.get("status"),
            "risk_regime": regime_context.get("risk_regime"),
            "fear_greed": regime_context.get("fear_greed"),
            "btc_24h_change_pct": regime_context.get("btc_24h_change_pct"),
            "stablecoin_change_7d_pct": regime_context.get("stablecoin_change_7d_pct"),
        }
    if wallet_result is not None:
        counts = wallet_result.get("counts") or {}
        summary["wallets"] = {
            "status": wallet_result.get("status"),
            "wallets_seen": counts.get("wallets_seen"),
            "eligible": counts.get("eligible"),
            "top": counts.get("top"),
            "trades_new": counts.get("trades_new"),
            "trades_total": counts.get("trades_total"),
        }
    if robot_payload_path:
        summary["bot_payload"] = robot_payload_path
    _write_json(root / "runs" / ctx.run_id / "manifest.json", summary)
    _write_json(root / "state" / "last_run.json", summary)
    return summary
