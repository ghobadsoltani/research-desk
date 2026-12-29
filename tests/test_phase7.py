import csv
import json
from datetime import timedelta

from conftest import FakeFetcher
from phase1.runner import create_context
from phase1.util import parse_ts
from phase3.history import build_reference_cases, forward_outcome
from phase5.reporter import Reporter
from phase5.strategy import StrategyComposer, decision_payload
from phase7.forecast import ForecastEngine, wilson_interval
from phase7.regime import MarketRegimeAgent
from phase7.robot import SCHEMA, build_robot_payload, write_robot_payload


def _iso(stamp, hours=0.0):
    return (parse_ts(stamp) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(item, sort_keys=True) for item in records) + "\n",
        encoding="utf-8",
    )


def _rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _seed_watched(config, start, count=12, winners=6, winner_mult=1.6):
    prices = []
    for index in range(count):
        token = f"solana:Watched{index:03d}"
        winning = index < winners
        for day in range(9):
            price = winner_mult if winning and day >= 1 else 1.0
            prices.append({
                "token_id": token, "chain": "solana", "ts": _iso(start, hours=24 * day),
                "price_usd": price, "liquidity_usd": 10000.0, "volume_24h_usd": 50000.0,
                "age_min": 120.0, "universe": "new", "source": "dexscreener",
            })
    _write_jsonl(config.path("storage.root") / "history" / "prices.jsonl", prices)


def _signal(symbol="TEST"):
    return {
        "signal_id": "sig-test", "run_id": "run-test", "as_of_ts": "2026-11-12T00:00:00Z",
        "token_id": "solana:NewOne", "chain": "solana", "symbol": symbol, "score": 64,
        "rule_status": "experimental", "reasons": [], "risks": ["r"],
        "max_size_usd": 200.0,
        "features": {
            "price_usd": 1.0, "liquidity_usd": 10000.0, "volume_24h_usd": 50000.0,
            "age_min": 120.0, "score": 64,
        },
    }


# ---------------------------------------------------------------- timing labels
def test_forward_outcome_records_peak_and_target_times():
    start = int(parse_ts("2026-11-01T00:00:00Z").timestamp())
    series = {
        "solana:A": [
            (start, 1.0, "x"),
            (start + 10 * 3600, 1.25, "x"),
            (start + 30 * 3600, 1.6, "x"),
            (start + 100 * 3600, 1.1, "x"),
            (start + 168 * 3600, 1.05, "x"),
        ],
    }
    outcome = forward_outcome(
        series, "solana:A", start, 1.0, 168, 6, 50, target_pcts=[20, 50, 100],
    )
    assert outcome["complete"] is True
    assert outcome["return_pct"] == 60.0
    assert outcome["hours_to_peak"] == 30.0
    assert outcome["target_hit_hours"] == {"20": 10.0, "50": 30.0, "100": None}
    assert outcome["winner"] is True


# ------------------------------------------------------------ watched universe
def test_reference_cases_come_from_every_watched_token_not_only_signals(config):
    start = "2026-11-01T00:00:00Z"
    _seed_watched(config, start, count=1, winners=1)
    cases = build_reference_cases(config)
    # one per watched daily snapshot with at least one later price; the final snapshot has no future data and is skipped
    assert len(cases) == 8
    first = min(cases, key=lambda case: case["epoch"])
    assert first["chain"] == "solana"
    assert first["outcomes"]["7d"]["complete"] is True
    assert first["outcomes"]["7d"]["return_pct"] == 60.0
    assert first["outcomes"]["7d"]["hours_to_peak"] == 24.0
    # features are the snapshot itself so a forecast can still match on chain/age/liquidity
    assert first["features"]["liquidity_usd"] == 10000.0
    assert first["age_bucket"] == 2 and first["liquidity_bucket"] == 4


def test_forecast_reports_probability_timing_and_confidence(config):
    start = "2026-11-01T00:00:00Z"
    _seed_watched(config, start, count=12, winners=6)
    ctx = create_context(config, now=parse_ts("2026-11-12T00:00:00Z"))
    engine = ForecastEngine(config)
    pool = engine.reference_pool(int(parse_ts(ctx.as_of_ts).timestamp()), "7d")
    # only snapshots whose 7d horizon fully elapsed and whose 7d label is complete
    assert pool and all(case["outcomes"]["7d"]["complete"] for case in pool)
    assert all(case["epoch"] + 168 * 3600 <= int(parse_ts(ctx.as_of_ts).timestamp()) for case in pool)

    forecast = engine.forecast_signal(_signal(), pool, ctx.as_of_ts)
    assert forecast["result"] == "ok"
    assert forecast["match_level"] in {"same_chain_age_liquidity", "same_chain_age", "same_chain", "all_chains"}
    assert forecast["based_on_cases"] >= 12
    assert forecast["confidence"] == "low"  # below forecast.calibration_min_cases, raw base rate
    assert forecast["calibrated"] is False

    target_20 = next(item for item in forecast["targets"] if item["target_pct"] == 20)
    assert target_20["window"] == "72h"
    assert target_20["cases"] > 0
    assert 0.0 < target_20["probability"] < 1.0
    assert target_20["probability_ci_low"] < target_20["probability"] < target_20["probability_ci_high"]
    assert target_20["median_hours_to_hit"] == 24.0

    assert forecast["peak_return_pct"]["n"] > 0
    assert forecast["peak_return_pct"]["median"] is not None
    assert forecast["time_to_peak_hours"]["median"] == 24.0
    assert forecast["exit_deadline_hours"] == forecast["time_to_peak_hours"]["p75"]


