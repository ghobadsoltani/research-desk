"""Command line entry points for the research pipeline."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .config import Config
from .runner import run_once
from .telegram import TelegramAPI, TelegramBot, poll_once


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crypto-manager", description="Phases 1-6 research pipeline")
    parser.add_argument("--config", type=Path, default=None, help="path to config.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run-once", help="collect, check security and write signals")
    poll = sub.add_parser("telegram-poll", help="one polling pass for allowlisted chats")
    poll.add_argument("--continuous", action="store_true", help="keep polling until interrupted")
    sub.add_parser("status", help="print the last run summary")
    sub.add_parser("mine", help="mine threshold rules from accumulated history")
    sub.add_parser("backtest", help="time-split validation of mined rules after costs")
    sub.add_parser("rules", help="print the current rule registry")
    sub.add_parser("exits", help="write an exit plan per open paper position")
    sub.add_parser("plan", help="write capital plans for operator buy intents")
    buy = sub.add_parser("buy", help="record a paper buy intent and its plan, never an order")
    buy.add_argument("token", help="token_id, for example solana:AbCd")
    buy.add_argument("amount", type=float, help="requested amount in USD")
    sold = sub.add_parser("sold", help="record a paper sell and its realized PnL")
    sold.add_argument("token", help="token_id")
    sold.add_argument("price", type=float, help="exit price in USD")
    sold.add_argument("fraction", type=float, nargs="?", default=1.0, help="share sold, 0-1")
    sub.add_parser("positions", help="print open paper positions from the ledger")
    sub.add_parser("pnl", help="print realized PnL and open exposure")
    sub.add_parser("strategy", help="compose the strategy card, hash and readable strategy document")
    sub.add_parser("report", help="write the latest research report in every configured language")
    wallets = sub.add_parser("wallets", help="print the experimental profitable-wallet leaderboard")
    wallets.add_argument("--top", type=int, default=20, help="how many ranked wallets to print")

    args = parser.parse_args(argv)
    config = Config.load(args.config)

    if args.command == "run-once":
        print(json.dumps(run_once(config), indent=2, sort_keys=True))
        return 0
    if args.command == "status":
        path = config.path("storage.root") / "state" / "last_run.json"
        if path.is_file():
            print(json.dumps(json.loads(path.read_text(encoding="utf-8")), indent=2, sort_keys=True))
        else:
            print("No run yet.")
        return 0
    if args.command in {"mine", "backtest", "rules"}:
        from phase1.runner import create_context
        from phase3.rules import load_registry

        ctx = create_context(config)
        if args.command == "mine":
            from phase3.miner import PatternMiner

            print(json.dumps(PatternMiner(config).run(ctx), indent=2, sort_keys=True))
        elif args.command == "backtest":
            from phase3.backtest import Backtest

            print(json.dumps(Backtest(config).run(ctx), indent=2, sort_keys=True))
        else:
            registry = load_registry(config)
            print(json.dumps(registry or {"status": "no registry yet"}, indent=2, sort_keys=True))
        return 0
    if args.command in {"exits", "plan", "buy", "sold", "positions", "pnl"}:
        return _phase4_command(config, args)
    if args.command in {"strategy", "report"}:
        return _phase5_command(config, args)
    if args.command == "wallets":
        from phase8.wallets import load_leaderboard

        summary = load_leaderboard(config)
        if not summary:
            print("No wallet tracking data yet. Run: python -m phase1.cli run-once")
            return 0
        top = list(summary.get("top_wallets") or [])[: max(1, int(args.top))]
        payload = {
            "as_of_ts": summary.get("as_of_ts"),
            "method": summary.get("method"),
            "experimental": True,
            "note": summary.get("note"),
            "counts": summary.get("counts") or {},
            "top_wallets": top,
            "recent_activity": (summary.get("recent_activity") or [])[:10],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if args.command == "telegram-poll":
        bot = TelegramBot(config)
        api = TelegramAPI(config)
        if not api.available:
            print("TELEGRAM_BOT_TOKEN is not set; polling skipped.")
            return 0
        while True:
            sent = poll_once(bot, api)
            if not args.continuous:
                print(f"Replies sent: {sent}")
                return 0
    return 1


def _phase4_command(config: Config, args: argparse.Namespace) -> int:
    from phase1.runner import create_context
    from phase4.capital import CapitalManager, pnl_summary
    from phase4.data import (
        latest_signal, load_buy_requests, load_ledger, load_signals, positions_from_ledger,
    )
    from phase4.exit import ExitStrategist

    ctx = create_context(config)
    manager = CapitalManager(config)
    if args.command == "exits":
        approved, rejected = ExitStrategist(config).run(ctx)
        print(json.dumps({"approved": len(approved), "rejected": len(rejected)}, indent=2))
        return 0
    if args.command == "plan":
        approved, rejected = manager.run(
            ctx, load_signals(config), load_buy_requests(config, ctx.as_of_ts),
        )
        print(json.dumps({"approved": len(approved), "rejected": len(rejected)}, indent=2))
        return 0
    if args.command == "positions":
        print(json.dumps(positions_from_ledger(load_ledger(config)), indent=2, sort_keys=True))
        return 0
    if args.command == "pnl":
        print(json.dumps(pnl_summary(config), indent=2, sort_keys=True))
        return 0
    if args.command == "buy":
        signal = latest_signal(config, args.token, ctx.as_of_ts)
        result = manager.plan(
            ctx, {"token_id": args.token, "amount_usd": args.amount, "as_of_ts": ctx.as_of_ts},
            signal, load_ledger(config),
        )
        if not result["ok"]:
            print(json.dumps({"ok": False, "code": result["code"], "reasons": result["reasons"]}, indent=2))
            return 1
        print(json.dumps(manager.record_buy(ctx, result), indent=2, sort_keys=True))
        return 0
    if args.command == "sold":
        result = manager.record_sell(
            ctx, args.token, args.price, args.fraction,
            source="operator", observed_ts=ctx.as_of_ts,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("ok") else 1
    return 1


def _phase5_command(config: Config, args: argparse.Namespace) -> int:
    from phase1.runner import create_context
    from phase3.history import load_signals
    from phase5.data import load_strategy_card
    from phase5.reporter import Reporter
    from phase5.strategy import StrategyComposer

    ctx = create_context(config)
    composer = StrategyComposer(config)
    if args.command == "strategy":
        card = composer.run(ctx)
        print(json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    card = load_strategy_card(config) or composer.run(ctx)
    last_run_path = config.path("storage.root") / "state" / "last_run.json"
    run_id = None
    if last_run_path.is_file():
        try:
            run_id = json.loads(last_run_path.read_text(encoding="utf-8")).get("run_id")
        except (OSError, json.JSONDecodeError):
            run_id = None
    signals = [
        signal for signal in load_signals(config)
        if not run_id or signal.get("run_id") == run_id
    ]
    approved, rejected = Reporter(config).run(ctx, signals, card)
    print(json.dumps({
        "reports": [row["path"] for row in approved],
        "rejected": len(rejected),
        "signals": len(signals),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
