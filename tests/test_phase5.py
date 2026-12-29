import copy
import csv
import json
from datetime import datetime, timedelta, timezone

from phase1.config import Config
from phase1.runner import create_context, run_phase5
from phase1.telegram import ALL_COMMANDS, TelegramBot
from phase3.rules import active_rules
from phase5.data import (
    approval_path, approval_status, live_gate_status, load_strategy_card,
    paper_days, save_approval,
)
from phase5.reporter import Reporter, supported_languages
from phase5.strategy import StrategyComposer, decision_payload, strategy_hash

ROOT = Config.load().project_root
TOKEN = "solana:PhaseFive111"


def _now_iso(hours=0):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _with(config, **updates):
    data = copy.deepcopy(config.data)
    for dotted, value in updates.items():
        node = data
        parts = dotted.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return Config(data, ROOT)


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(item, sort_keys=True) for item in rows) + "\n", encoding="utf-8")


def _rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _write_registry(config, as_of_ts):
    path = config.path("storage.root") / "state" / "rule_registry.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "generated_ts": as_of_ts,
        "run_id": "bt-test",
        "backtest_passed": True,
        "active": True,
        "active_rule_ids": ["r-score-60"],
        "cost_pct": 2.1,
        "kill_switch": False,
        "rules": [{
            "rule_id": "r-score-60", "feature": "score", "operator": ">=",
            "threshold": 60, "window": "24h", "support": 12,
            "winner_rate": 0.6, "control_rate": 0.2, "status": "validated",
            "test": {"trades": 40, "net_return_pct": 5.5, "win_rate_pct": 55.0},
        }],
    }), encoding="utf-8")


def _signal(as_of_ts, price=1.0, score=80, token=TOKEN):
    return {
        "signal_id": f"sig-test-{token}", "run_id": "run-test", "as_of_ts": as_of_ts,
        "observed_ts": as_of_ts, "source": "dexscreener", "token_id": token,
        "chain": "solana", "symbol": "P5", "score": score,
        "verdicts": {"security": "pass", "market": "pass", "technical": "pass"},
        "features": {"price_usd": price, "liquidity_usd": 10000.0},
        "risks": ["top10 holders 50% (goplus, 2026-12-19T12:00:00Z)"],
        "rule_status": "experimental", "max_size_usd": 200.0, "disclaimer": "not financial advice",
    }


def _ledger_buy(config, as_of_ts, token=TOKEN, price=1.0, amount=100.0, stop=0.88):
    from phase4.data import append_ledger

    append_ledger(config, [{
        "event_id": f"buy-seed-{token}", "run_id": "seed", "as_of_ts": as_of_ts,
        "token_id": token, "chain": "solana", "event": "BUY", "amount_usd": amount,
        "quantity": amount / price, "price_usd": price, "stop_price_usd": stop,
        "tp_ladder": json.dumps([{"fraction": 0.33, "target_pct": 30, "price_usd": price * 1.3}]),
        "source": "dexscreener", "observed_ts": as_of_ts,
        "reason": "seed paper position", "disclaimer": "not financial advice",
    }])


def test_strategy_card_is_hash_bound_and_experimental(config, ctx):
    card = StrategyComposer(config).run(ctx)
    assert card["status"] == "experimental"
    assert card["strategy_hash"].startswith("sha256:")
    assert card["strategy_id"].startswith("strat-v1-")
    assert card["stats"]["trades"] is None and card["stats"]["reason"] == "no_validated_rules"
    assert card["approval"]["approved"] is False and card["approval"]["reason"] == "no_approval"
    expected = strategy_hash({
        "decision": decision_payload(config),
        "rules": [],
    })
    assert card["strategy_hash"] == expected

    directory = config.path("storage.root") / "strategy"
    for filename in ("approved.csv", "rejected.csv", "raw.jsonl", "strategy_card.json", "STRATEGY.md"):
        assert (directory / filename).is_file(), filename
    assert not _rows(directory / "approved.csv")
    rejected = _rows(directory / "rejected.csv")
    assert rejected[0]["reason_code"] == "EXPERIMENTAL_RULES"
    assert load_strategy_card(config)["strategy_hash"] == card["strategy_hash"]


