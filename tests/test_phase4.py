import csv
import json
from datetime import timedelta

import pytest

from phase1.runner import run_phase4
from phase1.util import parse_ts
from phase4.capital import CapitalManager, pnl_summary, trailing_stop
from phase4.data import (
    append_ledger, buy_requests_path, latest_signal, load_buy_requests, load_ledger,
    positions_from_ledger, post_entry_dir, post_entry_flag,
)
from phase4.exit import ExitStrategist

TOKEN = "solana:PhaseFour111"


def _iso(ts, hours=0):
    return (parse_ts(ts) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(item, sort_keys=True) for item in rows) + "\n", encoding="utf-8")


def _rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _signal(ctx, token=TOKEN, price=1.0, score=80, verdicts=None, **features):
    return {
        "signal_id": f"sig-{ctx.run_id}-{token}",
        "run_id": ctx.run_id,
        "as_of_ts": ctx.as_of_ts,
        "observed_ts": ctx.as_of_ts,
        "source": "dexscreener",
        "token_id": token,
        "chain": "solana",
        "symbol": "P4",
        "score": score,
        "verdicts": verdicts or {"security": "pass", "market": "pass", "technical": "pass"},
        "features": {"price_usd": price, "liquidity_usd": 10000.0, **features},
        "disclaimer": "not financial advice",
    }


def _ledger_buy(config, ctx, token=TOKEN, price=1.0, amount=100.0, stop=0.88, opened=None):
    ladder = [{"fraction": 0.33, "target_pct": 30, "price_usd": price * 1.3}]
    append_ledger(config, [{
        "event_id": f"buy-seed-{token}",
        "run_id": "seed",
        "as_of_ts": opened or ctx.as_of_ts,
        "token_id": token,
        "chain": "solana",
        "event": "BUY",
        "amount_usd": amount,
        "quantity": amount / price,
        "price_usd": price,
        "stop_price_usd": stop,
        "tp_ladder": json.dumps(ladder),
        "source": "dexscreener",
        "observed_ts": opened or ctx.as_of_ts,
        "reason": "seed paper position",
        "disclaimer": "not financial advice",
    }])


def test_capital_plan_is_capped_and_explained(config, ctx):
    manager = CapitalManager(config)
    signal = {**_signal(ctx), "max_size_usd": 200.0}
    small = manager.plan(ctx, {"token_id": TOKEN, "amount_usd": 150, "as_of_ts": ctx.as_of_ts},
                         signal, load_ledger(config))
    assert small["ok"] is True
    assert small["fields"]["max_size_usd"] == 150.0
    assert small["fields"]["stop_price_usd"] == 0.88
    assert small["fields"]["remaining_daily_budget_usd"] == 300.0
    ladder = json.loads(small["fields"]["tp_ladder"])
    assert [round(step["price_usd"], 2) for step in ladder] == [1.3, 1.6, 2.0]
    assert small["records"][0]["source"] == "operator"
    assert small["records"][0]["observed_ts"] == ctx.as_of_ts

    large = manager.plan(ctx, {"token_id": TOKEN, "amount_usd": 900, "as_of_ts": ctx.as_of_ts},
                         signal, load_ledger(config))
    assert large["fields"]["max_size_usd"] == 200.0


def test_capital_plan_rejects_weak_or_invalid_requests(config, ctx):
    manager = CapitalManager(config)
    missing = manager.plan(ctx, {"token_id": TOKEN, "amount_usd": 50}, None, [])
    assert missing["ok"] is False and missing["code"] == "NO_SIGNAL"
    invalid = manager.plan(ctx, {"token_id": TOKEN, "amount_usd": -5}, _signal(ctx), [])
    assert invalid["code"] == "INVALID_AMOUNT"
    weak = manager.plan(ctx, {"token_id": TOKEN, "amount_usd": 50},
                        _signal(ctx, score=10), [])
    assert weak["code"] == "BELOW_SIGNAL_THRESHOLD"


def test_stops_only_rise_and_trailing_is_explicit(config, ctx):
    _ledger_buy(config, ctx)
    manager = CapitalManager(config)
    denied = manager.raise_stop(ctx, TOKEN, 0.80)
    assert denied["ok"] is False and denied["code"] == "STOP_LOWER_DENIED"
    assert positions_from_ledger(load_ledger(config))[TOKEN]["stop_price_usd"] == 0.88

    raised = manager.raise_stop(ctx, TOKEN, 0.95)
    assert raised["ok"] is True
    assert positions_from_ledger(load_ledger(config))[TOKEN]["stop_price_usd"] == 0.95

    early = trailing_stop(manager, ctx, TOKEN, 1.10)
    assert early["ok"] is False and early["code"] == "TRIGGER_NOT_MET"
    trailed = trailing_stop(manager, ctx, TOKEN, 1.25)
    assert trailed["ok"] is True
    stop = positions_from_ledger(load_ledger(config))[TOKEN]["stop_price_usd"]
    assert round(stop, 4) == 1.1375