def test_forecast_excludes_cases_whose_horizon_has_not_elapsed(config):
    start = "2026-11-01T00:00:00Z"
    _seed_watched(config, start, count=12, winners=6)
    # Only 3 days after the snapshot: the 7d horizon has not elapsed yet for the start rows.
    early_ctx = create_context(config, now=parse_ts("2026-11-04T00:00:00Z"))
    engine = ForecastEngine(config)
    pool = engine.reference_pool(int(parse_ts(early_ctx.as_of_ts).timestamp()), "7d")
    assert all(case["epoch"] + 168 * 3600 <= int(parse_ts(early_ctx.as_of_ts).timestamp()) for case in pool)
    signal = _signal()
    forecast = engine.forecast_signal(signal, pool, early_ctx.as_of_ts)
    assert forecast["result"] == "insufficient_history"
    assert forecast["targets"][0]["probability"] is None


def test_forecast_apply_attaches_outlook_and_never_changes_score(config):
    start = "2026-11-01T00:00:00Z"
    _seed_watched(config, start, count=12, winners=6)
    ctx = create_context(config, now=parse_ts("2026-11-12T00:00:00Z"))
    signal = _signal()
    enriched = ForecastEngine(config).apply(ctx, [signal])
    assert len(enriched) == 1
    assert enriched[0]["score"] == signal["score"]
    assert enriched[0]["forecast"]["result"] == "ok"
    directory = config.path("storage.root") / "forecast"
    assert _rows(directory / "approved.csv")
    assert (directory / "rejected.csv").is_file()
    assert (directory / "raw.jsonl").is_file()
    row = _rows(directory / "approved.csv")[0]
    assert row["forecast_status"] == "ok"
    assert str(row["calibrated"]).lower() == "false"


def test_wilson_interval_bounds():
    low, high = wilson_interval(5, 10)
    assert 0.0 < low < 0.5 < high < 1.0
    assert wilson_interval(0, 0) == (None, None)


# ---------------------------------------------------------------- market regime
def _regime_fetcher(btc_change=-5.0, fng=15, stable_week=105e9):
    return FakeFetcher({
        "api.alternative.me/fng": {"data": [
            {"value": str(fng), "value_classification": "Fear", "timestamp": "1798416000"},
            {"value": "25", "value_classification": "Extreme Fear", "timestamp": "1798329600"},
        ]},
        "api.coingecko.com/api/v3/global": {"data": {
            "market_cap_percentage": {"btc": 55.5, "eth": 10.2},
            "total_market_cap": {"usd": 1.8e12},
            "market_cap_change_percentage_24h_usd": -4.2,
        }},
        "/coins/markets": [
            {"symbol": "btc", "price_change_percentage_24h_in_currency": btc_change,
             "price_change_percentage_7d_in_currency": 3.0},
            {"symbol": "eth", "price_change_percentage_24h_in_currency": -4.0,
             "price_change_percentage_7d_in_currency": 1.0},
            {"symbol": "sol", "price_change_percentage_24h_in_currency": -3.5,
             "price_change_percentage_7d_in_currency": 0.5},
        ],
        "stablecoins.llama.fi/stablecoins": {"peggedAssets": [
            {"circulating": {"peggedUSD": 100e9}, "circulatingPrevDay": {"peggedUSD": 101e9},
             "circulatingPrevWeek": {"peggedUSD": stable_week}},
        ]},
    })


def test_market_regime_parses_sources_and_tags_risk_off(config, ctx):
    summary = MarketRegimeAgent(config).run(ctx, _regime_fetcher())
    assert summary["status"] == "ok"
    assert summary["risk_regime"] == "risk_off"
    assert summary["fear_greed"] == 15.0 and summary["fear_greed_change_1d"] == -10.0
    assert summary["btc_dominance_pct"] == 55.5
    assert summary["btc_24h_change_pct"] == -5.0
    assert summary["stablecoin_change_7d_pct"] < 0
    directory = config.path("storage.root") / "market_regime"
    assert len(_rows(directory / "approved.csv")) == 1
    assert (directory / "rejected.csv").is_file() and (directory / "raw.jsonl").is_file()
    assert (config.path("storage.root") / "history" / "market_context.jsonl").is_file()


