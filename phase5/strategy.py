"""Strategy Composer: one auditable strategy card built from validated evidence.

The card is deterministic. Its hash covers the decision payload and the active
rule set only, so it stays stable between runs and changes when a rule or a risk
limit changes. Nothing here chooses a number freely: every value comes from
config.yaml, the rule registry or the run snapshot.

An unvalidated card is published as ``experimental``. It is a research artifact,
never an order and never financial advice.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from phase1.schemas import STRATEGY_COLUMNS
from phase1.util import to_number
from phase3.rules import active_rules, kill_switch_path, validation_state
from phase4.data import base_row, record, write_agent_files
from phase7.forecast import target_specs

from .data import approval_status, load_strategy_card, strategy_dir, strategy_markdown_path

DISCLAIMER = "not financial advice"


def _pct_label(value: Any) -> str:
    number = to_number(value)
    if number is None:
        return "null"
    return str(int(number)) if float(number).is_integer() else str(number)


def decision_payload(config: Any) -> dict[str, Any]:
    """Everything the strategy decides, with no timestamp and no approval state."""
    risk = config.get("risk", {}) or {}
    stop = risk.get("stop", {}) or {}
    weights = config.get("agents.weights", {}) or {}
    verdict_values = config.get("agents.verdict_value", {}) or {}
    enabled = sorted(name for name in weights if config.get(f"agents.enabled.{name}", False))
    ladder = [
        {
            "fraction": to_number(step.get("fraction")),
            "target_pct": to_number(step.get("target_pct")),
        }
        for step in (risk.get("tp_ladder", []) or [])
        if isinstance(step, Mapping)
    ]
    return {
        "universe": {
            "chains": sorted(str(item) for item in (config.get("chains", []) or [])),
            "age_min_range": [
                to_number(config.get("token_age.min_min")),
                to_number(config.get("token_age.max_min")),
            ],
            "established": {
                "enabled": bool(config.get("discovery.established.enabled", False)),
                "age_days_range": [
                    to_number(config.get("discovery.established.min_age_days", 14)),
                    to_number(config.get("discovery.established.max_age_days", 1825)),
                ],
                "min_liquidity_usd": to_number(config.get("discovery.established.min_liquidity_usd")),
            },
        },
        "entry": {
            "min_score_to_signal": to_number(config.get("agents.thresholds.min_score_to_signal")),
            "max_risk_flags": to_number(config.get("agents.thresholds.max_risk_flags")),
            "veto_on_fail": sorted(str(item) for item in (config.get("agents.veto_on_fail", []) or [])),
            "weights": {name: to_number(weights.get(name)) for name in enabled},
            "verdict_value": {str(key): to_number(value) for key, value in sorted(verdict_values.items())},
        },
        "size": {
            "max_position_usd": to_number(risk.get("max_position_usd")),
            "max_liquidity_pct": to_number(risk.get("max_liquidity_pct")),
            "daily_loss_budget_usd": to_number(risk.get("daily_loss_budget_usd")),
            "min_signal_score": to_number(risk.get("min_signal_score")),
        },
        "exit": {
            "initial_stop_pct": to_number(stop.get("initial_stop_pct")),
            "never_lower_stop": stop.get("never_lower", True) is not False,
            "trailing_trigger_pct": to_number(stop.get("trailing_trigger_pct")),
            "trailing_stop_pct": to_number(stop.get("trailing_stop_pct")),
            "tp_ladder": ladder,
            "exit_actions": [str(item) for item in (risk.get("exit_actions", []) or [])],
            "emergency_flags": sorted(str(item) for item in (risk.get("emergency_flags", []) or [])),
            "drawdown_exit_pct": to_number(risk.get("drawdown_exit_pct")),
            "exit_thresholds": {
                str(key): to_number(value)
                for key, value in sorted((risk.get("exit_thresholds", {}) or {}).items())
            },
        },
        "forecast": {
            "method": "empirical_reference_cases_v1",
            "enabled": bool(config.get("forecast.enabled", True)),
            "reference_universe": str(config.get("forecast.reference_universe", "watched") or "watched"),
            "peak_window": str(config.get("forecast.peak_window", "7d") or "7d"),
            "lookback_days": to_number(config.get("forecast.lookback_days", 45)),
            "min_cases": to_number(config.get("forecast.min_cases", 10)),
            "calibration_min_cases": to_number(config.get("forecast.calibration_min_cases", 30)),
            "targets": [
                {"pct": to_number(spec["pct"]), "window": spec["window"]}
                for spec in target_specs(config)
            ],
            "exit_deadline_percentile": 0.75,
            "experimental": True,
        },
        "guards": {
            "kill_switch": kill_switch_path(config).is_file(),
            "btc_risk_off_pct": to_number(config.get("agents.technical.btc_risk_off_pct")),
        },
    }


def rule_signature(config: Any) -> list[dict[str, Any]]:
    """The active, validated rules in a stable order."""
    signature = []
    for rule in sorted(active_rules(config), key=lambda item: str(item.get("rule_id"))):
        signature.append({
            "rule_id": str(rule.get("rule_id")),
            "feature": str(rule.get("feature")),
            "operator": str(rule.get("operator")),
            "threshold": to_number(rule.get("threshold")),
            "window": rule.get("window"),
            "support": to_number(rule.get("support")),
            "winner_rate": to_number(rule.get("winner_rate")),
            "control_rate": to_number(rule.get("control_rate")),
        })
    return signature


def strategy_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validated_stats(config: Any, registry: Mapping[str, Any], validated: bool = True) -> dict[str, Any]:
    """Trade-weighted test-slice statistics of the validated rules."""
    rules = [
        rule for rule in (registry.get("rules") or [])
        if isinstance(rule, Mapping)
        and rule.get("status") == "validated"
        and isinstance(rule.get("test"), Mapping)
    ] if validated else []
    trades = sum(int(rule["test"].get("trades") or 0) for rule in rules)
    base = {
        "rules": [str(rule.get("rule_id")) for rule in rules],
        "source": "state/rule_registry.json",
        "split": "test",
    }
    if not rules or trades <= 0:
        return {**base, "trades": None, "net_return_pct": None, "win_rate_pct": None,
                "reason": "no_validated_rules" if not rules else "no_test_trades"}
    net = sum(
        (to_number(rule["test"].get("net_return_pct")) or 0.0)
        * int(rule["test"].get("trades") or 0) for rule in rules
    ) / trades
    win = sum(
        (to_number(rule["test"].get("win_rate_pct")) or 0.0)
        * int(rule["test"].get("trades") or 0) for rule in rules
    ) / trades
    return {**base, "trades": trades, "net_return_pct": round(net, 4),
            "win_rate_pct": round(win, 4), "reason": None}


def _summary_lines(card: Mapping[str, Any]) -> list[str]:
    entry = card["entry"]
    size = card["size"]
    exit_rules = card["exit"]
    universe = card["universe"]
    low, high = universe["age_min_range"]
    established = universe.get("established") or {}
    lines = [
        f"Universe: {', '.join(universe['chains'])}; new-token age {low} to {high} minutes; "
        + (
            f"established coins {established['age_days_range'][0]} to {established['age_days_range'][1]} days "
            f"from trending pools with at least {established['min_liquidity_usd']} USD liquidity."
            if established.get("enabled") else "established-coin universe disabled."
        ),
        f"Entry: score at least {entry['min_score_to_signal']}; "
        f"a fail from {', '.join(entry['veto_on_fail'])} blocks it.",
        f"Size: at most {size['max_position_usd']} USD and {size['max_liquidity_pct']}% of liquidity; "
        f"daily loss budget {size['daily_loss_budget_usd']} USD.",
        f"Exit: stop {exit_rules['initial_stop_pct']}% that only rises, "
        f"TP ladder {[step['target_pct'] for step in exit_rules['tp_ladder']]}%, "
        f"trailing {exit_rules['trailing_trigger_pct']}/{exit_rules['trailing_stop_pct']}%.",
    ]
    forecast = card.get("forecast") or {}
    targets = forecast.get("targets") or []
    if targets:
        target_text = ", ".join(f"+{step.get('pct')}% in {step.get('window')}" for step in targets)
        lines.append(
            f"Forecast (experimental base rates, not a promise): probability and median time to reach "
            f"{target_text}; time-to-peak measured inside the {forecast.get('peak_window')} window; "
            f"needs at least {forecast.get('min_cases')} completed reference cases."
        )
    if card["status"] == "experimental":
        lines.append("Rule status: experimental. No validated rule is active yet, so this is a research draft.")
    return lines


def render_markdown(card: Mapping[str, Any]) -> str:
    entry = card["entry"]
    size = card["size"]
    exit_rules = card["exit"]
    stats = card["stats"]
    approval = card["approval"]
    low, high = card["universe"]["age_min_range"]
    ladder = ", ".join(f"{step['target_pct']}% for {step['fraction']}" for step in exit_rules["tp_ladder"])
    rules = entry["active_rules"]
    rules_text = "\n".join(
        f"- `{rule['rule_id']}`: {rule['feature']} {rule['operator']} {rule['threshold']} ({rule['window']})"
        for rule in rules
    ) or "- none yet"
    lines = [
        f"# Strategy {card['strategy_id']}",
        "",
        f"- Hash: `{card['strategy_hash']}`",
        f"- Version: {card['version']}",
        f"- Status: **{card['status']}**",
        f"- Composed at: {card['composed_ts']} (UTC)",
        f"- Mode: {card['mode']}",
        "",
        "## Universe",
        f"- Chains: {', '.join(card['universe']['chains'])}",
        f"- Token age (new universe): {low} to {high} minutes",
        "- Established universe: "
        + (
            f"enabled, {card['universe']['established']['age_days_range'][0]} to "
            f"{card['universe']['established']['age_days_range'][1]} days from GeckoTerminal trending pools, "
            f"minimum liquidity {card['universe']['established']['min_liquidity_usd']} USD"
            if (card["universe"].get("established") or {}).get("enabled") else "disabled"
        ),
        "",
        "## Entry",
        f"- Minimum score: {entry['min_score_to_signal']}",
        f"- Veto on fail: {', '.join(entry['veto_on_fail'])}",
        f"- Maximum risk flags: {entry['max_risk_flags']}",
        "- Active validated rules:",
        rules_text,
        "",
        "## Size",
        f"- Max position: {size['max_position_usd']} USD",
        f"- Max share of liquidity: {size['max_liquidity_pct']}%",
        f"- Daily loss budget: {size['daily_loss_budget_usd']} USD",
        f"- Minimum signal score for a plan: {size['min_signal_score']}",
        "",
        "## Exit",
        f"- Initial stop: {exit_rules['initial_stop_pct']}%",
        f"- Stop never lowers: {exit_rules['never_lower_stop']}",
        f"- TP ladder: {ladder or 'none'}",
        f"- Trailing: trigger {exit_rules['trailing_trigger_pct']}%, stop {exit_rules['trailing_stop_pct']}%",
        f"- Emergency flags: {', '.join(exit_rules['emergency_flags']) or 'none'}",
        f"- Exit actions: {', '.join(exit_rules['exit_actions']) or 'none'}",
        "",
        "## Forecast policy (experimental)",
        f"- Method: {card.get('forecast', {}).get('method')} (base rates; not calibrated yet)",
        "- Targets: " + (
            ", ".join(
                f"+{_pct_label(step.get('pct'))}% within {step.get('window')} (probability and median hours to first hit)"
                for step in (card.get("forecast", {}).get("targets") or [])
            ) or "none"
        ),
        f"- Peak window: {card.get('forecast', {}).get('peak_window')}; "
        f"reference cases: {card.get('forecast', {}).get('reference_universe')}, "
        f"lookback {card.get('forecast', {}).get('lookback_days')} days, "
        f"minimum cases {card.get('forecast', {}).get('min_cases')}",
        f"- Exit deadline: {card.get('forecast', {}).get('exit_deadline_percentile')} percentile of "
        f"historical time to peak inside the peak window",
        "",
        "## Backtest evidence",
        f"- Trades on the test slice: {stats['trades']}",
        f"- Net return after costs: {stats['net_return_pct']}%",
        f"- Win rate: {stats['win_rate_pct']}%",
        f"- Source: {stats['source']} ({stats['split']})",
        f"- Missing value reason: {stats['reason'] or 'none'}",
        "",
        "## Approval",
        f"- Approved: {approval['approved']}",
        f"- Approved hash: {approval['approved_hash']}",
        f"- Approved at: {approval['approved_ts']}",
        f"- Approval note: {approval['reason'] or 'hash matches the current card'}",
        "",
        f"_{DISCLAIMER}. Research only: no order, wallet or exchange key is used._",
    ]
    return "\n".join(lines) + "\n"


class StrategyComposer:
    name = "strategy"
    COLUMNS = STRATEGY_COLUMNS

    def __init__(self, config: Any):
        self.config = config

    def compose(self, ctx: Any) -> dict[str, Any]:
        payload = {
            "decision": decision_payload(self.config),
            "rules": rule_signature(self.config),
        }
        digest = strategy_hash(payload)
        existing = load_strategy_card(self.config)
        if existing and existing.get("strategy_hash") == digest:
            version = int(existing.get("version") or 1)
        else:
            version = int((existing or {}).get("version") or 0) + 1
        validated, rule_ids, registry = validation_state(self.config)
        stats = validated_stats(self.config, registry, validated)
        status = "validated" if validated else "experimental"
        card: dict[str, Any] = {
            "strategy_id": f"strat-v{version}-{digest.split(':', 1)[1][:12]}",
            "version": version,
            "strategy_hash": digest,
            "composed_ts": ctx.as_of_ts,
            "status": status,
            "rule_status": status,
            "mode": str(self.config.get("telegram.mode", "RESEARCH")).upper(),
            "universe": payload["decision"]["universe"],
            "entry": {
                **payload["decision"]["entry"],
                "active_rules": payload["rules"],
                "validated_rule_ids": list(rule_ids),
                "experimental_notes": [] if validated else [
                    "No rule passed the time-split backtest, so entry weights stay experimental."
                ],
            },
            "size": payload["decision"]["size"],
            "exit": payload["decision"]["exit"],
            "forecast": payload["decision"]["forecast"],
            "guards": payload["decision"]["guards"],
            "stats": stats,
            "provenance": {
                "registry_run_id": registry.get("run_id"),
                "registry_generated_ts": registry.get("generated_ts"),
                "source": "state/rule_registry.json and config.yaml",
                "as_of_ts": ctx.as_of_ts,
            },
            "disclaimer": DISCLAIMER,
        }
        card["summary"] = _summary_lines(card)
        card["approval"] = approval_status(self.config, card)
        return card

    def run(self, ctx: Any) -> dict[str, Any]:
        """Write the card, the readable strategy document and the agent files."""
        card = self.compose(ctx)
        directory = strategy_dir(self.config)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "strategy_card.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8",
        )
        strategy_markdown_path(self.config).write_text(render_markdown(card), encoding="utf-8")

        records = [
            record(ctx, self.name, card["strategy_id"], "strategy_hash", card["strategy_hash"],
                   "config", ctx.as_of_ts),
            record(ctx, self.name, card["strategy_id"], "strategy_status", card["status"],
                   "rule_registry", ctx.as_of_ts),
            record(ctx, self.name, card["strategy_id"], "validated_rule_count",
                   len(card["entry"]["active_rules"]), "rule_registry", ctx.as_of_ts),
            record(ctx, self.name, card["strategy_id"], "backtest_trades", card["stats"]["trades"],
                   card["stats"]["source"], ctx.as_of_ts, card["stats"]["reason"]),
            record(ctx, self.name, card["strategy_id"], "backtest_net_return_pct",
                   card["stats"]["net_return_pct"], card["stats"]["source"], ctx.as_of_ts,
                   card["stats"]["reason"]),
            record(ctx, self.name, card["strategy_id"], "backtest_win_rate_pct",
                   card["stats"]["win_rate_pct"], card["stats"]["source"], ctx.as_of_ts,
                   card["stats"]["reason"]),
            record(ctx, self.name, card["strategy_id"], "approval_approved",
                   card["approval"]["approved"], "state/strategy_approval.json", ctx.as_of_ts,
                   card["approval"]["reason"]),
        ]
        row = {
            **base_row(ctx, card["strategy_id"]),
            "source": "config",
            "observed_ts": ctx.as_of_ts,
            "strategy_id": card["strategy_id"],
            "strategy_hash": card["strategy_hash"],
            "strategy_version": card["version"],
            "strategy_status": card["status"],
            "universe": json.dumps(card["universe"], sort_keys=True),
            "entry_rules": json.dumps(card["entry"], sort_keys=True),
            "min_score": card["entry"]["min_score_to_signal"],
            "size_rules": json.dumps(card["size"], sort_keys=True),
            "exit_rules": json.dumps(card["exit"], sort_keys=True),
            "guards": json.dumps(card["guards"], sort_keys=True),
            "backtest_trades": card["stats"]["trades"],
            "backtest_net_return_pct": card["stats"]["net_return_pct"],
            "backtest_win_rate_pct": card["stats"]["win_rate_pct"],
            "approval_state": "approved" if card["approval"]["approved"] else "not_approved",
            "strategy_verdict": card["status"],
            "reasons": json.dumps(card["summary"], ensure_ascii=False),
        }
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        if card["status"] == "validated":
            approved.append(row)
        else:
            rejected.append({
                **row,
                "reason_code": "EXPERIMENTAL_RULES",
                "reason_detail": "no validated rule yet; the card is published as a research draft",
            })
        write_agent_files(directory, self.COLUMNS, approved, rejected, records)
        return card
