# Architecture (Phases 1 to 7 built)

**Takeaway:** A scheduled, read-only research pipeline: collect new tokens plus established coins from trending pools, let specialist agents judge them, mine and validate rules, then publish signals, one hash-bound strategy card, reports and risk plans to a whitelisted Telegram chat. Phase 7 adds a macro regime snapshot, a growth-and-timing forecast from completed reference cases and a machine-readable bot strategy package. Phase 8 observes wallet buys/sells on analysed tokens and publishes an experimental profitable-wallet leaderboard. An optional free LLM writes text-only research notes that never touch scores or rules. No wallets are held, no keys are used for trading, and there is no trade execution.

## Ground rules

- **Source + timestamp on every datapoint.** A number without `source` and `observed_ts` is not stored.
- **Missing means `null`.** No guessed prices, no invented holder counts. `null_reason` says why (`api_error`, `no_data`, `timeout`, `unsupported_chain`).
- **No lookahead bias.** Every feature used by a rule has `observed_ts <= as_of_ts` of the run. Late-arriving data goes into a later run only.
- **Keep all tokens, including dead ones.** A token that fails a gate is written to `rejected.csv` with a reason, never deleted from history.
- **Free APIs first.** DexScreener, GeckoTerminal, GoPlus, Birdeye. Keys are optional and only used for extra fields. Proxies and fallbacks are configured, never hard-coded.
- **Unvalidated rules are "experimental".** They are reported as notes and carry zero ranking weight until Backtest validates them.
- **Research and risk planning only.** The bot never sends orders, never holds keys, and never connects a wallet.

## System shape

```mermaid
flowchart TD
    B["Boss: run_id + as_of_ts (UTC)"] --> C["Collector: new pools (10min-14d) + trending established coins (14d-5y)"]
    C --> RAW[("raw.jsonl: source + timestamp per datapoint")]
    RAW --> G{"Age in range (new or established) and data usable?"}
    G -->|yes| AP["approved.csv: candidate universe, universe=new|established"]
    G -->|no| RJ["rejected.csv: reason code, token kept in history"]
    AP --> S1[Security]
    AP --> S2[On-chain]
    AP --> S3[Market]
    AP --> S4[Technical]
    AP --> S5[Narrative]
    AP --> S6[Social]
    AP --> S7[Fundamental]
    S1 --> EV[("Evidence store: all agent raw.jsonl files")]
    S2 --> EV
    S3 --> EV
    S4 --> EV
    S5 --> EV
    S6 --> EV
    S7 --> EV
    EV --> PM[Pattern-Miner: winners vs 3:1 matched controls]
    PM --> BT[Backtest: time split, after-cost checks]
    BT --> R[Boss ranking: validated rules only carry weight]
    R --> EX[Exit Strategist]
    R --> CM[Capital Manager]
    EX --> SC[Strategy Composer: hash-bound strategy card]
    CM --> SC
    SC --> REP[Reporter: FA / EN]
    R -. evidence digest of top signals, optional .-> LLM["LLM Analyst: Ollama or OpenAI-compatible (text only)"]
    LLM -. theses.jsonl, never scores/rules/hash .-> REP
    REP --> TG["Telegram: whitelisted chats, RESEARCH / PAPER / LIVE"]
```

## Agent roster

