import json
from datetime import timedelta

from conftest import FakeFetcher
from phase1.runner import build_signals, create_context
from phase1.util import parse_ts
from phase2.data import fetch_btc, fetch_ohlcv, fetch_trades
from phase2.market import MarketAgent
from phase2.narrative import NarrativeAgent
from phase2.onchain import OnchainAgent
from phase2.social import SocialAgent
from phase2.technical import TechnicalAgent


def _iso(ts, minutes=0):
    return (parse_ts(ts) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _candidate(ctx, **extra):
    base = {
        "token_id": "solana:Candidate111111",
        "chain": "solana",
        "address": "Candidate111111",
        "pair_address": "Pair111",
        "symbol": "PEPEAI",
        "name": "Pepe AI",
        "liquidity_usd": 10000,
        "price_usd": 0.001,
        "first_seen_ts": _iso(ctx.as_of_ts, -60),
        "source": "dexscreener",
        "source_url": "https://api.dexscreener.com/tokens/v1/solana/Candidate111111",
        "observed_ts": ctx.as_of_ts,
    }
    base.update(extra)
    return base


def _trade(minutes, side="buy", trader="T1", volume=123.45, token="Candidate111111"):
    return {
        "attributes": {
            "block_timestamp": _iso("2026-12-19T12:00:00Z", minutes),
            "kind": side,
            "volume_in_usd": str(volume),
            "tx_from_address": trader,
            "from_token_address": token if side == "sell" else "So1111111111",
            "to_token_address": "So1111111111" if side == "sell" else token,
            "price_from_in_usd": "0.0011",
            "price_to_in_usd": "0.001",
            "is_anomalous": False,
        }
    }


def test_time_series_drops_rows_after_as_of(config, ctx):
    as_of_epoch = int(parse_ts(ctx.as_of_ts).timestamp())
    fetcher = FakeFetcher({
        "/trades": {"data": [
            _trade(-30, trader="Old"),
            _trade(10, trader="Future"),
        ]},
        "/ohlcv/": {"data": {"attributes": {"ohlcv_list": [
            [as_of_epoch - 1800, 1, 1.1, 0.9, 1, 100],
            [as_of_epoch - 300, 1, 1.1, 0.9, 1, 100],
        ]}}},
    })
    trades, _ = fetch_trades(ctx, fetcher, _candidate(ctx))
    assert [item["trader"] for item in trades] == ["Old"]

    candles, _ = fetch_ohlcv(ctx, fetcher, _candidate(ctx))
    assert len(candles) == 1
    assert candles[0]["ts"] == as_of_epoch - 1800


def test_btc_regime_reference_is_cached_per_run(config, ctx):
    epoch = int(parse_ts(ctx.as_of_ts).timestamp())
    fetcher = FakeFetcher({"simple/price": {"bitcoin": {
        "usd": 60000, "usd_24h_change": -3.2, "last_updated_at": epoch - 5,
    }}})
    first, _ = fetch_btc(ctx, fetcher)
    second, _ = fetch_btc(ctx, fetcher)
    assert first == second
    assert first["change_24h_pct"] == -3.2
    assert len([call for call in fetcher.calls if "simple/price" in call[1]]) == 1


def test_onchain_flags_snipers_and_leaves_unlabelled_flows_null(config, ctx):
    trades = [_trade(-55, "buy", "Sniper1", 800), _trade(-50, "buy", "Normal", 200)]
    fetcher = FakeFetcher({"/trades": {"data": trades}})
    analysis = OnchainAgent(config).analyse(ctx, fetcher, _candidate(ctx))
    assert analysis.verdict == "fail" and analysis.code == "ONCHAIN_CONCENTRATION"
    assert analysis.fields["sniper_share_pct"] == 100.0
    assert analysis.fields["smart_money_net_usd"] is None
    smart = [item for item in analysis.records if item["field"] == "smart_money_net_usd"]
    assert smart and smart[-1]["null_reason"] == "no_data"


def test_market_flags_round_volume_wash(config, ctx):
    trades = [_trade(-20 - index, "buy", f"T{index}", 100.0) for index in range(6)]
    fetcher = FakeFetcher({"/trades": {"data": trades}})
    analysis = MarketAgent(config).analyse(ctx, fetcher, _candidate(ctx))
    assert analysis.verdict == "fail" and analysis.code == "MARKET_QUALITY"
    assert analysis.fields["wash_volume_pct"] == 100.0
    assert analysis.fields["exit_slippage_sell_pct"] == 1.9608


def test_technical_flags_late_pump_and_btc_regime(config, ctx):
    epoch = int(parse_ts(ctx.as_of_ts).timestamp())
    candles = [
        [epoch - 900 * (12 - index), 1, 1 + index / 100, 1, 1 + index / 100, 100]
        for index in range(13)
    ]
    fetcher = FakeFetcher({
        "/ohlcv/": {"data": {"attributes": {"ohlcv_list": candles}}},
        "simple/price": {"bitcoin": {
            "usd": 60000, "usd_24h_change": -3.2, "last_updated_at": epoch - 5,
        }},
    })
    analysis = TechnicalAgent(config).analyse(ctx, fetcher, _candidate(ctx))
    assert analysis.verdict == "fail" and analysis.code == "LATE_PUMP"
    assert analysis.fields["pump_duration_min"] >= 120
    assert analysis.fields["btc_regime"] == "risk_off"
    btc_record = [item for item in analysis.records if item["field"] == "btc_24h_change_pct"][-1]
    assert btc_record["source"] == "coingecko"


def test_technical_handles_too_few_candles(config, ctx):
    epoch = int(parse_ts(ctx.as_of_ts).timestamp())
    fetcher = FakeFetcher({
        "/ohlcv/": {"data": {"attributes": {"ohlcv_list": [[epoch - 1200, 1, 1.1, 0.9, 1.0, 10]]}}},
        "simple/price": {"bitcoin": {
            "usd": 60000, "usd_24h_change": 0.5, "last_updated_at": epoch - 5,
        }},
    })
    analysis = TechnicalAgent(config).analyse(ctx, fetcher, _candidate(ctx))
    assert analysis.verdict == "unknown" and analysis.code == "NO_DATA"
    assert analysis.fields["btc_24h_change_pct"] == 0.5
    assert analysis.fields["price_vs_vwap"] is None and analysis.fields["rsi_1h"] is None
    assert analysis.fields["btc_regime"] is None


def test_narrative_uses_only_dated_operator_catalysts(config, ctx):
    agent = NarrativeAgent(config)
    fetcher = FakeFetcher({})
    path = config.path("agents.narrative.catalyst_dir") / "solana_Candidate111111.json"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "listing", "ts": _iso(ctx.as_of_ts, 30)}), encoding="utf-8")
    future = agent.analyse(ctx, fetcher, _candidate(ctx))
    assert future.fields["catalyst_ts"] is None
    assert any("later than as_of_ts" in item for item in future.reasons)

    path.write_text(json.dumps({"type": "listing", "ts": _iso(ctx.as_of_ts, -30)}), encoding="utf-8")
    past = agent.analyse(ctx, fetcher, _candidate(ctx))
    assert past.fields["catalyst_type"] == "listing"
    assert past.fields["narrative_score"] >= 35


