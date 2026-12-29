"""Market regime agent: macro risk and liquidity context for every run.

One snapshot per run from free, keyless sources:

* Fear & Greed index (alternative.me),
* total market cap, BTC/ETH dominance and 24h market-cap change (CoinGecko /global),
* BTC/ETH/SOL 24h and 7d price change (CoinGecko /coins/markets),
* total stablecoin supply and its 1d/7d change (DefiLlama stablecoins).

Every value is stored with its source and timestamp; a failed request leaves
null with a null_reason and never raises. The derived ``risk_regime`` tag is a
transparent heuristic recorded as experimental. This agent does not change any
token score, veto, rule or the strategy hash.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from phase1.infra import FetchResult, make_record
from phase1.schemas import (
    COMMON_COLUMNS, REASON_COLUMNS, REGIME_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)
from phase1.util import to_number

URLS = {
    "fng": "https://api.alternative.me/fng/?limit=8",
    "global": "https://api.coingecko.com/api/v3/global",
    "markets": (
        "https://api.coingecko.com/api/v3/coins/markets"
        "?vs_currency=usd&ids=bitcoin,ethereum,solana&price_change_percentage=24h,7d"
    ),
    "stablecoins": "https://stablecoins.llama.fi/stablecoins?includePrices=true",
}
SOURCES = {
    "fng": "alternative_me",
    "global": "coingecko",
    "markets": "coingecko",
    "stablecoins": "defillama",
}
CONTEXT_FIELDS = [
    "fear_greed", "fear_greed_class", "fear_greed_change_1d",
    "btc_dominance_pct", "eth_dominance_pct", "total_market_cap_usd",
    "market_cap_change_24h_pct", "btc_24h_change_pct", "btc_7d_change_pct",
    "eth_24h_change_pct", "sol_24h_change_pct", "stablecoin_supply_usd",
    "stablecoin_change_1d_pct", "stablecoin_change_7d_pct", "risk_regime",
]


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _change_pct(latest: float | None, previous: float | None) -> float | None:
    if latest is None or previous is None or previous <= 0:
        return None
    return _round((latest / previous - 1.0) * 100.0, 4)


def _safe_number(value: Any) -> float | None:
    return to_number(value)


class MarketRegimeAgent:
    name = "market_regime"

    def __init__(self, config: Any):
        self.config = config

    def _url(self, key: str) -> str:
        configured = self.config.get(f"regime.{key}_url")
        return str(configured or URLS[key])

    def _fetch(self, ctx: Any, fetcher: Any, key: str) -> tuple[FetchResult, Any]:
        try:
            result = fetcher.get_json(
                self._url(key), source=SOURCES[key], as_of_ts=ctx.as_of_ts,
            )
        except Exception as exc:  # a broken source must never stop the run
            return FetchResult(SOURCES[key], self._url(key), error="api_error", detail=str(exc)[:200]), None
        return result, (result.payload if result.ok else None)

    # ------------------------------------------------------------------ parsers
    def _parse_fng(self, payload: Any) -> dict[str, Any]:
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return {"fear_greed": None, "fear_greed_class": None, "fear_greed_change_1d": None}
        cleaned = []
        for item in rows:
            if not isinstance(item, Mapping):
                continue
            value = _safe_number(item.get("value"))
            stamp = _safe_number(item.get("timestamp"))
            if value is None:
                continue
            cleaned.append((stamp or 0, value, str(item.get("value_classification") or "")))
        cleaned.sort(key=lambda entry: entry[0], reverse=True)
        if not cleaned:
            return {"fear_greed": None, "fear_greed_class": None, "fear_greed_change_1d": None}
        latest = cleaned[0]
        previous = cleaned[1] if len(cleaned) > 1 else None
        return {
            "fear_greed": _round(latest[1], 2),
            "fear_greed_class": latest[2] or None,
            "fear_greed_change_1d": _round(latest[1] - previous[1], 2) if previous else None,
        }

    def _parse_global(self, payload: Any) -> dict[str, Any]:
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, Mapping):
            return {
                "btc_dominance_pct": None, "eth_dominance_pct": None,
                "total_market_cap_usd": None, "market_cap_change_24h_pct": None,
            }
        percentages = data.get("market_cap_percentage") if isinstance(data.get("market_cap_percentage"), Mapping) else {}
        caps = data.get("total_market_cap") if isinstance(data.get("total_market_cap"), Mapping) else {}
        return {
            "btc_dominance_pct": _round(_safe_number(percentages.get("btc")), 4),
            "eth_dominance_pct": _round(_safe_number(percentages.get("eth")), 4),
            "total_market_cap_usd": _round(_safe_number(caps.get("usd")), 2),
            "market_cap_change_24h_pct": _round(_safe_number(data.get("market_cap_change_percentage_24h_usd")), 4),
        }

    def _parse_markets(self, payload: Any) -> dict[str, Any]:
        fields = {
            "btc_24h_change_pct": None, "btc_7d_change_pct": None,
            "eth_24h_change_pct": None, "sol_24h_change_pct": None,
        }
        if not isinstance(payload, list):
            return fields
        by_symbol = {
            str(item.get("symbol") or "").lower(): item
            for item in payload if isinstance(item, Mapping)
        }
        btc = by_symbol.get("btc") or {}
        eth = by_symbol.get("eth") or {}
        sol = by_symbol.get("sol") or {}
        fields["btc_24h_change_pct"] = _round(_safe_number(btc.get("price_change_percentage_24h_in_currency")), 4)
        fields["btc_7d_change_pct"] = _round(_safe_number(btc.get("price_change_percentage_7d_in_currency")), 4)
        fields["eth_24h_change_pct"] = _round(_safe_number(eth.get("price_change_percentage_24h_in_currency")), 4)
        fields["sol_24h_change_pct"] = _round(_safe_number(sol.get("price_change_percentage_24h_in_currency")), 4)
        return fields

    def _parse_stablecoins(self, payload: Any) -> dict[str, Any]:
        assets = payload.get("peggedAssets") if isinstance(payload, Mapping) else None
        if not isinstance(assets, list) or not assets:
            return {
                "stablecoin_supply_usd": None, "stablecoin_change_1d_pct": None,
                "stablecoin_change_7d_pct": None,
            }

        def circulating(asset: Mapping[str, Any], key: str) -> float:
            bucket = asset.get(key)
            if not isinstance(bucket, Mapping):
                return 0.0
            value = _safe_number(bucket.get("peggedUSD"))
            return value if value is not None and value > 0 else 0.0

        current = sum(circulating(asset, "circulating") for asset in assets if isinstance(asset, Mapping))
        previous_day = sum(circulating(asset, "circulatingPrevDay") for asset in assets if isinstance(asset, Mapping))
        previous_week = sum(circulating(asset, "circulatingPrevWeek") for asset in assets if isinstance(asset, Mapping))
        if current <= 0:
            return {
                "stablecoin_supply_usd": None, "stablecoin_change_1d_pct": None,
                "stablecoin_change_7d_pct": None,
            }
        return {
            "stablecoin_supply_usd": _round(current, 2),
            "stablecoin_change_1d_pct": _change_pct(current, previous_day),
            "stablecoin_change_7d_pct": _change_pct(current, previous_week),
        }

    def _risk_regime(self, fields: Mapping[str, Any]) -> tuple[str | None, list[str]]:
        btc = fields.get("btc_24h_change_pct")
        fng = fields.get("fear_greed")
        stable = fields.get("stablecoin_change_7d_pct")
        if btc is None and fng is None:
            return None, ["not enough macro data for a regime tag"]
        off_btc = float(self.config.get("regime.risk_off_btc_24h_pct", -3.0))
        off_fng = float(self.config.get("regime.risk_off_fng", 20))
        on_btc = float(self.config.get("regime.risk_on_btc_24h_pct", 2.0))
        on_fng = float(self.config.get("regime.risk_on_fng", 55))
        if (btc is not None and btc <= off_btc) or (fng is not None and fng <= off_fng):
            reasons = []
            if btc is not None and btc <= off_btc:
                reasons.append(f"BTC 24h {btc}% is at or below {off_btc}%")
            if fng is not None and fng <= off_fng:
                reasons.append(f"Fear & Greed {fng} is at or below {off_fng}")
            return "risk_off", reasons
        if btc is not None and btc >= on_btc and fng is not None and fng >= on_fng \
                and (stable is None or stable >= 0):
            return "risk_on", [f"BTC 24h {btc}% >= {on_btc}%, Fear & Greed {fng} >= {on_fng}, stablecoin supply not shrinking"]
        return "neutral", ["no risk-off or risk-on threshold fully met"]

    def _observed(self, *results: FetchResult) -> str | None:
        stamps = [item.observed_ts for item in results if item.ok and item.observed_ts]
        return max(stamps) if stamps else None

    # ---------------------------------------------------------------------- run
    def run(self, ctx: Any, fetcher: Any) -> dict[str, Any]:
        directory = ctx.config.path("storage.root") / self.name
        ensure_agent_files(directory, REGIME_COLUMNS)
        fetches = {key: self._fetch(ctx, fetcher, key) for key in URLS}
        results = {key: fetches[key][0] for key in URLS}
        payloads = {key: fetches[key][1] for key in URLS}

        fields: dict[str, Any] = {}
        fields.update(self._parse_fng(payloads["fng"]))
        fields.update(self._parse_global(payloads["global"]))
        fields.update(self._parse_markets(payloads["markets"]))
        fields.update(self._parse_stablecoins(payloads["stablecoins"]))
        regime, regime_reasons = self._risk_regime(fields)
        fields["risk_regime"] = regime
        reasons = list(regime_reasons)
        for key in ("fng", "global", "markets", "stablecoins"):
            if not results[key].ok:
                reasons.append(f"{key} unavailable: {results[key].error or 'no_data'}")
        observed = self._observed(*results.values())
        context = {
            "status": "ok" if any(fields[name] is not None for name in CONTEXT_FIELDS if name != "risk_regime") else "unavailable",
            "as_of_ts": ctx.as_of_ts,
            "observed_ts": observed,
            "source": self.name,
            **fields,
            "reasons": reasons,
        }
        context["risk_regime"] = regime

        row = {
            **blank_row([*COMMON_COLUMNS, *REGIME_COLUMNS]),
            "run_id": ctx.run_id,
            "token_id": "market",
            "as_of_ts": ctx.as_of_ts,
            "observed_ts": observed,
            "source": self.name,
            **{name: fields.get(name) for name in CONTEXT_FIELDS},
            "reasons": json.dumps(reasons, ensure_ascii=False),
        }
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        if context["status"] == "ok":
            approved.append(row)
        else:
            rejected.append({
                **row,
                "reason_code": "NO_REGIME_DATA",
                "reason_detail": "; ".join(reasons) or "no macro source answered",
            })

        records: list[dict[str, Any]] = []
        fng_fields = ("fear_greed", "fear_greed_class", "fear_greed_change_1d")
        global_fields = ("btc_dominance_pct", "eth_dominance_pct", "total_market_cap_usd", "market_cap_change_24h_pct")
        market_fields = ("btc_24h_change_pct", "btc_7d_change_pct", "eth_24h_change_pct", "sol_24h_change_pct")
        stable_fields = ("stablecoin_supply_usd", "stablecoin_change_1d_pct", "stablecoin_change_7d_pct")
        for names, key in ((fng_fields, "fng"), (global_fields, "global"), (market_fields, "markets"), (stable_fields, "stablecoins")):
            for name in names:
                records.append(make_record(
                    ctx.run_id, self.name, "market", ctx.as_of_ts, SOURCES[key], name,
                    fields.get(name), results[key] if results[key].ok else results[key],
                ))
        for item in records:
            if item["value"] is None and item["null_reason"] is None:
                item["null_reason"] = "api_error"
        records.append(make_record(
            ctx.run_id, self.name, "market", ctx.as_of_ts, "derived", "risk_regime",
            regime, None, "insufficient_macro_data" if regime is None else None,
        ))

        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *REGIME_COLUMNS], approved)
        write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *REGIME_COLUMNS], rejected)
        append_jsonl(directory / "raw.jsonl", records)
        append_jsonl(ctx.config.path("storage.root") / "history" / "market_context.jsonl", [{
            "run_id": ctx.run_id,
            **{key: context.get(key) for key in (
                "as_of_ts", "observed_ts", "status", "fear_greed", "fear_greed_class",
                "fear_greed_change_1d", "btc_dominance_pct", "eth_dominance_pct",
                "total_market_cap_usd", "market_cap_change_24h_pct", "btc_24h_change_pct",
                "btc_7d_change_pct", "eth_24h_change_pct", "sol_24h_change_pct",
                "stablecoin_supply_usd", "stablecoin_change_1d_pct",
                "stablecoin_change_7d_pct", "risk_regime",
            )},
        }])
        return {**context, "approved": len(approved), "rejected": len(rejected)}
