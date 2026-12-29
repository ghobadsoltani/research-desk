# Data schemas (design only)

**Takeaway:** One token identity, one raw datapoint envelope, and one CSV shape for every agent. A value is either sourced and timestamped or `null`. Nothing is invented.

## Token identity

`token_id = "<chain>:<address>"`. Chain is lowercase. EVM addresses are lowercase; Solana addresses keep their original case because base58 is case-sensitive. Example: `solana:9xq...`. Pair-level data also carries `pair_address`.

## Common CSV columns

Every `approved.csv` starts with these columns:

| Column | Type | Notes |
|---|---|---|
| `run_id` | string | `YYYYMMDDTHHMMSSZ` of `as_of_ts` |
| `token_id` | string | `chain:address` |
| `chain` | enum | `solana`, `base`, `bsc` |
| `address` | string | Token contract address |
| `symbol` | string or null | As reported by source |
| `name` | string or null | As reported by source |
| `pair_address` | string or null | Pair where the price was observed |
| `as_of_ts` | ISO-8601 UTC | Run snapshot time; feature cutoff |
| `observed_ts` | ISO-8601 UTC | When the source actually reported it |
| `source` | string | API or dataset name |
| `source_url` | string or null | Exact endpoint or page |

Every `rejected.csv` has the same columns plus:

| Column | Type | Notes |
|---|---|---|
| `reason_code` | enum | Short machine code, e.g. `TOO_OLD`, `HONEYPOT` |
| `reason_detail` | string or null | Human explanation, no secrets |

## raw.jsonl envelope

One line per datapoint, never a whole blob without provenance.

```json
{
  "run_id": "20261219T120000Z",
  "agent": "security",
  "token_id": "solana:9xqexample",
  "as_of_ts": "2026-12-19T12:00:00Z",
  "observed_ts": "2026-12-19T11:58:12Z",
  "source": "goplus",
  "source_url": "https://api.gopluslabs.io/...",
  "field": "is_honeypot",
  "value": false,
  "null_reason": null,
  "http_status": 200,
  "raw_hash": "sha256:..."
}
```

Rules for this envelope:

- `value` is `null` when the source failed or omitted the field. `null_reason` is then one of `api_error`, `no_data`, `timeout`, `unsupported_chain`, `rate_limited`, `no_free_source`, `no_github_link`.
- Any timestamped row used in a decision (a trade or a candle) must be no later than `as_of_ts`; adapters drop later rows. A point-in-time HTTP response records its true fetch time, which may be seconds after `as_of_ts` because the snapshot lag is applied first; it is not rejected for that alone.
- `raw_hash` is a hash of the untouched response, so a datapoint can be audited without keeping the full payload.
- A retry that changes the value creates a new line. Both lines stay.

## Agent-specific columns

Columns below are appended after the common columns. All numeric fields are `null` when unavailable. Phase 2 agent CSVs also end with `<agent>_verdict` (for example `fundamental_verdict`, `technical_verdict`).

### collector

| Column | Meaning |
|---|---|
| `dex`, `liquidity_usd`, `volume_24h_usd`, `price_usd` | Pair metrics as reported |
| `age_min` | Minutes since first seen, from source |
| `ingest_status` | `ok`, `partial`, `dead`, `duplicate` |
| `universe` | `new` (10 minutes–14 days from new-pool sources) or `established` (14 days–5 years from GeckoTerminal trending pools; needs `discovery.established.enabled`) |

Reject codes: `TOO_OLD` (beyond the new-token cap, or beyond `discovery.established.max_age_days` for trending tokens), `TOO_YOUNG` (under 10 minutes), `AGE_UNKNOWN`, `NO_LIQUIDITY_DATA`, `LIQUIDITY_BELOW_MIN` (established token under `discovery.established.min_liquidity_usd`), `DUPLICATE`, `UNSUPPORTED_CHAIN`, `API_ERROR`.

### security