def test_social_is_null_without_a_sample_and_flags_bots(config, ctx):
    agent = SocialAgent(config)
    fetcher = FakeFetcher({})
    empty = agent.analyse(ctx, fetcher, _candidate(ctx))
    assert empty.verdict == "unknown" and empty.code == "NO_DATA"
    assert empty.fields["bot_score"] is None

    directory = config.path("agents.social.sample_dir")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "solana_Candidate111111.jsonl"
    path.write_text(
        "\n".join(json.dumps({
            "ts": _iso(ctx.as_of_ts, -40 + index),
            "author": "bot_12345",
            "text": "moon",
        }) for index in range(10)),
        encoding="utf-8",
    )
    flagged = agent.analyse(ctx, fetcher, _candidate(ctx))
    assert flagged.verdict == "fail" and flagged.code == "SOCIAL_BOT_LIKE"
    assert flagged.fields["unique_authors_ratio"] == 0.1
    assert flagged.fields["sentiment_score"] == 100.0


def test_signals_veto_fail_verdicts(config, ctx):
    token = "solana:Candidate111111"
    passing = {
        "symbol": "TEST", "chain": "solana", "liquidity_usd": 10000,
        "security_verdict": "pass", "onchain_verdict": "pass", "market_verdict": "pass",
        "technical_verdict": "pass", "narrative_verdict": "watch", "social_verdict": "unknown",
        "fundamental_verdict": "pass",
        "reasons": "[]", "source": "dexscreener", "observed_ts": ctx.as_of_ts,
    }
    results = {
        name: ([{**passing, "token_id": token, f"{name}_verdict": verdict}], [])
        for name, verdict in (
            ("security", "pass"), ("onchain", "pass"), ("market", "pass"),
            ("technical", "pass"), ("narrative", "watch"), ("social", "unknown"),
            ("fundamental", "pass"),
        )
    }
    signals = build_signals(ctx, results)
    assert len(signals) == 1
    assert signals[0]["score"] == 81
    assert signals[0]["rule_status"] == "experimental"
    assert signals[0]["unvalidated_rules"] is True
    assert signals[0]["disclaimer"] == "not financial advice"

    failed = {**passing, "token_id": token, "security_verdict": "fail"}
    results["security"] = ([], [failed])
    assert build_signals(ctx, results) == []
