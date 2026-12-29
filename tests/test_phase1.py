import csv
import json
from datetime import timedelta
from pathlib import Path

from conftest import FakeFetcher
from phase1.collector import Collector
from phase1.security import SecurityAnalyzer
from phase1.telegram import TelegramBot
from phase1.util import parse_ts
from phase1.runner import run_once


def _rows(path: Path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _ms(ts: str):
    return int(parse_ts(ts).timestamp() * 1000)


def _pair(address, created_ms, liquidity=10000, symbol="TEST", dex="pump"):
    return {
        "chainId": "solana",
        "dexId": dex,
        "pairAddress": "Pair111",
        "baseToken": {"address": address, "symbol": symbol, "name": "Test Token"},
        "priceUsd": "0.001",
        "volume": {"h24": 50000},
        "liquidity": {"usd": liquidity},
        "pairCreatedAt": created_ms,
    }


def test_collector_keeps_ages_and_rejects_old_tokens(config, ctx):
    as_of = ctx.as_of_ts
    good_created = _ms(_datetime_iso(as_of, minutes=-60))
    old_created = _ms(_datetime_iso(as_of, days=-100))
    responses = {
        "token-profiles/latest/v1": [
            {"chainId": "solana", "tokenAddress": "AbCdEfGhij111"},
            {"chainId": "solana", "tokenAddress": "OldToken222222"},
            {"chainId": "solana", "tokenAddress": "base_ignored"},
        ],
        "tokens/v1/solana/": [
            _pair("AbCdEfGhij111", good_created),
            _pair("OldToken222222", old_created),
        ],
        "new_pools": {"data": []},
    }
    fetcher = FakeFetcher(responses)
    approved, rejected = Collector(config).run(ctx, fetcher)
    directory = config.path("storage.root") / "collector"

    assert {row["token_id"] for row in approved} == {"solana:AbCdEfGhij111"}
    assert any(row["reason_code"] == "TOO_OLD" for row in rejected)
    assert any(row["reason_code"] == "TOO_YOUNG" for row in rejected) is False
    assert len(_rows(directory / "approved.csv")) == 1
    assert len(_rows(directory / "rejected.csv")) == len(rejected)

    raw = [json.loads(line) for line in (directory / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
    assert raw
    for record in raw:
        assert record["source"] in {"dexscreener", "geckoterminal"}
        assert record["as_of_ts"] == as_of
        assert record["observed_ts"] <= as_of
        assert "field" in record and "value" in record


def _datetime_iso(ts: str, *, minutes=0, days=0):
    return (parse_ts(ts) + timedelta(minutes=minutes, days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_security_flags_honeypot_with_provenance(config, ctx):
    candidate = {
        "token_id": "base:0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "chain": "base",
        "address": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "source": "dexscreener",
        "observed_ts": ctx.as_of_ts,
    }
    security_data = {
        "is_honeypot": "1", "is_open_source": "1", "is_mintable": "0",
        "owner_address": "0xowner",
        "holders": [{"address": "0xowner", "percent": 0.3, "tag": "Deployer"}],
        "lp_holders": [{"percent": 0.5, "is_locked": "1", "locked_detail": [{"end_time": 2000000000}]}],
        "buy_tax": "0", "sell_tax": "0",
    }
    fetcher = FakeFetcher({
        "token_security/8453": {"code": 0, "result": {
            "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa": security_data,
        }},
    })
    approved, rejected = SecurityAnalyzer(config).run(ctx, fetcher, [candidate])

    assert not approved
    assert rejected[0]["reason_code"] == "HONEYPOT"
    raw = [json.loads(line) for line in (config.path("storage.root") / "security" / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
    honeypot = [record for record in raw if record["field"] == "is_honeypot"][0]
    assert honeypot["value"] is True
    assert honeypot["source"] == "goplus"
    assert honeypot["observed_ts"] == ctx.as_of_ts
    assert honeypot["raw_hash"] == "sha256:test"


def test_security_passes_clean_evm_token(config, ctx):
    candidate = {
        "token_id": "bsc:0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "chain": "bsc", "address": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "source": "dexscreener", "observed_ts": ctx.as_of_ts,
    }
    security_data = {
        "is_honeypot": "0", "is_open_source": "1", "is_mintable": "0", "owner_address": "",
        "holders": [{"address": "0xdead", "percent": 0.2}],
        "lp_holders": [{"percent": 0.8, "is_locked": "1", "locked_detail": [{"end_time": 2000000000}]}],
        "buy_tax": "0", "sell_tax": "0",
    }
    fetcher = FakeFetcher({"token_security/56": {"code": 0, "result": {
        "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb": security_data,
    }}})
    approved, rejected = SecurityAnalyzer(config).run(ctx, fetcher, [candidate])
    assert len(approved) == 1 and not rejected
    assert approved[0]["security_verdict"] == "pass"
    assert approved[0]["mint_authority_revoked"] is True


def test_telegram_allowlist_and_pause(config):
    bot = TelegramBot(config)
    assert bot.handle_update({"message": {"chat": {"id": 999}, "text": "/status"}}) == []
    reply = bot.handle_update({"message": {"chat": {"id": 123}, "text": "/status"}})
    assert len(reply) == 1 and "Mode: RESEARCH" in reply[0][1]
    assert "not financial advice" in reply[0][1].lower()
    bot.handle_update({"message": {"chat": {"id": 123}, "text": "/pause"}})
    assert bot.state_path.is_file()
    paused = bot.handle_update({"message": {"chat": {"id": 123}, "text": "/signals"}})
    assert "paused" in paused[0][1]


def test_run_once_writes_expected_files(config, ctx):
    as_of = ctx.as_of_ts
    created = _ms(_datetime_iso(as_of, minutes=-90))
    security_data = {
        "mintable": {"status": "0"},
        "creator": {"address": "AbCdEfGhij111"},
        "holders": [
            {"token_account": "SomeHolder999", "percent": 18},
            {"token_account": "AbCdEfGhij111", "percent": 3},
        ],
        "lp_holders": [{"percent": 70, "is_locked": "1", "locked_detail": [{"end_time": 2000000000}]}],
        "non_transferable": "0",
    }
    trades = [
        {
            "attributes": {
                "block_timestamp": _datetime_iso(as_of, minutes=-30 - index),
                "kind": "buy" if index % 3 else "sell",
                "volume_in_usd": str(volume),
                "tx_from_address": f"Trader{index}",
                "from_token_address": "AbCdEfGhij111" if index % 3 == 0 else "So1111111111",
                "to_token_address": "So1111111111" if index % 3 == 0 else "AbCdEfGhij111",
                "price_from_in_usd": "0.0011",
                "price_to_in_usd": "0.001",
                "is_anomalous": False,
            },
        }
        for index, volume in enumerate([123.45, 251.67, 99.12, 340.55, 77.89, 410.23, 155.67, 288.91, 65.43])
    ]
    base_epoch = int(parse_ts(as_of).timestamp())
    candles = [
        [
            base_epoch - 900 * (30 - index),
            0.001,
            0.00105 if index % 2 else 0.00102,
            0.00098,
            0.001 if index % 2 else 0.00099,
            1000 + index,
        ]
        for index in range(30)
    ]
    fetcher = FakeFetcher({
        "token-profiles/latest/v1": [{"chainId": "solana", "tokenAddress": "AbCdEfGhij111"}],
        "tokens/v1/solana/": [_pair("AbCdEfGhij111", created)],
        "new_pools": {"data": []},
        "solana/token_security": {"code": 0, "result": {"AbCdEfGhij111": security_data}},
        "/trades": {"data": trades},
        "/ohlcv/": {"data": {"attributes": {"ohlcv_list": candles}}},
        "simple/price": {"bitcoin": {
            "usd": 60000, "usd_24h_change": 0.2, "last_updated_at": base_epoch - 10,
        }},
    })
    summary = run_once(config, now=parse_ts(as_of) + timedelta(minutes=1), fetcher=fetcher)
    root = config.path("storage.root")

    assert summary["collector"]["approved"] == 1
    assert summary["security"]["approved"] == 1
    assert summary["signals"] == 1
    for relative in (
        "collector/approved.csv", "collector/rejected.csv", "collector/raw.jsonl",
        "security/approved.csv", "security/rejected.csv", "security/raw.jsonl",
        "onchain/approved.csv", "onchain/rejected.csv", "onchain/raw.jsonl",
        "market/approved.csv", "market/rejected.csv", "market/raw.jsonl",
        "technical/approved.csv", "technical/rejected.csv", "technical/raw.jsonl",
        "narrative/approved.csv", "narrative/rejected.csv", "narrative/raw.jsonl",
        "social/approved.csv", "social/rejected.csv", "social/raw.jsonl",
        "signals/signals.jsonl", "state/last_run.json",
    ):
        assert (root / relative).is_file(), relative
    assert (root / "runs" / summary["run_id"] / "manifest.json").is_file()

    signal = json.loads((root / "signals" / "signals.jsonl").read_text(encoding="utf-8").strip())
    assert signal["disclaimer"] == "not financial advice"
    assert signal["unvalidated_rules"] is True
    assert signal["verdicts"]["security"] == "pass"
    assert signal["max_size_usd"] == 200.0


def test_goplus_code_one_is_success(config, ctx):
    from phase1.sources import fetch_goplus

    address = "AbCdEfGhij111"
    fetcher = FakeFetcher({
        "solana/token_security": {
            "code": 1, "message": "OK",
            "result": {address: {"mintable": {"status": "0"}, "non_transferable": "0"}},
        },
    })
    data, result = fetch_goplus(ctx, fetcher, {"chain": "solana", "address": address})
    assert result.ok and result.error is None
    assert data["data"]["mintable"]["status"] == "0"
    assert data["data"]["non_transferable"] == "0"


def test_security_caches_records_for_the_same_run(config, ctx):
    address = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    clean = {
        "is_honeypot": "0", "is_open_source": "1", "is_mintable": "0", "owner_address": "",
        "holders": [{"address": "0xdead", "percent": 0.2}],
        "lp_holders": [{"percent": 0.8, "is_locked": "1", "locked_detail": [{"end_time": 2000000000}]}],
        "buy_tax": "0", "sell_tax": "0",
    }
    fetcher = FakeFetcher({"token_security/56": {"code": 1, "message": "OK", "result": {address: clean}}})
    candidate = {"token_id": f"bsc:{address}", "chain": "bsc", "address": address, "observed_ts": ctx.as_of_ts}
    approved, rejected = SecurityAnalyzer(config).run(ctx, fetcher, [candidate])
    assert len(approved) == 1 and not rejected
    calls_after_security = len(fetcher.calls)
    from phase1.sources import fetch_goplus

    data, result = fetch_goplus(ctx, fetcher, candidate)
    assert data["data"]["is_honeypot"] == "0"
    assert result.ok and len(fetcher.calls) == calls_after_security


def test_run_once_checks_security_only_on_shortlist(config, ctx, monkeypatch):
    # Six fresh tokens; runtime.max_tokens_per_run=5 means GoPlus is asked about 5, not 6.
    tokens = [f"Tok{i:028d}" for i in range(1, 7)]
    def pool(token, liquidity):
        return {
            "id": f"solana_{token}", "type": "pool",
            "attributes": {"address": f"Pool{token}", "pool_created_at": "2026-12-18T12:00:00Z",
                           "reserve_in_usd": liquidity, "volume_usd": {"h24": "50000"},
                           "base_token_price_usd": "0.01"},
            "relationships": {"base_token": {"data": {"type": "token", "id": f"solana_{token}"}},
                              "dex": {"data": {"type": "dex", "id": "dex1"}}},
        }
    pools = [pool(tokens[i], str(100000 + i)) for i in range(6)]
    included = []
    for i, token in enumerate(tokens):
        included.append({"type": "token", "id": f"solana_{token}", "attributes": {"address": token, "symbol": f"T{i}", "name": f"Token {i}"}})
    included.append({"type": "dex", "id": "dex1", "attributes": {"name": "Raydium"}})
    fetcher = FakeFetcher({
        "token-profiles/latest/v1": [], "new_pools": {"data": []},
        "networks/solana/trending_pools": {"data": pools, "included": included},
    })
    config.data["chains"] = ["solana"]
    config.data["runtime"]["max_tokens_per_run"] = 5
    for name in ("market", "onchain", "technical", "narrative", "social", "fundamental",
                 "exit_strategist", "capital_manager", "strategy", "reporter", "llm_analyst"):
        config.data["agents"]["enabled"][name] = False
    calls: list[list[str]] = []

    def fake_phase2(ctx_, fetcher_, candidates):
        calls.append([c["token_id"] for c in candidates])
        return {}

    monkeypatch.setattr("phase1.runner.run_phase2", fake_phase2)
    from phase1.runner import run_once
    from phase1.util import parse_ts
    from datetime import timedelta

    summary = run_once(config, now=parse_ts(ctx.as_of_ts) + timedelta(minutes=1), fetcher=fetcher)
    assert summary["collector"]["approved"] == 6
    assert summary["security"]["approved"] + summary["security"]["rejected"] == 5
    assert len(calls) == 1 and len(calls[0]) == 5
