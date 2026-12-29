"""Telegram layer: allowlisted chats, modes, reports and the full command set.

No order is ever placed here. The bot token stays in the environment and is
never logged or written to a shared file. Buy and sell commands only touch the
paper ledger, and only when the configured mode is PAPER or LIVE. In LIVE they
additionally require every configured gate to pass.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

from .util import to_number

PHASE1_COMMANDS = {"/status", "/files", "/signals", "/why", "/risk", "/pause"}
LATER_COMMANDS: set[str] = set()
ALL_COMMANDS = {
    "/status", "/report", "/files", "/strategy", "/approve_strategy", "/pause",
    "/signals", "/buy", "/positions", "/sold", "/pnl", "/why", "/risk",
}


class TelegramAPI:
    def __init__(self, config: Any):
        self.token = config.env("TELEGRAM_BOT_TOKEN")
        self.base = f"https://api.telegram.org/bot{self.token}" if self.token else ""

    @property
    def available(self) -> bool:
        return bool(self.token)

    def _call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base}/{method}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def get_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": 5, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        payload = self._call("getUpdates", params)
        return payload.get("result", []) if payload.get("ok") else []

    def send_message(self, chat_id: int, text: str) -> bool:
        payload = self._call("sendMessage", {"chat_id": chat_id, "text": text[:4000]})
        return bool(payload.get("ok"))


class TelegramBot:
    def __init__(self, config: Any):
        self.config = config
        self.allowed = {int(item) for item in config.get("telegram.allowed_chat_ids", []) or []}
        root = config.path("storage.root")
        self.state_path = root / "state" / "telegram.json"
        self.last_run_path = root / "state" / "last_run.json"
        self.signals_path = root / "signals" / "signals.jsonl"
        self.offset: int | None = None

    def _state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {"paused": False}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"paused": False}
        except (json.JSONDecodeError, OSError):
            return {"paused": False}

    def _save_state(self, state: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")

    def _ctx(self) -> Any:
        from .runner import create_context

        return create_context(self.config)

    def _mode(self) -> str:
        return str(self.config.get("telegram.mode", "RESEARCH")).upper()

    def handle_update(self, update: dict[str, Any]) -> list[tuple[int, str]]:
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not isinstance(chat_id, int) or chat_id not in self.allowed:
            return []
        text = str(message.get("text") or "").strip()
        if not text:
            return []
        parts = text.split()
        command = parts[0].split("@", 1)[0].lower()
        reply = self.reply(command, parts[1:], chat_id)
        return [(chat_id, reply)] if reply else []

    def reply(self, command: str, args: list[str], chat_id: int | None = None) -> str:
        state = self._state()
        mode = self._mode()
        if command == "/pause":
            state["paused"] = not state.get("paused", False)
            self._save_state(state)
            return "Alerts paused." if state["paused"] else "Alerts resumed."
        if state.get("paused") and command not in {"/status", "/pause"}:
            return "Alerts are paused. Use /pause to resume."
        if command == "/status":
            return self._status(mode, state)
        if command == "/files":
            return self._files()
        if command == "/signals":
            return self._signals()
        if command == "/why":
            return self._why(args)
        if command == "/risk":
            return self._risk()
        if command == "/strategy":
            return self._strategy()
        if command == "/report":
            return self._report(args)
        if command == "/approve_strategy":
            return self._approve_strategy(args, chat_id, mode)
        if command == "/buy":
            return self._buy(args, mode)
        if command == "/positions":
            return self._positions()
        if command == "/sold":
            return self._sold(args, mode)
        if command == "/pnl":
            return self._pnl()
        return (
            "Unknown command. Try /status, /report, /files, /strategy, /approve_strategy, "
            "/signals, /buy, /positions, /sold, /pnl, /why, /risk or /pause."
        )

    def _status(self, mode: str, state: dict[str, Any]) -> str:
        from phase5.data import live_gate_status, load_strategy_card

        last: dict[str, Any] = {}
        if self.last_run_path.is_file():
            try:
                last = json.loads(self.last_run_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                last = {}
        card = load_strategy_card(self.config)
        gates = live_gate_status(self.config, card, last.get("as_of_ts"))
        strategy = last.get("strategy") or {}
        return (
            f"Mode: {mode}. Alerts paused: {bool(state.get('paused'))}. "
            f"Last run: {last.get('run_id', 'none')} at {last.get('as_of_ts', 'unknown')}. "
            f"Collector approved/rejected: {last.get('collector', {}).get('approved', 0)}/"
            f"{last.get('collector', {}).get('rejected', 0)}. "
            f"Security approved/rejected: {last.get('security', {}).get('approved', 0)}/"
            f"{last.get('security', {}).get('rejected', 0)}. "
            f"Strategy: {strategy.get('strategy_id', 'none')} ({strategy.get('status', 'none')}). "
            f"Approved: {gates['approval']['approved']}. "
            f"LIVE gates passed: {gates['passed']}"
            f"{'' if gates['passed'] else ' (failed: ' + ', '.join(gates['failed']) + ')'}. "
            f"Not financial advice."
        )

    def _files(self) -> str:
        root = self.config.path("storage.root")
        names = sorted(item.name for item in root.iterdir() if item.is_dir()) if root.is_dir() else []
        return "Data folders: " + (", ".join(names) if names else "none yet")

    def _signals(self) -> str:
        if not self.signals_path.is_file():
            return "No signals yet."
        lines = [line for line in self.signals_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            return "No signals yet."
        latest = json.loads(lines[-1])
        return f"{len(lines)} signal(s). Latest: {latest.get('token_id')} score {latest.get('score')}. Not financial advice."

    def _why(self, args: list[str]) -> str:
        if not args or not self.signals_path.is_file():
            return "Usage: /why <token>"
        needle = args[0].lower()
        for line in reversed(self.signals_path.read_text(encoding="utf-8").splitlines()):
            if not line.strip():
                continue
            signal = json.loads(line)
            if needle in str(signal.get("token_id", "")).lower():
                reasons = signal.get("reasons") or ["none recorded"]
                risks = signal.get("risks") or ["none recorded"]
                return f"{signal['token_id']} score {signal['score']}. Reasons: {'; '.join(reasons)}. Risks: {'; '.join(risks)}. Not financial advice."
        return "No signal found for that token."

    def _risk(self) -> str:
        risk = self.config.get("risk", {}) or {}
        stop = risk.get("stop", {}) or {}
        return (
            f"Max position: {risk.get('max_position_usd')} USD. "
            f"Max share of liquidity: {risk.get('max_liquidity_pct')}%. "
            f"Daily loss budget: {risk.get('daily_loss_budget_usd')} USD. "
            f"Stops never lower: {bool(stop.get('never_lower'))}. "
            f"Not financial advice."
        )

    def _strategy(self) -> str:
        from phase5.data import approval_status, load_strategy_card

        card = load_strategy_card(self.config)
        if not card:
            return "No strategy card yet. Run: python -m phase1.cli strategy"
        entry = card.get("entry") or {}
        size = card.get("size") or {}
        exit_rules = card.get("exit") or {}
        approval = approval_status(self.config, card)
        rules = entry.get("active_rules") or []
        ladder = [step.get("target_pct") for step in exit_rules.get("tp_ladder") or []]
        lines = [
            f"Strategy {card.get('strategy_id')} v{card.get('version')} | status {card.get('status')}",
            f"Hash: {card.get('strategy_hash')}",
            f"Entry: score >= {entry.get('min_score_to_signal')}; veto on fail: "
            f"{', '.join(entry.get('veto_on_fail') or []) or 'none'}",
            f"Validated rules: {', '.join(str(rule.get('rule_id')) for rule in rules) or 'none'}",
            f"Size: max {size.get('max_position_usd')} USD, {size.get('max_liquidity_pct')}% of liquidity, "
            f"daily loss budget {size.get('daily_loss_budget_usd')} USD",
            f"Exit: stop {exit_rules.get('initial_stop_pct')}% (never lowers), TP ladder {ladder}%, "
            f"trailing {exit_rules.get('trailing_trigger_pct')}/{exit_rules.get('trailing_stop_pct')}%",
            f"Approved: {approval['approved']} ({approval['reason'] or 'hash matches'})",
            f"Approve with: /approve_strategy {card.get('strategy_hash')}",
            "Not financial advice.",
        ]
        return "\n".join(lines)

    def _report(self, args: list[str]) -> str:
        from phase5.reporter import Reporter, supported_languages

        languages = supported_languages(self.config)
        language = args[0].lower() if args else str(self.config.get("telegram.language_default", "en")).lower()
        if language not in languages:
            return f"Unsupported report language: {language}. Available: {', '.join(languages)}"
        return Reporter(self.config).digest(language)

    def _approve_strategy(self, args: list[str], chat_id: int | None, mode: str) -> str:
        from phase5.data import live_gate_status, load_strategy_card, save_approval

        card = load_strategy_card(self.config)
        if not card:
            return "No strategy card yet. Nothing to approve."
        if not args:
            return f"Usage: /approve_strategy <hash>. Current hash: {card.get('strategy_hash')}"
        if args[0] != card.get("strategy_hash"):
            return "HASH_MISMATCH: the hash does not match the current strategy card. Nothing approved."
        ctx = self._ctx()
        gates = live_gate_status(self.config, card, ctx.as_of_ts)
        # The hash gate is satisfied by this very request: the caller supplied the current hash.
        failed = [name for name in gates["failed"] if name != "approved_strategy_hash"]
        if failed:
            detail = ", ".join(f"{name}=false" for name in failed)
            return (
                f"Approval blocked by LIVE gates: {detail}. "
                f"Paper days: {gates['paper_days']} of {gates['min_paper_days']}. Nothing approved."
            )
        save_approval(self.config, {
            "strategy_hash": card.get("strategy_hash"),
            "strategy_id": card.get("strategy_id"),
            "approved_ts": ctx.as_of_ts,
            "chat_id": chat_id,
            "mode": mode,
        })
        return (
            f"Strategy {card.get('strategy_id')} approved for hash {card.get('strategy_hash')}. "
            f"Mode stays {mode}. No order is ever sent. Not financial advice."
        )

    def _live_block_reason(self, ctx: Any) -> str | None:
        from phase5.data import live_gate_status, load_strategy_card

        card = load_strategy_card(self.config)
        gates = live_gate_status(self.config, card, ctx.as_of_ts)
        if gates["passed"]:
            return None
        return f"LIVE blocked by gates: {', '.join(gates['failed'])}. Nothing recorded."

    def _buy(self, args: list[str], mode: str) -> str:
        if mode == "RESEARCH":
            return (
                "Mode is RESEARCH: buy plans are disabled. Set telegram.mode to PAPER "
                "in config.yaml first. Nothing traded."
            )
        if len(args) < 2:
            return "Usage: /buy <token_id> <amount_usd>"
        token = args[0]
        amount = to_number(args[1])
        if amount is None or amount <= 0:
            return "INVALID_AMOUNT: amount must be a positive number of USD."
        from phase4.capital import CapitalManager
        from phase4.data import latest_signal, load_ledger

        ctx = self._ctx()
        if mode == "LIVE":
            blocked = self._live_block_reason(ctx)
            if blocked:
                return blocked
        manager = CapitalManager(self.config)
        signal = latest_signal(self.config, token, ctx.as_of_ts)
        result = manager.plan(
            ctx, {"token_id": token, "amount_usd": amount, "as_of_ts": ctx.as_of_ts},
            signal, load_ledger(self.config),
        )
        if not result["ok"]:
            return f"Buy rejected ({result['code']}): {'; '.join(result['reasons'])}. Nothing recorded."
        row = manager.record_buy(ctx, result)
        try:
            ladder = [step.get("price_usd") for step in json.loads(row.get("tp_ladder") or "[]")]
        except (TypeError, json.JSONDecodeError):
            ladder = []
        return (
            f"Paper BUY recorded for {token}: {row['amount_usd']} USD at reference "
            f"{row['price_usd']}, stop {row['stop_price_usd']}, TP prices {ladder}. "
            f"This is a paper ledger entry, not an order. Not financial advice."
        )

    def _positions(self) -> str:
        from phase4.data import load_ledger, positions_from_ledger

        positions = positions_from_ledger(load_ledger(self.config))
        if not positions:
            return "No open paper positions."
        lines = [f"{len(positions)} open paper position(s):"]
        for token, item in positions.items():
            lines.append(
                f"- {token}: quantity {round(item['qty'], 6)}, entry "
                f"{round(item['entry_price_usd'] or 0, 8)} USD, stop {item['stop_price_usd']} USD"
            )
        lines.append("Paper ledger only. Not financial advice.")
        return "\n".join(lines)

    def _sold(self, args: list[str], mode: str) -> str:
        if mode == "RESEARCH":
            return (
                "Mode is RESEARCH: paper sells are disabled. Set telegram.mode to PAPER "
                "in config.yaml first. Nothing traded."
            )
        if len(args) < 2:
            return "Usage: /sold <token_id> <price_usd> [fraction 0-1]"
        price = to_number(args[1])
        fraction = to_number(args[2]) if len(args) > 2 else 1.0
        ctx = self._ctx()
        if mode == "LIVE":
            blocked = self._live_block_reason(ctx)
            if blocked:
                return blocked
        from phase4.capital import CapitalManager

        result = CapitalManager(self.config).record_sell(
            ctx, args[0], price, 1.0 if fraction is None else fraction,
            source="telegram", observed_ts=ctx.as_of_ts,
        )
        if not result.get("ok"):
            return f"Sell rejected ({result.get('code')}): {'; '.join(result.get('reasons') or [])}."
        return (
            f"Paper SELL recorded for {args[0]}: realized PnL {result['realized_pnl_usd']} USD "
            f"after costs. Not an order. Not financial advice."
        )

    def _pnl(self) -> str:
        from phase4.capital import pnl_summary

        summary = pnl_summary(self.config)
        return (
            f"Realized PnL: {summary['realized_pnl_usd']} USD. Closed trades: "
            f"{summary['closed_trades']}. Open positions: {summary['open_positions']}. "
            f"Open exposure: {summary['open_exposure_usd']} USD. "
            "Paper ledger only. Not financial advice."
        )


def poll_once(bot: TelegramBot, api: TelegramAPI) -> int:
    """One polling pass. Returns the number of replies sent."""
    if not api.available:
        return 0
    updates = api.get_updates(bot.offset)
    sent = 0
    for update in updates:
        bot.offset = max(bot.offset or 0, int(update.get("update_id", 0)) + 1)
        for chat_id, text in bot.handle_update(update):
            if api.send_message(chat_id, text):
                sent += 1
    return sent
