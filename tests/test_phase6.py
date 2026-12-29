import copy
import json
from pathlib import Path

from conftest import FakeFetcher
from phase1.collector import Collector
from phase2.fundamental import FundamentalAgent
from phase5.reporter import Reporter
from phase6.analyst import LLMAnalyst, build_prompt, parse_thesis
from phase6.llm import LLMClient


def _rows(path: Path):
    import csv
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _candidate(ctx, **extra):
    base = {
        "token_id": "solana:Candidate111111",
        "chain": "solana",
        "address": "Candidate111111",
        "pair_address": "Pair111",
        "symbol": "PEPEAI",
        "name": "Pepe AI",
        "liquidity_usd": 100000,
        "price_usd": 0.001,
        "first_seen_ts": "2026-12-19T10:00:00Z",
        "source": "dexscreener",
        "observed_ts": ctx.as_of_ts,
    }
    base.update(extra)
    return base


def _pair(info=None, base_address="Candidate111111", liquidity=100000.0):
    return {
        "chainId": "solana",
        "dexId": "raydium",
        "pairAddress": "Pair111",
        "baseToken": {"address": base_address, "symbol": "PEPEAI", "name": "Pepe AI"},
        "liquidity": {"usd": liquidity},
        "info": info or {},
    }


def _gt_token(**attrs):
    return {"data": {"id": "solana_Candidate111111", "type": "token", "attributes": attrs}}


def _pool(address, created, liquidity="100000", symbol="TOK", name="Token"):
    return {
        "data": [{
            "id": f"solana_{address}",
            "type": "pool",
            "attributes": {
                "address": f"Pool{address}",
                "pool_created_at": created,
                "reserve_in_usd": liquidity,
                "volume_usd": {"h24": "50000"},
                "base_token_price_usd": "0.01",
            },
            "relationships": {
                "base_token": {"data": {"type": "token", "id": f"solana_{address}"}},
                "dex": {"data": {"type": "dex", "id": "dex1"}},
            },
        }],
        "included": [
            {"type": "token", "id": f"solana_{address}",
             "attributes": {"address": address, "symbol": symbol, "name": name}},
            {"type": "dex", "id": "dex1", "attributes": {"name": "Raydium"}},
        ],
    }


# ---------------------------------------------------------------- fundamental


