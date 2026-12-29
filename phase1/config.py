"""Config and environment loading. Secrets are read from the environment only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULT: dict[str, Any] = {
    "runtime": {"as_of_lag_min": 1, "schedule_cron": "*/5 * * * *"},
    "chains": ["solana", "base", "bsc"],
    "token_age": {"min_min": 10, "max_min": 20160},
    "sources": {},
    "agents": {
        "enabled": {}, "weights": {}, "verdict_value": {},
        "thresholds": {"min_score_to_signal": 50},
        "security": {
            "max_top10_pct": 60, "max_deployer_pct": 10,
            "max_buy_tax_pct": 10, "max_sell_tax_pct": 10, "min_lp_lock_days": 7,
        },
    },
    "miner": {}, "backtest": {}, "risk": {},
    "telegram": {"mode": "RESEARCH", "allowed_chat_ids": []},
    "storage": {"root": "/data"},
    "logging": {},
}


class ConfigError(ValueError):
    """Raised when configuration is missing or contradictory."""


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_dotenv(path: Path) -> None:
    """Tiny .env reader. Existing environment variables always win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


class Config:
    def __init__(self, data: dict[str, Any], project_root: Path):
        self.data = data
        self.project_root = Path(project_root)

    @classmethod
    def load(cls, path: Path | None = None, project_root: Path | None = None) -> "Config":
        root = Path(project_root) if project_root else Path(__file__).resolve().parents[1]
        override = os.environ.get("RESEARCH_DESK_CONFIG", "").strip()
        if path:
            config_path = Path(path)
        elif override:
            config_path = Path(override)
        else:
            config_path = root / "config.yaml"
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigError("config.yaml must be a mapping")
        load_dotenv(root / ".env")
        config = cls(deep_merge(DEFAULT, raw), root)
        config.validate()
        return config

    def validate(self) -> None:
        mode = str(self.get("telegram.mode", "RESEARCH")).upper()
        if mode not in {"RESEARCH", "PAPER", "LIVE"}:
            raise ConfigError(f"unknown telegram mode: {mode}")
        ids = self.get("telegram.allowed_chat_ids", [])
        if not isinstance(ids, list) or any(not isinstance(item, int) for item in ids):
            raise ConfigError("telegram.allowed_chat_ids must be a list of integers")
        low = float(self.get("token_age.min_min", 10))
        high = float(self.get("token_age.max_min", 20160))
        if low < 0 or high <= low:
            raise ConfigError("token_age range is invalid")

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def env(self, name: str, default: str = "") -> str:
        return os.environ.get(name, default)

    def resolve(self, value: str | Path) -> Path:
        """A leading '/' in config paths means 'relative to the project root'."""
        raw = str(value).replace("\\", "/")
        if raw.startswith("/"):
            raw = raw.lstrip("/")
        path = Path(raw)
        return path if path.is_absolute() else self.project_root / path

    def path(self, dotted: str) -> Path:
        return self.resolve(str(self.get(dotted)))
