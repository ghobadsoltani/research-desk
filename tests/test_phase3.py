import csv
import json
from datetime import timedelta

from phase1.runner import build_signals, create_context
from phase1.util import parse_ts
from phase3.backtest import Backtest, evaluate, round_trip_cost_pct, split_cases
from phase3.history import append_prices, build_cases, forward_outcome, load_prices
from phase3.miner import PatternMiner, mine_rules
from phase3.rules import load_registry
from phase3.stats import benjamini_hochberg, fisher_exact_one_sided


def _iso(ts, days=0, hours=0):
    return (parse_ts(ts) + timedelta(days=days, hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(item, sort_keys=True) for item in records) + "\n",
        encoding="utf-8",
    )


def _rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_stats_fisher_and_bh_are_conservative():
    assert fisher_exact_one_sided(10, 0, 5, 25) < 0.001
    assert fisher_exact_one_sided(1, 9, 10, 0) > 0.9
    adjusted = benjamini_hochberg([{"p_value": 0.01}, {"p_value": 0.04}, {"p_value": 0.9}])
    assert adjusted == [0.03, 0.06, 0.9]


def test_prices_and_outcomes_are_censored_without_later_data(config, ctx):
    append_prices(config, [{
        "token_id": "solana:OnlyOne", "chain": "solana", "price_usd": "1.0",
        "source": "dexscreener", "source_url": "https://example.test/one",
    }], ctx)
    prices = load_prices(config)
    start = int(parse_ts(ctx.as_of_ts).timestamp())
    partial = forward_outcome(prices, "solana:OnlyOne", start, 1.0, 24, 6)
    assert partial["winner"] is None and partial["complete"] is False
    complete = forward_outcome(
        {"solana:OnlyOne": [(start, 1.0), (start + 86400, 1.8)]},
        "solana:OnlyOne", start, 1.0, 24, 6, 50,
    )
    assert complete["winner"] is True and complete["return_pct"] == 80.0


def _seed_history(config, start):
    """Clearly synthetic fixtures: ten winners, thirty flat controls."""
    signals = []
    prices = []
    for index in range(40):
        winner = index % 4 == 0
        high_score = winner or index % 8 == 2
        token = f"solana:Token{index:03d}"
        signals.append({
            "token_id": token,
            "as_of_ts": start,
            "chain": "solana",
            "score": 80 if high_score else 40,
            "features": {
                "score": 80 if high_score else 40,
                "price_usd": 1.0,
                "liquidity_usd": 10000.0,
                "volume_24h_usd": 50000.0,
                "age_min": 120.0,
            },
        })
        for day in range(9):
            price = 1.6 if winner and day >= 1 else 1.0
            prices.append({
                "token_id": token,
                "chain": "solana",
                "ts": _iso(start, days=day),
                "price_usd": price,
                "source": "dexscreener",
                "source_url": "https://example.test/history",
            })
    _write_jsonl(config.path("storage.root") / "signals" / "signals.jsonl", signals)
    _write_jsonl(config.path("storage.root") / "history" / "prices.jsonl", prices)


def test_miner_proposes_experimental_rules_from_matched_cases(config, ctx):
    start = "2026-11-01T00:00:00Z"
    _seed_history(config, start)
    cases = build_cases(config)
    assert len(cases) == 40
    winners = sum(1 for case in cases if case["outcomes"]["72h"]["winner"] is True)
    assert winners == 10

    found, tested = mine_rules(cases, "72h", config)
    assert found and tested
    assert found[0]["feature"] == "score" and found[0]["operator"] == ">="
    assert found[0]["p_adjusted"] < config.get("miner.alpha")

    summary = PatternMiner(config).run(ctx)
    assert summary["significant"] >= 1
    registry = json.loads((config.path("storage.root") / "state" / "mined_rules.json").read_text(encoding="utf-8"))
    assert registry["rules"][0]["status"] == "experimental"
    directory = config.path("storage.root") / "pattern_miner"
    assert _rows(directory / "approved.csv")
    assert _rows(directory / "rejected.csv")
    assert (directory / "raw.jsonl").is_file()