def test_strategy_hash_changes_with_risk_and_version_increments(config, ctx):
    first = StrategyComposer(config).run(ctx)
    again = StrategyComposer(_with(config, **{"risk.max_position_usd": 500})).run(ctx)
    assert again["strategy_hash"] == first["strategy_hash"]
    assert again["version"] == 1 and again["strategy_id"] == first["strategy_id"]

    changed = _with(config, **{"risk.max_position_usd": 750})
    second = StrategyComposer(changed).run(ctx)
    assert second["strategy_hash"] != first["strategy_hash"]
    assert second["version"] == 2 and second["size"]["max_position_usd"] == 750
    assert "strat-v2-" in second["strategy_id"]


def test_validated_registry_turns_card_validated_with_stats(config, ctx):
    _write_registry(config, "2026-12-18T00:00:00Z")
    card = StrategyComposer(config).run(ctx)
    assert card["status"] == "validated"
    assert [rule["rule_id"] for rule in card["entry"]["active_rules"]] == ["r-score-60"]
    assert card["stats"]["trades"] == 40
    assert card["stats"]["net_return_pct"] == 5.5
    assert card["stats"]["win_rate_pct"] == 55.0
    approved = _rows(config.path("storage.root") / "strategy" / "approved.csv")
    assert approved[0]["strategy_status"] == "validated"
    assert len(active_rules(config)) == 1


def test_reporter_writes_fa_and_en_reports(config, ctx):
    card = StrategyComposer(config).run(ctx)
    signals = [_signal(ctx.as_of_ts)]
    approved, rejected = Reporter(config).run(ctx, signals, card, None)
    assert not rejected
    assert supported_languages(config) == ["fa", "en"]
    assert {row["language"] for row in approved} == {"fa", "en"}
    reports = config.path("storage.root") / "reporter" / "reports"
    fa = (reports / "latest.fa.md").read_text(encoding="utf-8")
    en = (reports / "latest.en.md").read_text(encoding="utf-8")
    assert "گزارش تحقیقاتی" in fa and "توصیه مالی نیست" in fa
    assert "Research report" in en and "not financial advice" in en
    assert card["strategy_hash"] in fa and card["strategy_hash"] in en
    assert "P5" in en and "top10 holders" in en
    for filename in ("approved.csv", "rejected.csv", "raw.jsonl"):
        assert (config.path("storage.root") / "reporter" / filename).is_file()
    # Reports never invent a trade history when no backtest exists.
    assert "missing: no_validated_rules" in en