| Agent | Job | Main inputs | Main outputs |
|---|---|---|---|
| Boss | Schedule runs, enforce gates, rank tokens | All agent verdicts, rule status | `signals.jsonl`, run manifest |
| Collector | Discover new tokens (new pools) and established coins (trending pools), enrich, dedupe, tag `universe` | DexScreener, GeckoTerminal new/trending pools | `approved.csv`, `rejected.csv`, `raw.jsonl` |
| Security | Honeypot, mint authority, LP lock, holders, deployer | Contract data, pair data | Security verdict + risk flags |
| On-chain | Sniper wallets, smart-money flows | Transfer/Trade history | On-chain verdict |
| Market | Wash trading, exit slippage, spread, volume spike | Pair trades, quotes | Market verdict |
| Technical | Breakout, late-pump check, BTC regime | OHLCV, BTC reference | Technical verdict |
| Narrative | Theme tags and catalyst timing | Public metadata, news feeds | Narrative verdict |
| Social | Bot share, unique authors, mention velocity | Public social samples | Social verdict |
| Fundamental (Phase 6) | Presence links, CoinGecko listing, supply/market cap/FDV, GitHub repo health; transparent score over checkable weight | DexScreener pair info, GeckoTerminal token info, GitHub REST | `fundamental/{approved.csv,rejected.csv,raw.jsonl}`, fundamental verdict (`pass`/`watch`/`unknown`, never `fail`, not a veto) |
| LLM Analyst (Phase 6) | Text-only research note for the top signals: thesis, entry/invalidation conditions, risks, confidence, evidence refs; strict JSON validated | Evidence digest of top `llm.top_n` signals, strategy card id/hash | `llm_analyst/{approved.csv,rejected.csv,raw.jsonl,theses.jsonl}`; never feeds scores, vetoes, rules or the strategy hash |
| Market Regime (Phase 7) | One heuristic `risk_on` / `neutral` / `risk_off` tag from free macro sources; never scored, never a veto | Fear & Greed, CoinGecko global/markets, DefiLlama stablecoins | `market_regime/{approved.csv,rejected.csv,raw.jsonl}`, `history/market_context.jsonl` |
| Forecast Engine (Phase 7) | Per-signal growth and timing outlook: probability + 90% interval and median hours to each target, peak-return and time-to-peak range, experimental exit deadline and confidence label | Completed reference cases from watched price snapshots (`history/prices.jsonl`) or past signals | `forecast/{approved.csv,rejected.csv,raw.jsonl}`, `forecast` field on signals; never changes a score |
| Bot Payload (Phase 7) | Versioned JSON package for a future execution bot: card, forecast policy, regime, signals with forecasts | Strategy card, signals, regime snapshot | `strategy/bot_payload.json`, `strategy/bot_payloads/<run_id>.json` |
| Wallet Tracker (Phase 8) | Experimental: record every observed wallet buy/sell on analysed tokens; average-cost PnL and profitable-wallet leaderboard; follow top-wallet activity; never scored or a veto | Shared cached GeckoTerminal pool trades, `history/prices.jsonl` | `wallets/{approved.csv,rejected.csv,raw.jsonl}`, `wallets/wallet_trades.csv`, `wallets/positions.csv`, `wallets/wallets.csv`, `wallets/top_wallets.csv`, `wallets/followed_activity.csv`, `wallets/summary.json`, `wallets` block in `strategy/bot_payload.json` |
| Pattern-Miner | Winners vs matched controls, interpretable rules | Historical features at T-1h/6h/24h | `pattern_miner/{approved.csv,rejected.csv,raw.jsonl}`, `state/mined_rules.json` (experimental) |
| Backtest | Re-mine on train, confirm on validation, report on test after costs | Historical prices and decision-time features | `backtest/{approved.csv,rejected.csv,raw.jsonl}`, `state/rule_registry.json` |
| Strategy Composer | Publish one strategy card: entry filters, size, stop, TP ladder, guards, backtest evidence and a stable hash | `config.yaml`, validated rule registry, kill switch | `strategy/{approved.csv,rejected.csv,raw.jsonl,strategy_card.json,STRATEGY.md}` |
| Reporter | Short and long reports in Persian and English, built only from run files | Strategy card, signals, Phase 4 plans, paper ledger | `reporter/{approved.csv,rejected.csv,raw.jsonl}`, `reporter/reports/*.md` |
| Exit Strategist | `exit_score`, HOLD/PARTIAL/FULL_SELL, emergency exits | Latest signal evidence, price history since entry, post-entry flags, ledger positions | `exit_strategist/{approved.csv,rejected.csv,raw.jsonl}` with action, fraction and reasons |
| Capital Manager | SL, TP ladder, trailing, size vs liquidity, risk limits, PnL ledger | Operator buy intent, signal price and liquidity cap, stop rules, paper ledger | `capital_manager/{approved.csv,rejected.csv,raw.jsonl,ledger.csv}` |

Every agent writes its own `/data/<agent>/approved.csv`, `/data/<agent>/rejected.csv` (with reason) and `/data/<agent>/raw.jsonl`, even when the file is empty. Empty means "nothing passed", not "agent skipped".