def test_backtest_validates_on_untouched_slice_and_honours_kill_switch(config, ctx):
    _seed_history(config, "2026-11-01T00:00:00Z")
    config.data["backtest"]["split"] = {"train": 0.5, "validation": 0.25, "test": 0.25}
    config.data["backtest"]["min_trades"] = 2
    config.data["backtest"]["min_validation_trades"] = 1
    kill = config.path("storage.root") / "state" / "kill_switch.json"
    config.data["telegram"]["live_gates"]["kill_switch_file"] = str(kill)

    PatternMiner(config).run(ctx)
    summary = Backtest(config).run(ctx)
    assert summary["backtest_passed"] is True
    assert summary["validated"] >= 1
    registry = load_registry(config)
    assert registry["active"] is True
    assert registry["rules"][0]["test"]["net_return_pct"] > 0
    assert registry["cost_pct"] == round_trip_cost_pct(config) == 2.1

    kill.parent.mkdir(parents=True, exist_ok=True)
    kill.write_text(json.dumps({"reason": "operator"}), encoding="utf-8")
    stopped = Backtest(config).run(ctx)
    assert stopped["backtest_passed"] is False
    assert stopped["kill_switch"] is True
    assert load_registry(config)["active_rule_ids"] == []


def test_backtest_rejects_when_test_trades_are_too_few(config, ctx):
    _seed_history(config, "2026-11-01T00:00:00Z")
    PatternMiner(config).run(ctx)
    summary = Backtest(config).run(ctx)
    assert summary["backtest_passed"] is False
    assert summary["validated"] == 0
    registry = load_registry(config)
    assert registry["rules"][0]["reason_code"] == "INSUFFICIENT_TEST_TRADES"


def test_signals_reflect_registry_state(config, ctx):
    root = config.path("storage.root")
    registry = {
        "generated_ts": ctx.as_of_ts,
        "run_id": "validation-run",
        "backtest_passed": True,
        "active": True,
        "active_rule_ids": ["rule-score"],
    }
    (root / "state").mkdir(parents=True, exist_ok=True)
    (root / "state" / "rule_registry.json").write_text(json.dumps(registry), encoding="utf-8")
    results = {
        name: ([{
            "token_id": "solana:One", "chain": "solana", "symbol": "ONE",
            "liquidity_usd": 10000, f"{name}_verdict": "pass", "reasons": "[]",
        }], [])
        for name in ("security", "onchain", "market", "technical", "narrative", "social")
    }
    signal = build_signals(ctx, results)[0]
    assert signal["rule_status"] == "validated"
    assert signal["unvalidated_rules"] is False
    assert signal["validated_rule_ids"] == ["rule-score"]
    assert signal["disclaimer"] == "not financial advice"


def test_validated_rule_firing_adds_documented_bonus(config, ctx):
    registry = {
        "run_id": "validation-run",
        "backtest_passed": True,
        "active": True,
        "active_rule_ids": ["rule-score"],
        "rules": [{
            "rule_id": "rule-score", "feature": "score", "operator": ">=",
            "threshold": 70, "window": "72h", "status": "validated",
        }],
    }
    root = config.path("storage.root")
    (root / "state").mkdir(parents=True, exist_ok=True)
    (root / "state" / "rule_registry.json").write_text(json.dumps(registry), encoding="utf-8")
    results = {
        name: ([{
            "token_id": "solana:One", "chain": "solana", "symbol": "ONE",
            "liquidity_usd": 10000, "score": 80,
            f"{name}_verdict": "watch" if name == "narrative" else "pass",
            "reasons": "[]",
        }], [])
        for name in ("security", "onchain", "market", "technical", "narrative", "social", "fundamental")
    }
    signal = build_signals(ctx, results)[0]
    assert signal["score"] == 96
    assert signal["matched_rule_ids"] == ["rule-score"]
    assert signal["rule_score_bonus"] == 5


def test_split_and_evaluate_skip_censored_outcomes(config):
    cases = [{"epoch": index, "features": {"score": 80}, "outcomes": {
        "24h": {"return_pct": 60.0 if index else None},
    }} for index in range(10)]
    train, validation, test = split_cases(cases, config)
    assert (len(train), len(validation), len(test)) == (6, 2, 2)
    metrics = evaluate({"feature": "score", "operator": ">=", "threshold": 50, "window": "24h"}, cases, config)
    assert metrics["trades"] == 9
    assert metrics["net_return_pct"] == 57.9