def test_live_gates_and_approval_follow_hash(config, ctx):
    card = StrategyComposer(config).run(ctx)
    blocked = live_gate_status(config, card, ctx.as_of_ts)
    assert blocked["passed"] is False
    assert set(blocked["failed"]) == {"backtest_pass", "paper_days", "approved_strategy_hash"}

    _write_registry(config, "2026-12-18T00:00:00Z")
    opened = (datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _ledger_buy(config, opened)
    validated = StrategyComposer(config).run(ctx)
    assert paper_days(config, ctx.as_of_ts) >= 19
    gates = live_gate_status(config, validated, ctx.as_of_ts)
    assert gates["failed"] == ["approved_strategy_hash"]

    save_approval(config, {
        "strategy_hash": validated["strategy_hash"], "strategy_id": validated["strategy_id"],
        "approved_ts": ctx.as_of_ts, "chat_id": 123, "mode": "PAPER",
    })
    assert approval_path(config).is_file()
    assert approval_status(config, validated)["approved"] is True
    assert live_gate_status(config, validated, ctx.as_of_ts)["passed"] is True

    changed = StrategyComposer(_with(config, **{"risk.max_position_usd": 800})).run(ctx)
    stale = approval_status(config, changed)
    assert stale["approved"] is False and stale["reason"] == "hash_mismatch"
    assert live_gate_status(config, changed, ctx.as_of_ts)["failed"] == ["approved_strategy_hash"]


def test_telegram_research_mode_never_records_trades(config, ctx):
    bot = TelegramBot(config)
    assert set(ALL_COMMANDS) <= {"/status", "/report", "/files", "/strategy", "/approve_strategy",
                                 "/pause", "/signals", "/buy", "/positions", "/sold", "/pnl",
                                 "/why", "/risk"}
    assert bot.handle_update({"message": {"chat": {"id": 999}, "text": "/buy solana:X 50"}}) == []
    replies = bot.handle_update({"message": {"chat": {"id": 123}, "text": f"/buy {TOKEN} 50"}})
    assert "RESEARCH" in replies[0][1]
    sold = bot.reply("/sold", [TOKEN, "1.2"])
    assert "RESEARCH" in sold
    from phase4.data import load_ledger
    assert load_ledger(config) == []


def test_telegram_paper_flow_buy_positions_sold_pnl(config, ctx):
    paper = _with(config, **{"telegram.mode": "PAPER"})
    when = _now_iso(hours=-1)
    _write_jsonl(paper.path("storage.root") / "signals" / "signals.jsonl", [_signal(when)])
    bot = TelegramBot(paper)

    refused = bot.reply("/buy", [TOKEN])
    assert "Usage" in refused
    bad = bot.reply("/buy", [TOKEN, "-5"])
    assert "INVALID_AMOUNT" in bad
    missing = bot.reply("/buy", ["solana:Unknown", "50"])
    assert "NO_SIGNAL" in missing

    bought = bot.handle_update({"message": {"chat": {"id": 123}, "text": f"/buy {TOKEN} 900"}})
    text = bought[0][1]
    assert "Paper BUY recorded" in text and "not an order" in text
    assert "200.0" in text  # capped by the signal liquidity cap, not the 900 request

    positions = bot.reply("/positions", [])
    assert TOKEN in positions and "1 open paper position" in positions
    sold = bot.reply("/sold", [TOKEN, "1.5", "1.0"])
    assert "Paper SELL recorded" in sold
    pnl = bot.reply("/pnl", [])
    assert "Closed trades: 1" in pnl and "Open positions: 0" in pnl
    assert bot.reply("/positions", []) == "No open paper positions."


def test_telegram_strategy_report_and_approval_gates(config, ctx):
    bot = TelegramBot(config)
    assert "No strategy card yet" in bot.reply("/strategy", [])

    card = StrategyComposer(config).run(ctx)
    view = bot.reply("/strategy", [])
    assert card["strategy_hash"] in view and "experimental" in view
    assert "HASH_MISMATCH" in bot.reply("/approve_strategy", ["sha256:wrong"])
    blocked = bot.reply("/approve_strategy", [card["strategy_hash"]])
    assert "Approval blocked" in blocked and "backtest_pass=false" in blocked
    assert not approval_path(config).exists()

    report = bot.reply("/report", ["fa"])
    assert "گزارش تحقیقاتی" in report
    assert "Unsupported report language" in bot.reply("/report", ["xx"])

    _write_registry(config, "2026-12-18T00:00:00Z")
    _ledger_buy(config, _now_iso(hours=-24 * 20))
    validated = StrategyComposer(config).run(ctx)
    approved = bot.reply("/approve_strategy", [validated["strategy_hash"]], 123)
    assert "approved for hash" in approved
    record = json.loads(approval_path(config).read_text(encoding="utf-8"))
    assert record["strategy_hash"] == validated["strategy_hash"] and record["chat_id"] == 123

    live = _with(config, **{"telegram.mode": "LIVE", "risk.max_position_usd": 600})
    _write_registry(live, "2026-12-18T00:00:00Z")
    StrategyComposer(live).run(ctx)
    live_bot = TelegramBot(live)
    blocked_live = live_bot.reply("/buy", [TOKEN, "50"])
    assert blocked_live.startswith("LIVE blocked by gates")
    assert "approved_strategy_hash" in blocked_live

    # With a matching approval and every gate met, LIVE still only writes a paper plan.
    ok_live = _with(config, **{"telegram.mode": "LIVE"})
    _write_registry(ok_live, "2026-12-18T00:00:00Z")
    ok_card = StrategyComposer(ok_live).run(ctx)
    assert ok_card["strategy_hash"] == validated["strategy_hash"]
    _write_jsonl(ok_live.path("storage.root") / "signals" / "signals.jsonl", [_signal(_now_iso(hours=-1))])
    allowed_live = TelegramBot(ok_live).reply("/buy", [TOKEN, "25"])
    assert "Paper BUY recorded" in allowed_live and "not an order" in allowed_live


def test_run_phase5_composes_and_reports_without_network(config, ctx):
    signals = [_signal(ctx.as_of_ts)]
    card, results = run_phase5(ctx, signals, {"exit_strategist": ([], []), "capital_manager": ([], [])})
    assert card["status"] == "experimental"
    assert set(results) == {"reporter", "llm_analyst"}
    assert len(results["reporter"][0]) == 2
    root = config.path("storage.root")
    assert (root / "strategy" / "strategy_card.json").is_file()
    assert (root / "reporter" / "reports" / f"report-{ctx.run_id}.fa.md").is_file()