## Run lifecycle

1. **Boss starts a run.** Creates `run_id` and `as_of_ts` in UTC. Loads active strategy hash and mode.
2. **Collector discovers.** Pulls new pools aged 10 minutes to 14 days on Solana, Base and BSC, plus established coins aged 14 days to 5 years from GeckoTerminal trending pools (minimum liquidity and a separate `max_tokens_per_run` slot). Writes one raw record per datapoint with source and timestamp.
3. **Gate and keep history.** New tokens inside 10 min–14 days and trending established coins inside 14 days–5 years with enough liquidity go to `approved.csv`, tagged `universe: new` or `established`. Everything else goes to `rejected.csv` with a reason code. Dead tokens stay in the archive.
4. **Agents analyse in parallel.** Security, On-chain, Market, Technical, Narrative, Social and Fundamental each read only data with `observed_ts <= as_of_ts`. Missing fields are `null` and force verdict `unknown`.
5. **Miner and Backtest update rules.** New rules start `experimental`. Only rules that pass time-split validation after costs become `validated`.
6. **Boss ranks.** Score is the weighted sum of verdicts, with weight only for validated rules. Experimental rules appear in `experimental_notes` and do not move the score. Fundamental weight is 0.8 and its `fail` can never veto.
7. **Risk plans.** Capital Manager sizes a paper plan from the operator's buy intent, liquidity cap and remaining daily budget. Exit Strategist reads open paper positions and sets `exit_score` with an action and reasoning. Neither sends an order or touches a wallet.
8. **Regime, forecast, wallets and bot package.** A single macro snapshot is stored under `market_regime/`. Before scoring, the Wallet Tracker reads the same cached pool trades as the On-chain agent for the active universe, appends new wallet buys/sells to the cumulative ledger, rebuilds positions/PnL and ranks profitable wallets; it never changes a score or veto. After scoring, every signal gets an experimental `forecast` from completed reference cases (a case enters the pool only after its full horizon has elapsed); it never changes the score. The Strategy Composer writes the card with a forecast policy section, the Reporter adds growth/timing, regime and wallet sections, and a bot payload JSON is written under `strategy/`.
9. **Strategy, optional LLM and Reporter.** The Strategy Composer writes one hash-bound strategy card and `STRATEGY.md`. If `llm.enabled` is true, the LLM Analyst asks the configured free model for a strict-JSON note on the top signals; every failure or invalid answer is a rejected row, never an exception, and nothing flows back into scores, rules or the hash. The Reporter renders the card, signals, LLM view (as text only), plans and ledger in Persian and English. Alerts go only to allowlisted chats.
10. **Operator decides.** `/approve_strategy <hash>` records an approval only when every LIVE gate passes. Any change to rules or risk limits changes the hash and voids the old approval.

## Ranking and rule status

- Verdict values: `pass`, `watch`, `fail`, `unknown`. Missing data means `unknown`, never `pass`.
- `score = sum(weight[agent] * verdict_value[agent])`, weights live in `config.yaml`.
- If no rule is validated, the signal is tagged `unvalidated_rules: true` and clearly labelled experimental.
- A signal always carries: score, per-agent verdicts, reasons, risks, `max_size_usd`, rule status and the line **"not financial advice"**.

## Telegram modes

| Mode | Signals and reports | Simulated orders | Live plans and exit alerts | How to enter |
|---|---|---|---|---|
| RESEARCH | yes | no | no | Default on start |
| PAPER | yes | yes, paper ledger only | no | `/approve_strategy` after basic gates pass |
| LIVE | yes | yes | yes | `/approve_strategy` again after all LIVE gates pass |

LIVE gates: Backtest passed on held-out time, minimum paper-trade period, strategy hash approved, kill switch off. Even in LIVE the bot sends plans and alerts only, never orders.

Commands: `/status`, `/report`, `/files`, `/strategy`, `/approve_strategy`, `/pause`, `/signals`, `/buy token amount`, `/positions`, `/sold`, `/pnl`, `/why`, `/risk`. Chats not in `telegram.allowed_chat_ids` get no response.

## Risk model

