# Strategy strat-v4-96b1bc1c931c

- Hash: `sha256:96b1bc1c931c32c86eca4d9bcb0504ce18d8df30f550e40fd8c59b008401c35e`
- Version: 4
- Status: **experimental**
- Composed at: 2026-12-30T11:01:08Z (UTC)
- Mode: RESEARCH

## Universe
- Chains: base, bsc, solana
- Token age (new universe): 10.0 to 20160.0 minutes
- Established universe: enabled, 14.0 to 1825.0 days from GeckoTerminal trending pools, minimum liquidity 50000.0 USD

## Entry
- Minimum score: 50.0
- Veto on fail: market, onchain, security, technical
- Maximum risk flags: 2.0
- Active validated rules:
- none yet

## Size
- Max position: 500.0 USD
- Max share of liquidity: 2.0%
- Daily loss budget: 300.0 USD
- Minimum signal score for a plan: 50.0

## Exit
- Initial stop: 12.0%
- Stop never lowers: True
- TP ladder: 30.0% for 0.33, 60.0% for 0.33, 100.0% for 0.34
- Trailing: trigger 18.0%, stop 9.0%
- Emergency flags: deployer_dump, honeypot, lp_unlocked, mint_active
- Exit actions: HOLD, PARTIAL, FULL_SELL, EMERGENCY_EXIT

## Forecast policy (experimental)
- Method: empirical_reference_cases_v1 (base rates; not calibrated yet)
- Targets: +20% within 72h (probability and median hours to first hit), +50% within 7d (probability and median hours to first hit), +100% within 7d (probability and median hours to first hit)
- Peak window: 7d; reference cases: watched, lookback 45.0 days, minimum cases 10.0
- Exit deadline: 0.75 percentile of historical time to peak inside the peak window

## Backtest evidence
- Trades on the test slice: None
- Net return after costs: None%
- Win rate: None%
- Source: state/rule_registry.json (test)
- Missing value reason: no_validated_rules

## Approval
- Approved: False
- Approved hash: None
- Approved at: None
- Approval note: no_approval

_not financial advice. Research only: no order, wallet or exchange key is used._
