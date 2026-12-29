# Crypto manager - Phases 1 to 7

**Takeaway:** A scheduled, read-only research pipeline for new and established Solana, Base and BSC tokens. Phase 1 collects and screens tokens, Phase 2 analyses them with six deterministic specialists, Phase 3 learns and time-checks rules, Phase 4 plans exits and position size on paper, Phase 5 composes one hash-bound strategy card, writes Persian and English reports and exposes the full Telegram command set. Phase 6 adds a Fundamental agent, a second universe for established coins from GeckoTerminal trending pools, and an optional free LLM layer that writes text-only research notes. Phase 7 adds a macro market-regime snapshot, a growth-and-timing forecast (probability of reaching +20%/+50%/+100% in a window, median hours to first hit, peak-return and time-to-peak ranges, experimental exit deadline) and a machine-readable bot strategy package. Phase 8 adds wallet tracking and a profitable-wallet leaderboard. It never trades, holds a wallet, or uses keys for execution.

**Always-on hosting:** `deploy/README.md` explains two ways to keep the desk running when the laptop is off: the GitHub Actions workflow in `.github/workflows/research-desk.yml` or the Docker setup in `deploy/`. All three paths run the same `phase1.cli run-once`.

## What is included

- **Collector** (Phases 1 and 6): DexScreener token profiles plus pair data, GeckoTerminal new pools for the new-token universe (10 minutes to 14 days), and GeckoTerminal trending pools for the established universe (14 days to 5 years, minimum liquidity `discovery.established.min_liquidity_usd`). Each approved row carries `universe: new | established`. Dead or failed tokens stay in `rejected.csv` with a reason.
- **Security** (Phase 1): GoPlus token security for EVM (`/token_security/{chain_id}`) and Solana (`/solana/token_security`). Honeypot, mint, LP lock, holders and deployer. It runs only on the shortlist of tokens that enter Phase 2 (`runtime.max_tokens_per_run` plus the established quota), one single-address call per token; GoPlus ignores extra addresses in a multi-address query, and the free tier rate-limits aggressively. Results are cached for the rest of the run so On-chain does not pay twice.
- **On-chain** (Phase 2): GeckoTerminal pool trades. Sniper share near pool creation, deployer selling and operator-labelled smart-money flows.
- **Market** (Phase 2): wash heuristics (round/repeated volumes), trader diversity, spread, volume spike and a simple constant-product slippage estimate at target size.
- **Technical** (Phase 2): GeckoTerminal 15-minute OHLCV breakout, late-pump guard, VWAP and 1-hour RSI, plus the BTC 24h regime from CoinGecko keyless `/simple/price` (one call per run).
- **Narrative** (Phase 2): theme tags from the source-reported name/symbol and an operator-dated catalyst file. Keyword lists live in `config.yaml`.
- **Social** (Phase 2): bot-like author share, author diversity, mention velocity and a small sentiment lexicon from an optional operator-supplied sample file. No social API key is assumed.
- **Fundamental** (Phase 6): website, Twitter/X, Telegram and Discord presence from DexScreener pair info; CoinGecko listing, total supply, market cap and FDV from GeckoTerminal; GitHub stars, last push and archived flag when the token links a repository. A transparent weighted score over checkable components gives `pass` or `watch`, otherwise `unknown` when no source answers. It never returns `fail` and is not a veto agent. Vesting and audit have no free reliable source and are always `null` with `null_reason: no_free_source`.
- **LLM Analyst** (Phase 6): optional; enabled in this installation with the local Ollama model already pulled (`qwen2.5:7b-instruct`). Reads a compact evidence digest of the top `llm.top_n` signals and must answer strict JSON (thesis, entry conditions — an empty array is allowed when the model sees no justified entry — invalidation conditions, risks, confidence and evidence references from a fixed list). Invalid answers, unknown references, timeouts and missing servers are written to `rejected.csv` and never raise. Accepted notes go to `llm_analyst/theses.jsonl` and the reports. The model never changes a score, veto, rule or the strategy hash.
- **Market Regime** (Phase 7): one free keyless macro snapshot per run: Fear & Greed (alternative.me), total market cap, BTC/ETH dominance and 24h change (CoinGecko `/global`), BTC/ETH/SOL 24h and 7d moves (CoinGecko `/coins/markets`), and total stablecoin supply with 1d/7d change (DefiLlama). A transparent heuristic tags `risk_on`, `neutral` or `risk_off` (`regime.*` thresholds). A failed source leaves `null` with a reason and never stops the run. It is not in the score weights and not a veto.
- **Forecast Engine** (Phase 7): for each new signal, looks at completed historical reference cases built from every watched snapshot in `history/prices.jsonl` (not only past signals; switch with `forecast.reference_universe`), matched by chain, age bucket and liquidity bucket with fallback tiers. A case is visible only after its whole horizon has elapsed. Returns probability plus a 90% Wilson interval and median hours to first hit for each target (`forecast.targets`: +20% in 72h, +50% and +100% in 7d by default), the peak-return range and time-to-peak range inside `forecast.peak_window` (7d), an experimental `exit_deadline_hours` (75th percentile of historical time to peak) and a `confidence` label. Fewer completed cases than `forecast.min_cases` gives `insufficient_history` instead of a guess. `calibrated` stays `false` until enough cases exist; it never changes a score or veto.
- **Bot strategy package** (Phase 7): `data/strategy/bot_payload.json` (and an archive per run under `bot_payloads/`) is a versioned JSON document for a future execution bot: strategy id/hash/status/approval, entry, size, exit rules, forecast policy, regime snapshot and each signal with its forecast. `execution.live_ready` stays `false` unless mode is `LIVE`, rules are `validated` and the current hash is approved.
- **Wallet Tracker** (Phase 8, experimental): reuses the same free GeckoTerminal pool-trades calls as the On-chain agent (cached per run, so no extra API load) and appends every observed buy/sell of every wallet on the analysed tokens to `data/wallets/wallet_trades.csv` with wallet, chain, token, side, USD size, price, token amount, tx hash, block time, source and source URL. Dust trades below `wallet_tracking.min_trade_usd`, anomalous trades, zero addresses and trades newer than `as_of_ts` are ignored. Positions and PnL are rebuilt from the cumulative ledger each run with average-cost accounting: realised PnL from sells matched against observed buys, unrealised PnL from open holdings marked at the latest price in `history/prices.jsonl` (or the last observed trade price). A wallet with no priced buy has `null` profit; an unmatched sell makes the basis `partial`; nothing is invented. Wallets need at least `min_trades_for_ranking` trades and `min_buy_volume_usd` priced buys to be ranked; losers and low-evidence wallets are kept in `wallets.csv` / `rejected.csv`. The top `top_n` profitable wallets are listed in `top_wallets.csv` and their latest observed buys/sells in `followed_activity.csv`. Output is `experimental` and never changes scores, vetoes or rules. CLI: `python -m phase1.cli wallets --top 20`.
- **Pattern-Miner** (Phase 3): winners (at least 50% within 24h/72h/7d) versus three matched controls each, simple one-line threshold rules, Fisher's exact test and Benjamini-Hochberg correction. New rules are always `experimental`.
- **Backtest** (Phase 3): re-mines rules on the oldest 60% of time-ordered history, confirms on the next 20%, reports on the final 20% after 2.1% round-trip cost by default. Rules expire after 14 days or decay on weak recent results. An operator kill-switch file disables all rules.
- **Exit Strategist** (Phase 4): a 0-100 `exit_score` for each open paper position, built from post-entry security flags, agent verdicts, late-pump and BTC pressure, drawdown from peak, winner-history levels and stale holds. It returns `HOLD`, `PARTIAL`, `FULL_SELL` or `EMERGENCY_EXIT` with reasons that carry source and time.
- **Capital Manager** (Phase 4): turns an operator buy intent into an explicit plan: `max_size_usd = min(request, liquidity cap, remaining daily budget)`, an initial stop, a TP ladder, trailing rules and a paper PnL ledger. A stop can only rise; a lower value is rejected with `STOP_LOWER_DENIED`.
- **Strategy Composer** (Phase 5): turns `config.yaml`, the validated rule registry and the kill-switch state into one strategy card: universe, entry filters, size limits, stop, TP ladder, trailing, guards and backtest statistics. The card has a `sha256` hash over its decisions and rules only, so it stays stable between runs and changes when a rule or a risk limit changes. Without validated rules the card is published as `experimental`. Written to `data/strategy/strategy_card.json` and `STRATEGY.md`.
- **Reporter** (Phase 5): renders one Markdown report per configured language (Persian and English by default) from files the run already wrote. Every number is copied, never estimated. Written to `data/reporter/reports/` with `latest.<lang>.md` mirrors.
- **Telegram** (Phase 5): allowlisted chat IDs only. Commands: `/status`, `/report [fa|en]`, `/files`, `/strategy`, `/approve_strategy <hash>`, `/pause`, `/signals`, `/buy <token> <amount>`, `/positions`, `/sold <token> <price> [fraction]`, `/pnl`, `/why <token>`, `/risk`. In `RESEARCH` mode nothing is recorded. In `PAPER` mode buy and sell commands write to the paper ledger only. In `LIVE` mode they additionally require all four gates: backtest passed, at least `min_paper_days` of paper history, an approval whose hash matches the current card, and no kill switch. Even in `LIVE` the bot sends plans and alerts only, never orders.
- **Provenance**: every datapoint in `raw.jsonl` carries `source`, `observed_ts`, `source_url`, `http_status` and a hash of the raw response. Missing values are `null` with `null_reason`.
- **No lookahead**: `as_of_ts` is UTC now minus `runtime.as_of_lag_min`. Trades and candles whose own timestamp reaches past it are dropped before an agent can use them. Rules are chosen on train data only; validation and test never choose a threshold.
- **Conservative scoring**: score is the weighted sum of enabled agent verdicts (`pass=1`, `watch=0`, `fail=-1`, `unknown=0`) divided by the total enabled weight. A `fail` from any of `agents.veto_on_fail` blocks the signal entirely. Only an active, validated rule that matches the snapshot adds the documented `backtest.rule_score_bonus` (5 points) and lists its `matched_rule_ids`.