def test_market_regime_risk_on_and_missing_sources(config, ctx):
    on = MarketRegimeAgent(config).run(ctx, _regime_fetcher(btc_change=3.0, fng=60, stable_week=99e9))
    assert on["risk_regime"] == "risk_on"

    missing = MarketRegimeAgent(config).run(ctx, FakeFetcher({}))
    assert missing["status"] == "unavailable"
    assert missing["risk_regime"] is None and missing["fear_greed"] is None
    assert missing["approved"] == 0 and missing["rejected"] == 1
    rows = _rows(config.path("storage.root") / "market_regime" / "rejected.csv")
    assert rows and rows[-1]["reason_code"] == "NO_REGIME_DATA"


# ------------------------------------------------- strategy, reporter, robot
def test_strategy_payload_carries_forecast_policy_under_the_hash(config, ctx):
    payload = decision_payload(config)
    assert payload["forecast"]["experimental"] is True
    assert [step["pct"] for step in payload["forecast"]["targets"]] == [20.0, 50.0, 100.0]
    card = StrategyComposer(config).run(ctx)
    assert card["forecast"]["method"] == payload["forecast"]["method"]
    directory = config.path("storage.root") / "strategy"
    saved = json.loads((directory / "strategy_card.json").read_text(encoding="utf-8"))
    assert saved["forecast"]["peak_window"] == "7d"
    markdown = (directory / "STRATEGY.md").read_text(encoding="utf-8")
    assert "Forecast policy (experimental)" in markdown and "+20% within 72h" in markdown

    first_hash = card["strategy_hash"]
    config.data["forecast"]["targets"] = [{"pct": 30, "window": "72h"}]
    second = StrategyComposer(config).run(ctx)
    assert second["strategy_hash"] != first_hash and second["version"] == card["version"] + 1


def test_reporter_renders_forecast_and_regime_sections(config):
    start = "2026-11-01T00:00:00Z"
    _seed_watched(config, start, count=12, winners=6)
    ctx = create_context(config, now=parse_ts("2026-11-12T00:00:00Z"))
    MarketRegimeAgent(config).run(ctx, _regime_fetcher())
    signal = ForecastEngine(config).apply(ctx, [_signal("TEST")])[0]
    card = StrategyComposer(config).run(ctx)
    Reporter(config).run(ctx, [signal], card, None)
    reports = config.path("storage.root") / "reporter" / "reports"
    fa = (reports / "latest.fa.md").read_text(encoding="utf-8")
    en = (reports / "latest.en.md").read_text(encoding="utf-8")
    for text in (fa, en):
        assert card["strategy_hash"] in text
        assert "Fear & Greed" in text and "risk_off" in text
        assert "median time to first hit" in text
        assert "Peak return inside 7d" in text
        assert "+20% in 72h" in text
        assert "experimental and not calibrated" in text


def test_robot_payload_is_machine_readable_and_never_live_ready_in_research(config, ctx):
    signal = _signal("TEST")
    signal["forecast"] = {"result": "ok", "targets": [], "confidence": "low"}
    card = StrategyComposer(config).run(ctx)
    path = write_robot_payload(config, ctx, [signal], card, {"risk_regime": "neutral", "status": "ok"})
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema"] == SCHEMA
    assert payload["mode"] == "RESEARCH"
    assert payload["execution"]["research_only"] is True
    assert payload["execution"]["live_ready"] is False
    assert payload["execution"]["paper_ready"] is False
    assert payload["strategy_hash"] == card["strategy_hash"]
    assert payload["forecast_policy"]["targets"]
    assert payload["regime"]["risk_regime"] == "neutral"
    assert payload["signals"][0]["symbol"] == "TEST"
    assert payload["signals"][0]["forecast"]["result"] == "ok"
    archive = config.path("storage.root") / "strategy" / "bot_payloads" / f"bot_payload-{ctx.run_id}.json"
    assert archive.is_file()

    live_card = {**card, "status": "validated", "approval": {"approved": True, "reason": None}}
    live = build_robot_payload(config, ctx, [signal], live_card, None)
    assert live["execution"]["live_ready"] is False  # mode is still RESEARCH in config
    config.data["telegram"]["mode"] = "LIVE"
    live = build_robot_payload(config, ctx, [signal], live_card, None)
    assert live["execution"]["live_ready"] is True
