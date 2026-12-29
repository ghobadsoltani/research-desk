"""Read-only access to the validated rule registry for signal labelling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def kill_switch_path(config: Any) -> Path:
    value = config.get("telegram.live_gates.kill_switch_file")
    if not value:
        return config.path("storage.root") / "state" / "kill_switch.json"
    raw = str(value).replace("\\", "/")
    if raw.startswith("/"):
        return config.resolve(raw)
    path = Path(raw)
    return path if path.is_absolute() else config.project_root / path


def load_registry(config: Any) -> dict[str, Any]:
    path = config.path("storage.root") / "state" / "rule_registry.json"
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def validation_state(config: Any) -> tuple[bool, list[str], dict[str, Any]]:
    registry = load_registry(config)
    active = (
        bool(registry.get("active"))
        and bool(registry.get("backtest_passed"))
        and not kill_switch_path(config).is_file()
    )
    rule_ids = list(registry.get("active_rule_ids") or []) if active else []
    return active, rule_ids, registry


def active_rules(config: Any) -> list[dict[str, Any]]:
    """Validated rules that are currently allowed to influence ranking."""
    active, rule_ids, registry = validation_state(config)
    if not active:
        return []
    rules = registry.get("rules") or []
    return [
        rule for rule in rules
        if isinstance(rule, dict) and rule.get("rule_id") in rule_ids
    ]