## How a rule becomes active

```mermaid
flowchart LR
  A[Every run: price + features] --> B[history/prices.jsonl + signals.jsonl]
  B --> C[Pattern-Miner on all history: candidate rules only]
  B --> D[Backtest: re-mine on train]
  D --> E[Confirm on validation]
  E --> F[Report on test after costs]
  F -->|passes| G[rule_registry.json: active]
  C -.never activates alone.-> G
  G --> H[New signals: rule_status validated]
```

## Setup

1. Install dependencies: `python -m pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill in only what you need. All data comes from free keyless endpoints. `TELEGRAM_BOT_TOKEN` is needed only for polling.
3. Edit `config.yaml`. `telegram.allowed_chat_ids` starts empty, so the bot answers nobody until you add chat IDs.
4. (Optional) Enable the local LLM layer: install Ollama, run `ollama pull qwen2.5:7b-instruct` (or any model you prefer) and set its name in `llm.model` with `llm.enabled: true`. The default `provider: ollama` talks to `http://127.0.0.1:11434` with no key. To use any free OpenAI-compatible endpoint instead, set `llm.provider: openai_compatible`, adjust `llm.openai_compatible.base_url` and `model`, and put the key in the environment variable named by `api_key_env` (for example `LLM_API_KEY`). With `llm.enabled: false` the analyst writes one `LLM_DISABLED` row and the deterministic pipeline is unaffected.
5. Run one pass: `python -m phase1.cli run-once`
6. Check the last run: `python -m phase1.cli status`
7. Poll Telegram once: `python -m phase1.cli telegram-poll`