| Column | Meaning |
|---|---|
| `is_honeypot`, `contract_verified` | booleans or null |
| `owner_can_mint`, `mint_authority_revoked` | booleans or null |
| `lp_locked`, `lp_lock_pct`, `lp_unlock_ts` | LP lock state |
| `top10_holder_pct`, `deployer_holder_pct` | Concentration |
| `security_verdict`, `security_score` | `pass`/`watch`/`fail`/`unknown` and 0-100 or null |

Reject codes: `HONEYPOT`, `MINT_ACTIVE`, `LP_UNLOCK_SOON`, `DEPLOYER_DUMP`, `DATA_INCOMPLETE`.

### onchain

| Column | Meaning |
|---|---|
| `trades_observed` | Trades used from GeckoTerminal (never more than the provider's cap) |
| `sniper_wallet_count`, `sniper_share_pct` | Unique buyers and their share of buy volume within `agents.onchain.sniper_window_min` of pair creation |
| `smart_money_wallet_count`, `smart_money_net_usd` | Only from the operator label file; `null` when absent, never inferred |
| `deployer_sells_pct` | Deployer share of observed sell volume; deployer address comes from GoPlus |
| `onchain_verdict` | Verdict enum |
| `reasons` | JSON array, each entry with `source, timestamp` |

### market

| Column | Meaning |
|---|---|
| `wash_trade_score`, `wash_volume_pct` | Share of trades/volume that are round-number, repeated or provider-flagged anomalous |
| `unique_trader_ratio` | Unique `tx_from_address` over total trades |
| `exit_slippage_buy_pct`, `exit_slippage_sell_pct` | `100 * size / (liquidity_usd + size)` at the configured target size; an estimate, not a quote |
| `spread_pct`, `volume_spike_ratio` | Median sell/buy price gap; last hour volume over the 24h hourly average |
| `market_verdict` | Verdict enum |
| `reasons` | JSON array, each entry with `source, timestamp` |

### technical

| Column | Meaning |
|---|---|
| `breakout_detected`, `breakout_level` | Last close versus the prior `agents.technical.breakout_lookback` candle highs |
| `pump_duration_min`, `late_pump_flag` | Length of the current rising-close streak in minutes; flag when at or above `late_pump_after_min` |
| `price_vs_vwap`, `rsi_1h` | Last close versus VWAP; RSI over `rsi_period` candles (4 × 15 min = 1 h by default) |
| `btc_24h_change_pct`, `btc_regime` | CoinGecko BTC 24h change and `risk_on` / `risk_off` / `neutral` / null |
| `technical_verdict` | Verdict enum |
| `reasons` | JSON array, each entry with `source, timestamp` |

### narrative

| Column | Meaning |
|---|---|
| `theme_tags` | JSON array of themes matched in source-reported name/symbol |
| `narrative_score` | `min(100, themes * 35)`, or null when no name/symbol |
| `catalyst_type`, `catalyst_ts` | Operator-supplied catalyst; null when absent or dated after `as_of_ts` |
| `narrative_verdict` | Verdict enum |
| `reasons` | JSON array, each entry with `source, timestamp` |

### social

| Column | Meaning |
|---|---|
| `mentions_observed` | Valid operator-supplied mentions at or before `as_of_ts` |
| `bot_score` | Share of authors with a long numeric handle or five posts in one minute |
| `unique_authors_ratio` | Unique authors over mentions |
| `mention_velocity` | Mentions per hour in the sample window |
| `sentiment_score` | `100 * (positive - negative) / (positive + negative)`, or 0 when no lexicon hit |
| `social_verdict` | Verdict enum |
| `reasons` | JSON array, each entry with `source, timestamp` |

### pattern_miner

`token_id` is the rule id here, not a token address.

| Column | Meaning |
|---|---|
| `rule_id` | Short deterministic hash of feature, operator, threshold and window |
| `feature`, `operator`, `threshold`, `window` | One-line interpretable condition, e.g. `score >= 80` on `72h` |
| `support`, `winner_rate`, `control_rate`, `lift` | Cases satisfying it and winner enrichment |
| `p_value`, `p_adjusted` | One-sided Fisher exact p and Benjamini-Hochberg adjusted p |
| `rule_status` | Always `experimental` at this stage; mined rules never activate themselves |

Reject codes: `NOT_SIGNIFICANT` (adjusted p too high, too little support, or no lift above controls).

### backtest

`token_id` is the rule id here. One row per rule and split.

| Column | Meaning |
|---|---|
| `rule_id`, `split` | Rule and `train` / `validation` / `test` / `recent` slice |
| `trades`, `gross_return_pct`, `net_return_pct`, `win_rate_pct` | After-cost results; `null` when no trades |
| `passed` | True only on the `test` row of a rule that activated |

Reject codes: `VALIDATION_FAILED`, `INSUFFICIENT_TEST_TRADES`, `NEGATIVE_NET_RETURN`, `DECAYED`. A rule becomes `validated` only when validation and test both pass, it is younger than `expire_after_days`, recent return is not below the decay floor, and no operator kill-switch file exists.

### history and rule registry

`history/prices.jsonl` is one price per token per run: `run_id`, `token_id`, `chain`, `ts`, `price_usd`, `source`, `source_url`. A forward outcome stays `null` unless a later price exists near the end of the window.

`state/mined_rules.json` holds all candidate rules and one summary per window. `state/rule_registry.json` holds `active`, `backtest_passed`, `active_rule_ids`, `cost_pct`, `kill_switch`, `splits` and one result per rule with train/validation/test/recent metrics.

### exit_strategist

One row per open paper position. `token_id` is the real token id.

| Column | Meaning |
|---|---|
| `exit_score` | 0-100 pressure score, or `null` when no post-entry evidence exists |
| `exit_action` | `HOLD`, `PARTIAL`, `FULL_SELL` or `EMERGENCY_EXIT` |
| `exit_fraction` | `0` for HOLD, `risk.partial_fraction` for PARTIAL, `1.0` for full or emergency |
| `peak_return_pct`, `current_drawdown_pct` | Peak return since entry; latest price versus that peak |
| `stop_hit`, `tp_hit_count` | Latest price at or below stored stop; number of TP levels the peak reached |
| `emergency_flags` | JSON array of active post-entry flags from operator snapshots in `state/post_entry/` |
| `exit_verdict` | `watch` for HOLD, `fail` for any exit action, `unknown` when there is no data |
| `reasons` | JSON array; every entry names the source and time |

Reject code: `NO_DATA` (no post-entry signal, price or flag). Score weights are under `risk.exit_weights`, thresholds under `risk.exit_thresholds`; any emergency flag overrides the weighted sum.

### capital_manager

One row per operator buy intent from `state/buy_requests.jsonl`.

| Column | Meaning |
|---|---|
| `requested_usd` | Operator buy amount; never larger than the plan |
| `max_size_usd` | `min(request, liquidity cap, remaining daily budget)` |
| `entry_ref_price_usd` | Reference price from the signal features |
| `stop_price_usd` | `entry_ref_price_usd * (1 - risk.stop.initial_stop_pct / 100)`, rounded |
| `tp_ladder` | JSON list of `{fraction, target_pct, price_usd}` |
| `trailing_trigger_pct`, `trailing_stop_pct` | Copied from `risk.stop` as explicit plan values |
| `remaining_daily_budget_usd` | Daily loss budget minus today's realized losses and open risk at stop |
| `realized_pnl_usd` | `null` on a new plan; realized PnL lives on SELL ledger events |
| `capital_verdict` | `pass` when a plan was produced, `fail` when rejected |
| `reasons` | JSON array; every entry names the source and time |

Reject codes: `INVALID_AMOUNT`, `NO_SIGNAL`, `KILL_SWITCH_ACTIVE`, `BELOW_SIGNAL_THRESHOLD`, `NO_PRICE`, `RISK_BUDGET_EXHAUSTED`, `STOP_LOWER_DENIED`.

### strategy

The strategy card JSON also carries a `forecast` block (method, enabled, reference_universe, peak_window, lookback_days, min_cases, calibration_min_cases, targets, exit_deadline_percentile, experimental). It is part of the hashed decision payload, so changing a forecast target changes the strategy hash and increments the version.

`token_id` is the strategy id here. One card is kept at `data/strategy/strategy_card.json`, with a readable copy at `data/strategy/STRATEGY.md`.

| Column | Meaning |
|---|---|
| `strategy_id` | `strat-v<version>-<first 12 hex of hash>`; version rises only when the hash changes |
| `strategy_hash` | `sha256:` over the canonical decision payload (universe, entry, size, exit, guards) plus the active validated rules; timestamps and approval are excluded |
| `strategy_status` | `validated` when the rule registry is active and the kill switch is off, otherwise `experimental` |
| `universe` | JSON: chains, `age_min_range` for the new-token universe, and `established` (`enabled`, `age_days_range`, `min_liquidity_usd`) for the Phase 6 older-coin universe |
| `entry_rules` | JSON: minimum score, veto agents, weights, verdict values and the active validated rules |
| `min_score` | Convenience copy of `entry.min_score_to_signal` |
| `size_rules` | JSON: max position, max liquidity share, daily loss budget, minimum signal score for a plan |
| `exit_rules` | JSON: initial stop, never-lower flag, TP ladder, trailing, emergency flags, exit thresholds |
| `guards` | JSON: kill switch state and BTC risk-off threshold |
| `backtest_trades`, `backtest_net_return_pct`, `backtest_win_rate_pct` | Trade-weighted test-slice statistics of validated rules; `null` with `stats.reason` when none exist |
| `approval_state` | `approved` only when `state/strategy_approval.json` holds the current hash, otherwise `not_approved` |
| `strategy_verdict` | `validated` or `experimental` |

Reject code: `EXPERIMENTAL_RULES` (card published as a research draft; no validated rule yet). The card is still written to `strategy_card.json` and `STRATEGY.md` in that case.

### reporter

One row per report language written to `data/reporter/reports/report-<run_id>.<lang>.md` and mirrored to `latest.<lang>.md`.

| Column | Meaning |
|---|---|
| `report_id` | `report-<run_id>-<lang>` |
| `language` | `fa` or `en` by default (`telegram.report_languages`; `language_default` is always included) |
| `path` | Path of the written Markdown report |
| `signals_count`, `top_signal` | Signals in this run and the highest-scoring token |
| `strategy_id`, `strategy_hash` | Card the report was rendered from |
| `report_verdict` | `ok`, or `fail` with `NO_LANGUAGE` when no supported language is configured |

The Reporter only copies numbers already written by Strategy, signals, Phase 4 plans and the paper ledger. It sends nothing. The report includes an LLM section that renders accepted `llm_analyst/theses.jsonl` rows for the same `run_id` as text only, or a "no note" line when there are none.

### fundamental (Phase 6)

| Column | Meaning |
|---|---|
| `website_present`, `twitter_present`, `telegram_present`, `discord_present` | From DexScreener pair `info.websites` / `info.socials`; `null` when pair info is unavailable |
| `github_url` | First GitHub link found in pair info; `null` when none |
| `coingecko_listed` | GeckoTerminal `coingecko_coin_id` present |
| `total_supply`, `market_cap_usd`, `fdv_usd`, `fdv_to_market_cap` | GeckoTerminal token info; ratio is `fdv / market_cap` when both are positive |
| `github_stars`, `github_last_push_ts`, `github_archived` | GitHub REST `/repos/{owner}/{repo}` when a link exists; otherwise `null` with `no_github_link` |
| `vesting_known`, `audit_known` | Always `null` with `no_free_source` (no free reliable source is wired) |
| `fundamental_score` | `100 * earned_weight / known_weight` over checkable components: website 20, Twitter 15, Telegram 10, Discord 5, CoinGecko listing 10, supply > 0 10, non-archived GitHub 15, FDV/market cap ≤ 1.5 15; `null` with `no_data` when nothing can be checked |
| `fundamental_verdict` | `pass` at score ≥ `agents.fundamental.pass_score` (60), else `watch`; `unknown` with `DATA_INCOMPLETE` when no profile or token metadata answers. Never `fail`, not in `veto_on_fail` |
| `reasons` | JSON array with source and timestamp; names the unknown vesting/audit fields |

### llm_analyst (Phase 6)

One row per analysed signal (top `llm.top_n` by deterministic score) or a single `*` row when the layer is disabled or there is no signal. Accepted notes are also appended to `llm_analyst/theses.jsonl`.

| Column | Meaning |
|---|---|
| `llm_provider`, `llm_model` | Configured provider (`ollama`, `openai_compatible`) and model name; never the API key |
| `llm_status` | `ok`, `LLM_DISABLED`, `LLM_NO_SIGNALS`, `LLM_UNAVAILABLE` (server missing, timeout, HTTP error), `LLM_EMPTY`, `LLM_BAD_JSON`, `LLM_INVALID_SCHEMA`, `LLM_UNKNOWN_EVIDENCE_REF` |
| `thesis` | Model text, at most 600 characters; `null` on rejection |
| `confidence_0_100` | Model-stated confidence 0–100; display only, not used in scoring |
| `entry_conditions`, `invalidation_conditions`, `llm_risks` | JSON arrays of short strings; invalidation must be non-empty |
| `evidence_refs` | JSON array, subset of `features, fundamental, reasons, risks, rules, score, strategy, verdicts`; unknown refs reject the note |
| `llm_verdict` | `ok` when accepted, `fail` on any rejection |
| `reasons` | States that the note is text-only and not used in score, veto or strategy hash, or the rejection code |

The evidence digest sent to the model contains only whitelisted fields (token, chain, deterministic score, verdicts, rule status/ids, reasons/risks, selected features and card id/status/hash). Requests use temperature 0; responses are cached under `state/llm_cache/` by `sha256(provider, model, system, prompt)` and the cache never contains the API key. Any failure is a value, never an exception; `llm_analyst` output never changes a signal, rule or the strategy hash. `theses.jsonl` rows carry `run_id`, `token_id`, `symbol`, `signal_score`, `strategy_id`, `strategy_hash`, `provider`, `model`, `confidence_0_100`, `thesis`, `entry_conditions`, `invalidation_conditions`, `risks`, `evidence_refs`, `cached`, `observed_ts`, `text_only: true` and `disclaimer: "not financial advice"`.

## Signal record (`/data/signals/signals.jsonl`)

```json
{
  "signal_id": "sig-20261219T120000Z-solana9xq",
  "run_id": "20261219T120000Z",
  "as_of_ts": "2026-12-19T12:00:00Z",
  "token_id": "solana:9xqexample",
  "chain": "solana",
  "symbol": "EXAMPLE",
  "source": "dexscreener",
  "observed_ts": "2026-12-19T11:59:30Z",
  "score": 72,
  "score_breakdown": {"security": "pass", "market": "watch", "technical": "pass"},
  "verdicts": {"security": "pass", "market": "watch", "technical": "pass"},
  "features": {"score": null, "sniper_share_pct": 12.5, "rsi_1h": null},
  "matched_rule_ids": ["rule-1a2b3c4d5e6f"],
  "rule_score_bonus": 5,
  "reasons": ["LP locked for 12 months (goplus, 11:58Z)"],
  "risks": ["top10 holders 41% (goplus, 11:58Z)"],
  "max_size_usd": 250,
  "rule_status": "validated",
  "validated_rule_ids": ["rule-1a2b3c4d5e6f"],
  "validation_run_id": "20261219T120000Z",
  "experimental_notes": [],
  "unvalidated_rules": false,
  "disclaimer": "not financial advice"
}
```

When no registry has passed, the same record carries `rule_status: "experimental"`, `unvalidated_rules: true`, `validated_rule_ids: []`, `matched_rule_ids: []`, `rule_score_bonus: 0`, `validation_run_id: null` and an `experimental_notes` entry.

Phase 7 adds one extra field, `forecast`, to every new signal. It never feeds the score or vetoes:

```json
{
  "status": "experimental",
  "result": "ok",
  "as_of_ts": "2026-12-29T20:00:00Z",
  "method": "empirical_reference_cases_v1",
  "reference_universe": "watched",
  "peak_window": "7d",
  "lookback_days": 45,
  "based_on_cases": 42,
  "min_cases": 10,
  "match_level": "same_chain_age_liquidity",
  "confidence": "low",
  "calibrated": false,
  "calibration_note": "raw historical base rate; probability calibration is pending more completed cases",
  "targets": [
    {
      "target_pct": 20.0, "window": "72h",
      "probability": 0.4286, "probability_ci_low": 0.2851, "probability_ci_high": 0.5801,
      "confidence": "low", "cases": 42, "hit_cases": 18,
      "median_hours_to_hit": 17.5, "p25_hours_to_hit": 6.0, "p75_hours_to_hit": 41.0
    }
  ],
  "peak_return_pct": {"median": 31.2, "p25": -8.4, "p75": 84.0, "n": 42},
  "time_to_peak_hours": {"median": 29.0, "p25": 9.0, "p75": 64.0, "n": 42},
  "time_to_peak_definition": "hours from snapshot time to the highest price inside the peak window",
  "exit_deadline_hours": 64.0,
  "exit_deadline_note": "75th percentile of historical time to peak; holding longer had weaker odds in reference cases",
  "note": "Historical base rates from similar past cases; not a guarantee and not financial advice."
}
```

When there are too few completed cases the same object has `result: "insufficient_history"`, `reason` and `probability: null`; no number is guessed. `targets` keys match `config.forecast.targets` (default +20% in 72h, +50% and +100% in 7d). Probabilities are simple hit counts over eligible completed cases with a 90% Wilson interval. `confidence` is `low` below `forecast.calibration_min_cases` (30), `medium` below three times that, `high` above; `calibrated` stays `false`. `forecast/{approved.csv,rejected.csv,raw.jsonl}` use `FORECAST_COLUMNS`: `forecast_status, method, based_on_cases, min_cases, match_level, targets, peak_return_pct, time_to_peak_hours, exit_deadline_hours, confidence, calibrated, forecast_verdict, reasons`.

## Market regime (`market_regime/`)

One row per run (`token_id: "market"`) in `approved.csv` when at least one source answered, else one row in `rejected.csv` with `reason_code: "NO_REGIME_DATA"`. Columns (`REGIME_COLUMNS`): `fear_greed, fear_greed_class, fear_greed_change_1d, btc_dominance_pct, eth_dominance_pct, total_market_cap_usd, market_cap_change_24h_pct, btc_24h_change_pct, btc_7d_change_pct, eth_24h_change_pct, sol_24h_change_pct, stablecoin_supply_usd, stablecoin_change_1d_pct, stablecoin_change_7d_pct, risk_regime, reasons`. Each field is also a `raw.jsonl` datapoint with its own source (`alternative_me`, `coingecko`, `defillama`, `derived`); missing values are `null` with a reason. The same snapshot is appended to `history/market_context.jsonl` with `run_id`, `as_of_ts`, `observed_ts`, `status`.

## Wallet tracking (`wallets/`, Phase 8, experimental)

`wallet_trades.csv` (`WALLET_TRADE_COLUMNS`) is an append-only, deduplicated ledger of every observed buy/sell on the analysed tokens, one row per wallet-token-side-trade: `trade_id, wallet_id, wallet, chain, token_id, symbol, side, volume_usd, price_usd, token_amount, ts, epoch, tx_hash, pair_address, is_anomalous, source, source_url, run_id, observed_ts`. `wallet_id` is `<chain>:<wallet>`; EVM addresses are lower-cased. Trades newer than `as_of_ts`, zero addresses, `is_anomalous` rows and dust below `wallet_tracking.min_trade_usd` are excluded.

Derived files, rebuilt from the ledger at or before the run snapshot:

- `positions.csv` (`WALLET_POSITION_COLUMNS`): one row per `wallet_id` + `token_id`: `buys, sells, buy_volume_usd, sell_volume_usd, priced_buy_volume_usd, realized_pnl_usd, unrealized_pnl_usd, total_pnl_usd, roi_pct, token_qty_open, cost_basis_open_usd, mark_price_usd, mark_price_source, mark_price_ts, market_value_usd, avg_buy_price_usd, avg_sell_price_usd, unmatched_sell_usd, priced_trades, unpriced_trades, basis, status, first_trade_ts, last_trade_ts`. Average-cost accounting: a sell matches observed open quantity; excess sell volume is `unmatched_sell_usd` and makes `basis: "partial"`. `basis` is `none` when no priced buy exists, `complete` when all cost and marks are known, else `partial`. `status` is `open` (quantity left), `closed` (sold out) or `unknown`.
- `wallets.csv` (`WALLET_SUMMARY_COLUMNS`): one row per observed wallet, losers and low-evidence wallets included: `trades_observed, buys, sells, tokens_seen, tokens_bought, tokens_sold, buy_volume_usd, sell_volume_usd, net_flow_usd, realized_pnl_usd, unrealized_pnl_usd, total_pnl_usd, roi_pct, closed_positions, winning_positions, win_rate_pct, open_positions, best_token_id, best_token_symbol, best_token_pnl_usd, last_buy_ts, last_buy_symbol, last_sell_ts, last_sell_symbol, first_seen_ts, last_active_ts, pnl_basis, wallet_confidence, wallet_status, profit_rank, reason_code, reason_detail`. `wallet_status` is `profitable` / `losing` / `flat` / `unknown`. `profit_rank` is assigned only to eligible wallets (`trades >= min_trades_for_ranking`, priced buy volume `>= min_buy_volume_usd`, known total PnL), ordered by total PnL then realised PnL then buy volume. `wallet_confidence` is `high` (complete basis, at least `confidence_high_closed` closed positions and 3+ tokens), `medium` (at least `confidence_medium_closed` closed positions and 4+ trades) or `low`.
- `top_wallets.csv`: the profitable ranked wallets, capped at `wallet_tracking.top_n`, same columns as `wallets.csv`.
- `followed_activity.csv` (`FOLLOWED_ACTIVITY_COLUMNS`): latest buys/sells of those top wallets: `ts, wallet_id, wallet, chain, tracked_rank, symbol, token_id, side, volume_usd, price_usd, token_amount, tx_hash, source, source_url`.
- `approved.csv` / `rejected.csv` (`WALLET_COLUMNS` plus common/reason columns): one row per wallet; `approved.csv` holds eligible ranked wallets, `rejected.csv` holds the rest with a reason (`INSUFFICIENT_TRADES`, `NO_PRICED_BUYS`, `PNL_UNKNOWN`, `BELOW_MIN_VOLUME`). `wallet_verdict` is `eligible` or `insufficient_evidence`; `experimental` is always `true`.
- `raw.jsonl`: standard envelope, one datapoint per wallet (`total_pnl_usd`, source `derived`, observed at `as_of_ts`; null with the reject reason when unknown).
- `summary.json`: counts (`wallets_seen, eligible, top, trades_total, trades_previous, trades_new, tokens_tracked, tokens_failed, skipped_trades`), `top_wallets` and `recent_activity` for the reports and bot payload.

## Bot strategy package (`strategy/bot_payload.json`)

Versioned JSON for a future execution bot (`schema: "research-desk-bot-strategy/v1"`), mirrored per run under `strategy/bot_payloads/bot_payload-<run_id>.json`:

- `generated_ts`, `run_id`, `mode`, `strategy_id`, `strategy_hash`, `status`, `approval`.
- `execution`: `research_only: true`, `paper_ready` (mode PAPER/LIVE and validated rules), `live_ready` (mode LIVE, validated rules and approved hash), `note`.
- `entry`, `size`, `exit`, `guards` copied from the strategy card; `forecast_policy` copied from the card's `forecast` block.
- `regime`: the latest macro snapshot fields, or `null`.
- `wallets`: Phase 8 snapshot (`status, method, note, experimental: true, counts, top_wallets, recent_activity`), or `null` when wallet tracking is off or unavailable.
- `signals[]`: `signal_id, token_id, chain, symbol, observed_ts, score, rule_status, price_usd, liquidity_usd, volume_24h_usd, max_size_usd, risk_flags, forecast`.
- `disclaimer: "not financial advice"`.

## Exit record

The Exit Strategist writes its row to `data/exit_strategist/approved.csv` (or `rejected.csv` with `NO_DATA`) and its datapoints to `raw.jsonl`. `raw.jsonl` uses the standard envelope with `agent: "exit_strategist"`; a missing flag has `value: null` and `null_reason: "no_data"`, a future-dated one has `null_reason: "late_data"`.

```json
{
  "token_id": "solana:9xqexample",
  "as_of_ts": "2026-12-19T12:00:00Z",
  "source": "dexscreener",
  "observed_ts": "2026-12-19T11:59:30Z",
  "exit_score": 65,
  "exit_action": "PARTIAL",
  "exit_fraction": 0.33,
  "peak_return_pct": 60.0,
  "current_drawdown_pct": -25.0,
  "stop_hit": false,
  "tp_hit_count": 1,
  "emergency_flags": [],
  "exit_verdict": "fail",
  "reasons": ["peak 60.0% reached the 50.0% winner mark (dexscreener, 2026-12-19T12:00:00Z)"]
}
```

Actions: `HOLD`, `PARTIAL`, `FULL_SELL`, `EMERGENCY_EXIT`. An emergency exit always carries at least one active post-entry flag and its source and timestamp. No reason is invented: a missing input is listed as `null` with a reason in `raw.jsonl`.

## Position plan and paper ledger

The Capital Manager writes one plan row to `data/capital_manager/approved.csv` (or `rejected.csv` with a reject code). A plan never sends an order. `data/capital_manager/ledger.csv` is appended only by explicit paper actions (`buy`, `sold`, `raise_stop`, `trailing_stop`).

```json
{
  "token_id": "solana:9xqexample",
  "requested_usd": 400,
  "max_size_usd": 200,
  "entry_ref_price_usd": 0.001,
  "stop_price_usd": 0.00088,
  "tp_ladder": [
    {"fraction": 0.33, "target_pct": 30, "price_usd": 0.0013},
    {"fraction": 0.33, "target_pct": 60, "price_usd": 0.0016},
    {"fraction": 0.34, "target_pct": 100, "price_usd": 0.002}
  ],
  "trailing_trigger_pct": 18,
  "trailing_stop_pct": 9,
  "remaining_daily_budget_usd": 288.0,
  "realized_pnl_usd": null,
  "capital_verdict": "pass"
}
```

`ledger.csv` columns: `event_id`, `run_id`, `as_of_ts`, `token_id`, `chain`, `event`, `amount_usd`, `quantity`, `price_usd`, `stop_price_usd`, `tp_ladder`, `realized_pnl_usd`, `fee_pct`, `slippage_pct`, `source`, `observed_ts`, `reason`, `disclaimer`.

- `BUY` and `SELL` are paper intents; `quantity` is token units, `amount_usd` is notional or proceeds.
- `STOP_UPDATE` raises a stop; `STOP_UPDATE_DENIED` records an attempted lower stop without changing the position.
- Realized PnL on `SELL` is `quantity * (exit - entry) - quantity * (entry + exit) * (fee_pct + slippage_pct) / 100`. Costs reuse `backtest.cost_assumptions` so the ledger and Backtest share one assumption.
- Every row ends with `not financial advice`.