def test_sell_writes_realized_pnl_after_costs(config, ctx):
    _ledger_buy(config, ctx)
    manager = CapitalManager(config)
    result = manager.record_sell(ctx, TOKEN, 1.5, 1.0, observed_ts=ctx.as_of_ts)
    assert result["ok"] is True
    assert result["realized_pnl_usd"] == pytest.approx(47.38, abs=0.02)
    summary = pnl_summary(config)
    assert summary["closed_trades"] == 1
    assert summary["open_positions"] == 0
    assert summary["realized_pnl_usd"] == pytest.approx(47.38, abs=0.02)


def test_exit_strategist_emergency_flag_beats_everything(config, ctx):
    _ledger_buy(config, ctx)
    path = post_entry_dir(config) / "solana_PhaseFour111.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "is_honeypot": {"value": True, "source": "goplus", "observed_ts": ctx.as_of_ts},
    }), encoding="utf-8")
    approved, rejected = ExitStrategist(config).run(ctx)
    assert not rejected
    row = approved[0]
    assert row["exit_action"] == "EMERGENCY_EXIT"
    assert row["exit_score"] >= 90
    assert row["exit_fraction"] == 1.0
    assert "honeypot" in row["reasons"]


def test_exit_score_uses_winner_history_and_drawdown(config, ctx):
    opened = _iso(ctx.as_of_ts, -12)
    _ledger_buy(config, ctx, opened=opened)
    root = config.path("storage.root")
    _write_jsonl(root / "signals" / "signals.jsonl", [
        _signal(ctx, verdicts={"security": "pass", "market": "fail", "technical": "pass"}),
    ])
    _write_jsonl(root / "history" / "prices.jsonl", [
        {"token_id": TOKEN, "ts": opened, "price_usd": 1.0,
         "source": "dexscreener", "source_url": "https://example.test"},
        {"token_id": TOKEN, "ts": _iso(ctx.as_of_ts, -6), "price_usd": 1.6,
         "source": "dexscreener", "source_url": "https://example.test"},
        {"token_id": TOKEN, "ts": _iso(ctx.as_of_ts, -1), "price_usd": 1.2,
         "source": "dexscreener", "source_url": "https://example.test"},
    ])
    approved, _ = ExitStrategist(config).run(ctx)
    row = approved[0]
    assert row["exit_action"] == "PARTIAL"
    assert int(row["exit_score"]) == 65
    assert float(row["peak_return_pct"]) == 60.0
    assert float(row["current_drawdown_pct"]) == -25.0
    assert row["tp_hit_count"] == 1


def test_exit_without_evidence_is_rejected_not_invented(config, ctx):
    _ledger_buy(config, ctx)
    approved, rejected = ExitStrategist(config).run(ctx)
    assert not approved
    assert rejected[0]["reason_code"] == "NO_DATA"
    raw = (config.path("storage.root") / "exit_strategist" / "raw.jsonl").read_text(encoding="utf-8")
    record = [json.loads(line) for line in raw.splitlines() if "is_honeypot" in line][0]
    assert record["value"] is None and record["null_reason"] == "no_data"


def test_future_intents_and_flags_are_not_visible(config, ctx):
    future = _iso(ctx.as_of_ts, 1)
    path = buy_requests_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(path, [
        {"token_id": TOKEN, "amount_usd": 50, "as_of_ts": future},
        {"token_id": TOKEN, "amount_usd": 40, "as_of_ts": ctx.as_of_ts},
    ])
    rows = load_buy_requests(config, ctx.as_of_ts)
    assert [item["amount_usd"] for item in rows] == [40]
    value, _, _, reason = post_entry_flag(
        {"lp_locked": {"value": False, "source": "goplus", "observed_ts": future}},
        "lp_locked", ctx.as_of_ts,
    )
    assert value is None and reason == "late_data"


def test_phase4_run_writes_three_files_per_agent(config, ctx):
    root = config.path("storage.root")
    _write_jsonl(root / "signals" / "signals.jsonl", [_signal(ctx)])
    path = buy_requests_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(path, [{"token_id": TOKEN, "amount_usd": 75, "as_of_ts": ctx.as_of_ts}])
    signals = [json.loads(line) for line in (root / "signals" / "signals.jsonl").read_text(
        encoding="utf-8").splitlines() if line.strip()]

    results = run_phase4(ctx, signals)
    assert set(results) == {"exit_strategist", "capital_manager"}
    assert len(results["capital_manager"][0]) == 1
    for name in ("exit_strategist", "capital_manager"):
        directory = root / name
        for filename in ("approved.csv", "rejected.csv", "raw.jsonl"):
            assert (directory / filename).is_file(), f"{name}/{filename}"
    assert _rows(root / "capital_manager" / "approved.csv")[0]["max_size_usd"] == "75.0"