Automatic collection: in this installation an OpenBot routine named `Research Desk run-once (15m)` runs `python -m phase1.cli run-once` every 15 minutes. A failing run reports the error in chat; successful runs stay silent. Every pass appends prices to `data/history/prices.jsonl` and any signal to `data/signals/signals.jsonl`.

Phase 3 needs accumulated history; run a number of passes first. Then:

```text
python -m phase1.cli mine        # candidate rules from all history, still experimental
python -m phase1.cli backtest    # train-only mining, validation, untouched test
python -m phase1.cli rules       # print the active registry
```

Phase 4 works from `signals.jsonl`, price history and operator intents. It records paper events only, never an order:

```text
python -m phase1.cli plan        # capital plans for rows in state/buy_requests.jsonl
python -m phase1.cli buy solana:AbCd 100   # write one paper buy intent and its plan
python -m phase1.cli positions   # open paper positions from the ledger
python -m phase1.cli exits       # exit plan per open position
python -m phase1.cli sold solana:AbCd 1.5  # paper sell at 1.5 USD, realized PnL after costs
python -m phase1.cli pnl         # realized PnL and open exposure
```

Phase 5 composes the strategy card and the reports. `run-once` does both automatically when `agents.enabled.strategy` and `agents.enabled.reporter` are true; the commands below refresh them on demand:

