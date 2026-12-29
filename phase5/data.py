"""Local inputs shared by Phase 5: strategy card, approval state and LIVE gates.

Nothing here reaches the network. Approval is a local operator decision stored
as a hash-bound record; it never places an order or connects a wallet.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from phase1.util import parse_ts
from phase3.rules import kill_switch_path, validation_state
from phase4.data import configured_path, load_ledger


def strategy_dir(config: Any):
    return config.path("storage.root") / "strategy"


def strategy_card_path(config: Any):
    return strategy_dir(config) / "strategy_card.json"


def strategy_markdown_path(config: Any):
    return strategy_dir(config) / "STRATEGY.md"


def approval_path(config: Any):
    return configured_path(config, "strategy.approval_file", "state/strategy_approval.json")


def report_dir(config: Any):
    return config.path("storage.root") / "reporter" / "reports"


def load_strategy_card(config: Any) -> dict[str, Any] | None:
    path = strategy_card_path(config)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("strategy_hash"):
        return None
    return payload


def load_approval(config: Any) -> dict[str, Any]:
    path = approval_path(config)
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_approval(config: Any, payload: Mapping[str, Any]) -> None:
    path = approval_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(payload), indent=2, sort_keys=True), encoding="utf-8")


def approval_status(config: Any, card: Mapping[str, Any] | None) -> dict[str, Any]:
    """An approval counts only while its hash matches the current card."""
    approval = load_approval(config)
    current = (card or {}).get("strategy_hash")
    approved_hash = approval.get("strategy_hash")
    if current and approved_hash and str(approved_hash) == str(current):
        return {
            "approved": True, "approved_hash": approved_hash,
            "approved_ts": approval.get("approved_ts"),
            "approved_by_chat": approval.get("chat_id"),
            "reason": None,
        }
    if not approved_hash:
        reason = "no_approval"
    elif not current:
        reason = "no_strategy"
    else:
        reason = "hash_mismatch"
    return {
        "approved": False, "approved_hash": approved_hash,
        "approved_ts": approval.get("approved_ts"),
        "approved_by_chat": approval.get("chat_id"),
        "reason": reason,
    }


def paper_start_ts(config: Any) -> str | None:
    """Timestamp of the first paper BUY in the ledger, if any."""
    first = None
    for row in load_ledger(config):
        if str(row.get("event")) != "BUY":
            continue
        stamp = parse_ts(row.get("as_of_ts"))
        if stamp is not None and (first is None or stamp < first):
            first = stamp
    return first.strftime("%Y-%m-%dT%H:%M:%SZ") if first else None


def paper_days(config: Any, as_of_ts: str | None = None) -> float | None:
    start = parse_ts(paper_start_ts(config))
    end = parse_ts(as_of_ts) if as_of_ts else None
    if start is None or end is None:
        return None
    return round(max(0.0, (end - start).total_seconds() / 86400.0), 2)


def live_gate_status(
    config: Any, card: Mapping[str, Any] | None, as_of_ts: str | None = None,
) -> dict[str, Any]:
    """The four documented LIVE gates. All must pass before an approval counts."""
    gates_cfg = config.get("telegram.live_gates", {}) or {}
    validated, _ids, _registry = validation_state(config)
    approval = approval_status(config, card)
    days = paper_days(config, as_of_ts)
    min_days = float(gates_cfg.get("min_paper_days", 0) or 0)
    checks = {
        "backtest_pass": (not gates_cfg.get("require_backtest_pass", True)) or validated,
        "paper_days": (min_days <= 0) or (days is not None and days >= min_days),
        "approved_strategy_hash": (not gates_cfg.get("require_approved_strategy_hash", True))
        or approval["approved"],
        "kill_switch_off": not kill_switch_path(config).is_file(),
    }
    return {
        "passed": all(checks.values()),
        "gates": checks,
        "paper_days": days,
        "min_paper_days": min_days,
        "approval": approval,
        "failed": [name for name, ok in checks.items() if not ok],
    }