- **Never lowers stops.** A stop stored at entry can only move up. A lower value is rejected with `STOP_LOWER_DENIED` and logged.
- **Size vs liquidity.** `max_size_usd = min(user_buy_amount, liquidity_usd * max_liquidity_pct, remaining_daily_risk_budget)`.
- **TP ladder and trailing** are stored as explicit steps in the plan, not left implicit.
- **Emergency exits** fire when a post-entry Security flag appears: honeypot, mint authority active, LP unlocked, deployer dumping.
- **PnL ledger** records buys, sells, fees and slippage assumptions in `/data/capital_manager/ledger.csv`.

## Miner spec

- Winners: return at least 50% within 24h, 72h or 7d from `as_of_ts`.
- Controls: matched 3:1 on chain, age bucket, liquidity bucket and hour.
- Features taken at T-1h, T-6h and T-24h, strictly before the outcome window.
- Significance: Fisher exact or Mann-Whitney with multiple-testing correction.
- Rules must be interpretable: threshold checks or small decision trees. No black boxes.
- Time-split validation after estimated costs. Then paper-trade, watch rule decay, and honour the kill switch.

## File layout

```text
/config.yaml
/.env.example
/data/
  runs/<run_id>/manifest.json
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
  pattern_miner/{approved.csv,rejected.csv,raw.jsonl,rules.jsonl}
  backtest/{approved.csv,rejected.csv,raw.jsonl}
  reporter/{approved.csv,rejected.csv,raw.jsonl,reports/}
  strategy/{approved.csv,rejected.csv,raw.jsonl,strategy_card.json,STRATEGY.md,bot_payload.json,bot_payloads/}
  exit_strategist/{approved.csv,rejected.csv,raw.jsonl}
  capital_manager/{approved.csv,rejected.csv,raw.jsonl,ledger.csv}
  miner/{winners.csv,controls.csv,features.csv}
  state/{last_run.json,telegram.json,mined_rules.json,rule_registry.json,strategy_approval.json,kill_switch.json,llm_cache/}
  signals/signals.jsonl
  history/{prices.jsonl,market_context.jsonl}
/deploy/{Dockerfile,docker-compose.yml,entrypoint.sh,README.md}
/.github/workflows/research-desk.yml
```

## Build phases

1. **Phase 1 (built):** Collector, Security, Telegram skeleton. Stopped for approval.
2. **Phase 2 (built):** On-chain, Market, Technical, Narrative, Social.
3. **Phase 3 (built):** Pattern-Miner and Backtest.
4. **Phase 4 (built):** Exit Strategist and Capital Manager. Plans and paper ledger only; no order is sent.
5. **Phase 5 (built):** Strategy Composer, Reporter in Persian and English, and the full Telegram command set with PAPER/LIVE gates. Still read-only.
6. **Phase 6 (built):** Fundamental agent, established-token universe from GeckoTerminal trending pools, and an optional free LLM layer (local Ollama by default, any OpenAI-compatible endpoint optionally). The LLM writes text-only research notes; it never changes numbers, rules or the strategy hash. `llm.enabled` is `false` in the test fixture; the real `config.yaml` has it `true` with the local Ollama model `qwen2.5:7b-instruct`. Setting it to `false` makes the analyst record `LLM_DISABLED`.

7. **Phase 7 (built):** Market Regime snapshot, growth-and-timing Forecast Engine with watched-universe reference cases, forecast policy in the strategy card, forecast/regime report sections, a machine-readable bot payload, and always-on deployment files (`deploy/`, GitHub Actions workflow). The forecast is a raw historical base rate labelled experimental and not calibrated; it does not enter scoring or vetoes.

8. **Phase 8 (built):** Wallet Tracker that records observed buys/sells, rebuilds average-cost positions and PnL, keeps losers and low-evidence wallets, ranks profitable wallets, follows top-wallet activity, adds wallet sections to reports and the bot payload, and exposes `python -m phase1.cli wallets --top N`. Profit is estimated only from trades visible in observed pools, so it stays experimental and never enters scoring or vetoes.

Still open: vesting and audit data (no free reliable source; remain `null`), a wider established-coin scan beyond trending pools, wallet-holder and liquidity-flow enrichment, and real execution (deliberately out of scope).

Exact column contracts live in `SCHEMAS.md`. Config shape lives in `config.yaml` and `.env.example`.