```text
python -m phase1.cli strategy    # compose and print the strategy card, hash and STRATEGY.md
python -m phase1.cli report      # write report-<run_id>.fa.md and .en.md for the latest run
```

Approving a strategy happens only through Telegram, from an allowlisted chat: `/strategy` shows the hash, then `/approve_strategy <hash>` is accepted only when the backtest has passed, the paper ledger is at least 14 days old, and the kill switch is off. Changing any rule or risk limit changes the hash, which invalidates the old approval automatically.

Paths in `config.yaml` beginning with `/` are relative to this folder, so `storage.root: /data` means `./data` here. A Phase 4 path without a leading `/`, such as `state/buy_requests.jsonl`, sits under `storage.root`. EVM addresses are lowercase; Solana addresses keep their original case. Keep `runtime.max_tokens_per_run` low (5 by default): GeckoTerminal's public tier allows about 10 calls/minute and each token needs trades plus OHLCV.

### Optional operator inputs

These files are read only if present. Absent files produce `null` values and an `unknown` verdict, never invented data.

| File | Shape | Used by |
|---|---|---|
| `data/state/smart_money_labels.json` | `{"<address>": "label"}` | On-chain smart-money counts and net flow |
| `data/state/catalysts/<token_id>.json` | `{"type": "listing", "ts": "2026-...Z"}` | Narrative catalyst; must not be dated after `as_of_ts` |
| `data/state/social_samples/<token_id>.jsonl` | one JSON per line: `{"ts", "author", "text"}` | Social metrics; rows after `as_of_ts` are ignored |
| `data/state/kill_switch.json` | any JSON file | Operator kill switch; its presence disables all rules and blocks new capital plans |
| `data/state/buy_requests.jsonl` | one JSON per line: `{"token_id", "amount_usd", "as_of_ts"}` | Capital Manager intents; rows after `as_of_ts` are ignored |
| `data/state/post_entry/<token_id>.json` | `{"is_honeypot": {"value": true, "source": "goplus", "observed_ts": "...Z"}}` | Exit Strategist emergency flags; missing means `null`, a later timestamp means `late_data` |

Use `_` instead of `:` in the filename (`solana:AbCd` becomes `solana_AbCd`). The Capital Manager also reads its own `data/capital_manager/ledger.csv`; it is the paper record, never an exchange record.

## Outputs

```text
data/
  collector/{approved.csv,rejected.csv,raw.jsonl}
  security/{approved.csv,rejected.csv,raw.jsonl}
  onchain/{approved.csv,rejected.csv,raw.jsonl}
  market/{approved.csv,rejected.csv,raw.jsonl}
  technical/{approved.csv,rejected.csv,raw.jsonl}
  narrative/{approved.csv,rejected.csv,raw.jsonl}
  social/{approved.csv,rejected.csv,raw.jsonl}
  fundamental/{approved.csv,rejected.csv,raw.jsonl}
  market_regime/{approved.csv,rejected.csv,raw.jsonl}
  forecast/{approved.csv,rejected.csv,raw.jsonl}
  wallets/{approved.csv,rejected.csv,raw.jsonl,wallet_trades.csv,positions.csv,wallets.csv,top_wallets.csv,followed_activity.csv,summary.json}
  llm_analyst/{approved.csv,rejected.csv,raw.jsonl,theses.jsonl}
  pattern_miner/{approved.csv,rejected.csv,raw.jsonl}
  backtest/{approved.csv,rejected.csv,raw.jsonl}
  exit_strategist/{approved.csv,rejected.csv,raw.jsonl}
  capital_manager/{approved.csv,rejected.csv,raw.jsonl,ledger.csv}
  strategy/{approved.csv,rejected.csv,raw.jsonl,strategy_card.json,STRATEGY.md,bot_payload.json,bot_payloads/}
  reporter/{approved.csv,rejected.csv,raw.jsonl,reports/latest.fa.md,reports/latest.en.md}
  history/{prices.jsonl,market_context.jsonl}
  signals/signals.jsonl
  runs/<run_id>/manifest.json
  state/{last_run.json,telegram.json,mined_rules.json,rule_registry.json,strategy_approval.json,llm_cache/}
```

Every agent directory always contains its three files, even when empty: empty means "nothing passed", not "agent skipped". For Phase 3 agents, `token_id` in a row is the rule id, not a token address. Phase 4 rows use the real `token_id`; one row per open paper position or buy intent. `ledger.csv` is created on the first paper buy and holds `BUY`, `SELL`, `STOP_UPDATE` and `STOP_UPDATE_DENIED` events.