def test_fundamental_agent_scores_verified_presence(config, ctx):
    info = {
        "websites": [{"url": "https://pepe.ai"}, {"url": "https://github.com/pepe/pepe"}],
        "socials": [
            {"type": "twitter", "url": "https://x.com/pepe"},
            {"type": "telegram", "url": "https://t.me/pepe"},
            {"type": "discord", "url": "https://discord.gg/pepe"},
        ],
    }
    fetcher = FakeFetcher({
        "tokens/v1/solana/Candidate111111": [_pair(info)],
        "networks/solana/tokens/Candidate111111": _gt_token(
            coingecko_coin_id="pepe", total_supply="1000000",
            market_cap_usd="100000", fdv_usd="120000",
        ),
        "api.github.com/repos/pepe/pepe": {
            "stargazers_count": 120, "pushed_at": "2026-12-01T00:00:00Z", "archived": False,
        },
    })
    approved, rejected = FundamentalAgent(config).run(ctx, fetcher, [_candidate(ctx)])
    assert len(approved) == 1 and not rejected
    row = approved[0]
    assert row["fundamental_verdict"] == "pass"
    assert row["fundamental_score"] == 100.0
    assert row["fdv_to_market_cap"] == 1.2
    assert row["github_stars"] == 120.0
    assert row["github_archived"] is False
    assert row["vesting_known"] is None and row["audit_known"] is None
    assert "no_free_source" in row["reasons"]

    root = config.path("storage.root")
    for name in ("approved.csv", "rejected.csv", "raw.jsonl"):
        assert (root / "fundamental" / name).is_file()
    csv_rows = _rows(root / "fundamental" / "approved.csv")
    assert csv_rows[0]["fundamental_verdict"] == "pass" and csv_rows[0]["fundamental_score"] == "100.0"
    raw = [json.loads(line) for line in (root / "fundamental" / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
    vesting = [item for item in raw if item.get("field") == "vesting_known"]
    assert vesting and vesting[0]["value"] is None and vesting[0]["null_reason"] == "no_free_source"


def test_fundamental_agent_is_watch_not_fail_when_thin(config, ctx):
    fetcher = FakeFetcher({
        "tokens/v1/solana/Candidate111111": [_pair({})],
        "networks/solana/tokens/Candidate111111": None,
    })
    approved, rejected = FundamentalAgent(config).run(ctx, fetcher, [_candidate(ctx)])
    assert len(approved) == 1 and not rejected
    row = approved[0]
    assert row["fundamental_verdict"] == "watch"
    assert row["fundamental_score"] == 0.0
    assert row["coingecko_listed"] is None and row["market_cap_usd"] is None
    assert "DATA" not in (row.get("reason_code") or "")


def test_fundamental_agent_unknown_when_sources_missing(config, ctx):
    fetcher = FakeFetcher({})
    approved, rejected = FundamentalAgent(config).run(ctx, fetcher, [_candidate(ctx)])
    assert not approved and len(rejected) == 1
    assert rejected[0]["fundamental_verdict"] == "unknown"
    assert rejected[0]["reason_code"] == "DATA_INCOMPLETE"
    assert rejected[0]["fundamental_score"] is None


def test_fundamental_agent_rejects_mismatched_base_token(config, ctx):
    fetcher = FakeFetcher({
        "tokens/v1/solana/Candidate111111": [_pair({}, base_address="OtherToken")],
        "networks/solana/tokens/Candidate111111": None,
    })
    approved, rejected = FundamentalAgent(config).run(ctx, fetcher, [_candidate(ctx)])
    assert not approved and rejected[0]["fundamental_verdict"] == "unknown"


# ------------------------------------------------------------ established set


def test_established_universe_accepts_old_trending_and_keeps_new_cap(config, ctx):
    config.data["chains"] = ["solana"]
    fetcher = FakeFetcher({
        "token-profiles/latest/v1": [],
        "new_pools": {"data": []},
        "networks/solana/trending_pools": {
            "data": [
                _pool("Old111", "2026-11-19T12:00:00Z")["data"][0],              # 30 days -> established
                _pool("LowLiq", "2026-11-19T12:00:00Z", liquidity="1000")["data"][0],  # below 50k -> reject
                _pool("Ancient", "2020-12-19T12:00:00Z")["data"][0],            # > 5 years -> reject
                _pool("Fresh111", "2026-12-18T12:00:00Z")["data"][0],           # 1 day -> new-token path
            ],
            "included": [
                {"type": "token", "id": "solana_Old111", "attributes": {"symbol": "OLD", "name": "Old"}},
                {"type": "token", "id": "solana_LowLiq", "attributes": {"symbol": "LOW", "name": "Low"}},
                {"type": "token", "id": "solana_Ancient", "attributes": {"symbol": "ANC", "name": "Ancient"}},
                {"type": "token", "id": "solana_Fresh111", "attributes": {"symbol": "NEW", "name": "Fresh"}},
                {"type": "dex", "id": "dex1", "attributes": {"name": "Raydium"}},
            ],
        },
    })
    approved, rejected = Collector(config).run(ctx, fetcher)
    by_id = {row["token_id"]: row for row in approved}
    assert by_id["solana:Old111"]["universe"] == "established"
    assert by_id["solana:Fresh111"]["universe"] == "new"
    assert "solana:LowLiq" not in by_id and "solana:Ancient" not in by_id
    reasons = {row["token_id"]: row["reason_code"] for row in rejected}
    assert reasons["solana:LowLiq"] == "LIQUIDITY_BELOW_MIN"
    assert reasons["solana:Ancient"] == "TOO_OLD"

    columns = _rows(config.path("storage.root") / "collector" / "approved.csv")
    assert {row["universe"] for row in columns if row["token_id"] in {"solana:Old111", "solana:Fresh111"}} == {"established", "new"}


# ---------------------------------------------------------------------- LLM


GOOD_THESIS = {
    "thesis": "Evidence shows a healthy liquidity profile but risks remain.",
    "entry_conditions": ["score above threshold"],
    "invalidation_conditions": ["liquidity drops below 20k"],
    "risks": ["thin history"],
    "confidence_0_100": 55,
    "evidence_refs": ["score", "features", "risks"],
}


def _enable_llm(config, **extra):
    llm = config.data.setdefault("llm", {})
    llm.update({"enabled": True, "provider": "ollama", "base_url": "http://ollama.test",
                "model": "test-model", "cache_dir": "state/llm_cache"})
    llm.update(extra)


def _signal(ts, score=80):
    return {
        "run_id": "run-1", "as_of_ts": ts, "token_id": "solana:Candidate111111",
        "chain": "solana", "symbol": "PEPEAI", "score": score, "rule_status": "experimental",
        "verdicts": {"security": "pass", "market": "pass", "technical": "pass"},
        "matched_rule_ids": [], "reasons": ["reason one (dexscreener, ts)"], "risks": ["late pump (ts)"],
        "features": {"price_usd": 0.001, "liquidity_usd": 100000, "rsi_1h": 55, "invented": 1},
    }


def _card():
    return {"strategy_id": "strat-v1-abc", "status": "experimental", "strategy_hash": "sha256:abc"}


def test_llm_prompt_contains_only_whitelisted_evidence_fields():
    prompt = build_prompt(_signal("2026-12-19T12:00:00Z"), _card())
    assert "invented" not in prompt
    assert "price_usd" in prompt and "liquidity_usd" in prompt
    assert "strat-v1-abc" in prompt


def test_parse_thesis_validates_schema_and_refs():
    parsed, code = parse_thesis(json.dumps(GOOD_THESIS))
    assert code is None and parsed["confidence_0_100"] == 55
    assert parsed["evidence_refs"] == ["features", "risks", "score"]
    empty_entry = {**GOOD_THESIS, "entry_conditions": []}
    parsed_empty, code_empty = parse_thesis(json.dumps(empty_entry))
    assert code_empty is None and parsed_empty["entry_conditions"] == []

    assert parse_thesis("not json")[1] == "LLM_BAD_JSON"
    assert parse_thesis(json.dumps({"thesis": "x"}))[1] == "LLM_INVALID_SCHEMA"
    bad_ref = {**GOOD_THESIS, "evidence_refs": ["made_up"]}
    assert parse_thesis(json.dumps(bad_ref))[1] == "LLM_UNKNOWN_EVIDENCE_REF"
    no_invalidation = {**GOOD_THESIS, "invalidation_conditions": []}
    assert parse_thesis(json.dumps(no_invalidation))[1] == "LLM_INVALID_SCHEMA"
    too_high = {**GOOD_THESIS, "confidence_0_100": 150}
    assert parse_thesis(json.dumps(too_high))[1] == "LLM_INVALID_SCHEMA"


def test_llm_analyst_writes_thesis_without_touching_scores_or_hash(config, ctx):
    _enable_llm(config)
    calls = []

    def transport(url, headers, payload, timeout):
        calls.append((url, headers, payload))
        assert payload["format"] == "json" and payload["options"]["temperature"] == 0
        return {"message": {"content": json.dumps(GOOD_THESIS)}}

    signal = _signal(ctx.as_of_ts)
    before = copy.deepcopy(signal)
    card = _card()
    analyst = LLMAnalyst(config, LLMClient(config, transport=transport))
    approved, rejected = analyst.run(ctx, [signal], card)

    assert len(approved) == 1 and not rejected
    row = approved[0]
    assert row["llm_verdict"] == "ok" and row["llm_status"] == "ok"
    assert row["source"] == "llm:ollama" and row["llm_model"] == "test-model"
    assert row["confidence_0_100"] == 55
    assert "not used in score, veto or strategy hash" in row["reasons"]
    assert signal == before and card == _card()
    assert len(calls) == 1 and calls[0][0] == "http://ollama.test/api/chat"
    assert "Authorization" not in calls[0][1]

    root = config.path("storage.root")
    theses = [json.loads(line) for line in (root / "llm_analyst" / "theses.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(theses) == 1
    assert theses[0]["text_only"] is True and theses[0]["strategy_hash"] == "sha256:abc"
    assert theses[0]["run_id"] == ctx.run_id and theses[0]["thesis"] == GOOD_THESIS["thesis"]
    for name in ("approved.csv", "rejected.csv", "raw.jsonl"):
        assert (root / "llm_analyst" / name).is_file()


def test_llm_analyst_rejects_invalid_answer_and_stores_reason(config, ctx):
    _enable_llm(config)
    bad = {**GOOD_THESIS, "evidence_refs": ["made_up"]}

    def transport(url, headers, payload, timeout):
        return {"message": {"content": json.dumps(bad)}}

    approved, rejected = LLMAnalyst(config, LLMClient(config, transport=transport)).run(
        ctx, [_signal(ctx.as_of_ts)], _card(),
    )
    assert not approved and len(rejected) == 1
    assert rejected[0]["reason_code"] == "LLM_UNKNOWN_EVIDENCE_REF"
    assert rejected[0]["thesis"] is None
    root = config.path("storage.root")
    assert not (root / "llm_analyst" / "theses.jsonl").exists()


def test_llm_failure_is_a_value_not_an_exception(config, ctx):
    _enable_llm(config)

    def transport(url, headers, payload, timeout):
        raise OSError("connection refused")

    approved, rejected = LLMAnalyst(config, LLMClient(config, transport=transport)).run(
        ctx, [_signal(ctx.as_of_ts)], _card(),
    )
    assert not approved and len(rejected) == 1
    assert rejected[0]["reason_code"] == "LLM_UNAVAILABLE"
    assert rejected[0]["llm_verdict"] == "fail"


def test_llm_disabled_writes_standard_files_and_calls_nothing(config, ctx):
    def transport(url, headers, payload, timeout):
        raise AssertionError("must not be called when llm.enabled is false")

    approved, rejected = LLMAnalyst(config, LLMClient(config, transport=transport)).run(
        ctx, [_signal(ctx.as_of_ts)], _card(),
    )
    assert not approved and len(rejected) == 1
    assert rejected[0]["reason_code"] == "LLM_DISABLED"
    root = config.path("storage.root")
    for name in ("approved.csv", "rejected.csv", "raw.jsonl"):
        assert (root / "llm_analyst" / name).is_file()


def test_llm_analyst_only_analyses_top_n_signals(config, ctx):
    _enable_llm(config, top_n=1)

    def transport(url, headers, payload, timeout):
        return {"message": {"content": json.dumps(GOOD_THESIS)}}

    signals = [
        {**_signal(ctx.as_of_ts), "token_id": "solana:Low", "symbol": "LOW", "score": 55},
        {**_signal(ctx.as_of_ts), "token_id": "solana:High", "symbol": "HIGH", "score": 90},
    ]
    approved, rejected = LLMAnalyst(config, LLMClient(config, transport=transport)).run(ctx, signals, _card())
    assert len(approved) == 1 and approved[0]["token_id"] == "solana:High"
    assert not rejected


def test_llm_client_caches_answer_and_never_writes_secret(config, ctx, monkeypatch):
    _enable_llm(config, provider="openai_compatible", openai_compatible={
        "base_url": "https://api.example.test/v1", "model": "free-model", "api_key_env": "TEST_LLM_KEY",
    })
    monkeypatch.setenv("TEST_LLM_KEY", "super-secret-value")
    calls = []

    def transport(url, headers, payload, timeout):
        calls.append((url, dict(headers), payload))
        return {"choices": [{"message": {"content": json.dumps(GOOD_THESIS)}}]}

    client = LLMClient(config, transport=transport)
    first = client.generate("system", "prompt")
    second = client.generate("system", "prompt")
    assert first.ok and first.cached is False
    assert second.ok and second.cached is True
    assert len(calls) == 1
    url, headers, payload = calls[0]
    assert url == "https://api.example.test/v1/chat/completions"
    assert headers["Authorization"] == "Bearer super-secret-value"
    assert payload["response_format"] == {"type": "json_object"}

    cache_dir = config.path("storage.root") / "state" / "llm_cache"
    files = list(cache_dir.glob("*.json"))
    assert len(files) == 1
    content = files[0].read_text(encoding="utf-8")
    assert "super-secret-value" not in content and GOOD_THESIS["thesis"] in content


def test_reporter_renders_llm_view_as_text_only(config, ctx):
    _enable_llm(config)

    def transport(url, headers, payload, timeout):
        return {"message": {"content": json.dumps(GOOD_THESIS)}}

    signal = _signal(ctx.as_of_ts)
    LLMAnalyst(config, LLMClient(config, transport=transport)).run(ctx, [signal], _card())
    Reporter(config).run(ctx, [signal], _card(), {"exit_strategist": ([], []), "capital_manager": ([], [])})
    report = config.path("storage.root") / "reporter" / "reports" / f"report-{ctx.run_id}.en.md"
    text = report.read_text(encoding="utf-8")
    assert GOOD_THESIS["thesis"] in text
    assert "research text only, not used in scoring" in text
    assert "invalidation: liquidity drops below 20k" in text