Signals stay `experimental` and `unvalidated_rules: true` until a backtest passes and no kill switch is present. A validated signal adds `validated_rule_ids` and `validation_run_id`. Every signal ends with `not financial advice`. `max_size_usd` is a liquidity cap only, not a position recommendation.

## Tests

`python -m pytest -q -p no:cacheprovider`

73 tests use fake API responses, synthetic history, fake LLM transports and paper-ledger fixtures. They do not call external services, place orders or send messages.

## Verified API fields

- DexScreener: `/token-profiles/latest/v1`, `/tokens/v1/{chain}/{addresses}`, `pairCreatedAt` in ms, `liquidity.usd`, `volume.h24`, `priceUsd`.
- GeckoTerminal: `/api/v2/networks/{network}/new_pools`, `/api/v2/networks/{network}/trending_pools?include=base_token,quote_token,dex`, `/api/v2/networks/{network}/tokens/{address}` (`coingecko_coin_id`, `total_supply`, `market_cap_usd`, `fdv_usd`, `price_usd`), `/pools/{address}/trades` (`block_timestamp`, `kind`, `tx_from_address`, `volume_in_usd`, `price_*_in_usd`, `is_anomalous`), `/pools/{address}/ohlcv/{timeframe}` (`data.attributes.ohlcv_list` = `[timestamp, open, high, low, close, volume]`). Header `Accept: application/json;version=20230203`.
- DexScreener pair info for fundamentals: `/tokens/v1/{chain}/{address}` → `info.websites` (label/url), `info.socials` (type/url), `info.header`, plus the usual pair metrics.
- GitHub REST (optional, public rate limit): `/repos/{owner}/{repo}` → `stargazers_count`, `pushed_at`, `archived`; `GITHUB_TOKEN` raises the rate limit when present.
- CoinGecko keyless: `/api/v3/simple/price?ids=bitcoin&vs_currencies=usd&include_24hr_change=true&include_last_updated_at=true` → `bitcoin.usd`, `usd_24h_change`, `last_updated_at`.
- GoPlus: `/api/v1/token_security/{chain_id}` (Base `8453`, BSC `56`) and `/api/v1/solana/token_security`, optional `Authorization: Bearer`. GoPlus returns `code: 1` with `message: "ok"` or `"OK"` on success; both 0 and 1 are accepted, and the token object must exist under `result`.
- Market regime (Phase 7): `https://api.alternative.me/fng/?limit=8` (`data[].value`, `value_classification`, `timestamp`); `https://api.coingecko.com/api/v3/global` (`data.market_cap_percentage.btc/eth`, `data.total_market_cap.usd`, `data.market_cap_change_percentage_24h_usd`); `https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids=bitcoin,ethereum,solana&price_change_percentage=24h,7d` (`symbol`, `price_change_percentage_24h_in_currency`, `price_change_percentage_7d_in_currency`); `https://stablecoins.llama.fi/stablecoins?includePrices=true` (`peggedAssets[].circulating`, `circulatingPrevDay`, `circulatingPrevWeek`, each `.peggedUSD`).
- Network resilience: connection resets and aborted reads are treated like timeouts, retried, then recorded as `connection_reset`/`api_error` on the `FetchResult` instead of raising.

## What is not here yet

- **LLM is configurable and can be off**: the client and analyst are built and tested. In this installation `llm.enabled` is `true` and points at the already-pulled local Ollama model `qwen2.5:7b-instruct`; setting it to `false` (or `provider: none`) makes the analyst write one `LLM_DISABLED` row. There is no automatic model download.
- **Vesting and audits are not sourced**: no free, reliable API is wired for them; both stay `null` with `no_free_source` rather than being guessed from a website.
- **Established universe is trending-only**: older coins come from GeckoTerminal trending pools (top ~20 pools per chain), not a full-market scan. It is a curated cross-section, not every coin older than 14 days.
- **Forecast is an experimental base rate, not a calibrated model**: until enough completed 7-day reference cases exist (at least `forecast.min_cases`, and `forecast.calibration_min_cases` for a non-low confidence label), signals carry `insufficient_history` and the reports say so. It is not used in scoring or entry.
- **No real execution**: the paper ledger is the final record. Wiring an exchange is deliberately out of scope.

`telegram.mode` stays `RESEARCH` until you change it in `config.yaml`. Nothing here places an order.
