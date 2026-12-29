"""Shared Phase 2 data access: trades, OHLCV and the BTC regime reference.

Endpoints confirmed against the CoinGecko/GeckoTerminal API references:
- GET /api/v2/networks/{network}/pools/{pool_address}/trades (last 300, newest first)
- GET /api/v2/networks/{network}/pools/{pool_address}/ohlcv/{timeframe}
- GET /api/v3/simple/price?ids=bitcoin&vs_currencies=usd&include_24hr_change=true

Time-series rows whose own timestamp (or candle interval) reaches past
`as_of_ts` are dropped here, before any agent can use them.
"""

from __future__ import annotations

import json
from statistics import median
from typing import Any

from phase1.infra import FetchResult
from phase1.util import iso_from_epoch, parse_ts, to_number

GT_BASE = "https://api.geckoterminal.com/api/v2"
CG_BASE = "https://api.coingecko.com/api/v3"
GT_NETWORKS = {"solana": "solana", "base": "base", "bsc": "bsc"}


def _unavailable(source: str, error: str, detail: str) -> FetchResult:
    return FetchResult(source, "", error=error, detail=detail)


def provider_result(candidate: dict[str, Any]) -> FetchResult:
    """Re-use a candidate's collector provenance for a field derived from it."""
    return FetchResult(
        source=str(candidate.get("source") or "unknown"),
        url=str(candidate.get("source_url") or ""),
        payload={},
        http_status=200,
        observed_ts=candidate.get("observed_ts"),
    )


def _target(ctx: Any, candidate: dict[str, Any]) -> tuple[str | None, str | None, FetchResult | None]:
    chain = str(candidate.get("chain") or "")
    network = GT_NETWORKS.get(chain)
    pair = candidate.get("pair_address")
    if not network:
        return None, None, _unavailable("geckoterminal", "unsupported_chain", chain or "missing chain")
    if not pair:
        return None, None, _unavailable("geckoterminal", "no_data", "no pair_address for token")
    return network, str(pair), None


def _as_of_epoch(ctx: Any) -> int:
    parsed = parse_ts(ctx.as_of_ts)
    return int(parsed.timestamp()) if parsed else 0


def _safe_epoch(value: Any) -> int:
    parsed = parse_ts(value)
    return int(parsed.timestamp()) if parsed else 0


def _same_address(chain: str, left: Any, right: Any) -> bool:
    if not left or not right:
        return False
    if chain == "solana":
        return str(left) == str(right)
    return str(left).lower() == str(right).lower()


def fetch_trades(ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> tuple[list[dict[str, Any]], FetchResult]:
    """Return trades with provider timestamps strictly at or before as_of_ts.

    The response is cached per run context, fetcher and pool so several agents
    (On-chain, Wallet tracker) can share one free-tier call. Callers treat the
    returned rows as read-only.
    """
    network, pair, problem = _target(ctx, candidate)
    if problem:
        return [], problem
    cache = getattr(ctx, "_trades_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            setattr(ctx, "_trades_cache", cache)
        except Exception:
            cache = None
    key = (id(fetcher), str(candidate.get("token_id") or ""), pair, ctx.as_of_ts)
    if cache is not None and key in cache:
        cached_trades, cached_result = cache[key]
        return list(cached_trades), cached_result
    limit = int(ctx.config.get("sources.trades_limit", 300) or 300)
    url = f"{GT_BASE}/networks/{network}/pools/{pair}/trades"
    result = fetcher.get_json(
        url, source="geckoterminal",
        params={"limit": limit}, as_of_ts=ctx.as_of_ts,
    )
    if not result.ok:
        return [], result
    payload = result.payload if isinstance(result.payload, dict) else {}
    cutoff = _as_of_epoch(ctx)
    chain = str(candidate.get("chain") or "")
    address = str(candidate.get("address") or "")
    trades: list[dict[str, Any]] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        attrs = item.get("attributes") or {}
        stamp = iso_from_epoch(attrs.get("block_timestamp"))
        epoch = int(parse_ts(stamp).timestamp()) if parse_ts(stamp) else 0
        if not epoch or epoch > cutoff:
            continue
        kind = str(attrs.get("kind") or "").lower() or None
        from_addr = attrs.get("from_token_address")
        to_addr = attrs.get("to_token_address")
        if _same_address(chain, to_addr, address):
            side, price = "buy", to_number(attrs.get("price_to_in_usd"))
        elif _same_address(chain, from_addr, address):
            side, price = "sell", to_number(attrs.get("price_from_in_usd"))
        else:
            side, price = kind, None
        trades.append({
            "ts": stamp,
            "epoch": epoch,
            "side": side,
            "kind": kind,
            "volume_usd": to_number(attrs.get("volume_in_usd")),
            "trader": attrs.get("tx_from_address") or attrs.get("trader_address"),
            "price_usd": price,
            "tx_hash": attrs.get("tx_hash"),
            "is_anomalous": attrs.get("is_anomalous"),
        })
    if cache is not None:
        cache[key] = (trades, result)
    return trades, result


def _interval_seconds(timeframe: str, aggregate: int) -> int:
    unit = {"minute": 60, "hour": 3600, "day": 86400}.get(timeframe, 60)
    return unit * max(1, aggregate)


def fetch_ohlcv(
    ctx: Any, fetcher: Any, candidate: dict[str, Any],
    *, timeframe: str | None = None, aggregate: int | None = None, limit: int = 100,
) -> tuple[list[dict[str, Any]], FetchResult]:
    """Return OHLCV candles whose full interval ends at or before as_of_ts."""
    network, pair, problem = _target(ctx, candidate)
    if problem:
        return [], problem
    timeframe = timeframe or str(ctx.config.get("sources.ohlcv_timeframe", "minute"))
    aggregate = int(aggregate or ctx.config.get("sources.ohlcv_aggregate", 15))
    cutoff = _as_of_epoch(ctx)
    params = {
        "aggregate": str(aggregate),
        "limit": str(limit),
        "currency": "usd",
        "token": "base",
        "before_timestamp": str(cutoff),
    }
    url = f"{GT_BASE}/networks/{network}/pools/{pair}/ohlcv/{timeframe}"
    result = fetcher.get_json(url, source="geckoterminal", params=params, as_of_ts=ctx.as_of_ts)
    if not result.ok:
        return [], result
    payload = result.payload if isinstance(result.payload, dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
    rows = attrs.get("ohlcv_list") or []
    interval = _interval_seconds(timeframe, aggregate)
    candles: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        try:
            stamp = int(float(row[0]))
        except (TypeError, ValueError):
            continue
        if stamp + interval > cutoff:  # the candle may contain trades after the snapshot
            continue
        candles.append({
            "ts": stamp,
            "open": to_number(row[1]),
            "high": to_number(row[2]),
            "low": to_number(row[3]),
            "close": to_number(row[4]),
            "volume": to_number(row[5]),
        })
    candles.sort(key=lambda item: item["ts"])
    return candles, result


def fetch_btc(ctx: Any, fetcher: Any) -> tuple[dict[str, Any], FetchResult]:
    """BTC 24h reference, cached per run so it costs one call for all tokens."""
    cached = getattr(ctx, "_btc_snapshot", None)
    if cached and cached.get("as_of_ts") == ctx.as_of_ts:
        return cached["snapshot"], cached["result"]
    url = f"{CG_BASE}/simple/price"
    result = fetcher.get_json(
        url, source="coingecko",
        params={
            "ids": "bitcoin", "vs_currencies": "usd",
            "include_24hr_change": "true", "include_last_updated_at": "true",
        },
        as_of_ts=ctx.as_of_ts,
    )
    snapshot: dict[str, Any] = {"usd": None, "change_24h_pct": None, "last_updated_ts": None}
    if result.ok and isinstance(result.payload, dict):
        btc = result.payload.get("bitcoin") if isinstance(result.payload.get("bitcoin"), dict) else {}
        stamp = iso_from_epoch(btc.get("last_updated_at"))
        parsed = parse_ts(stamp)
        if parsed and parsed.timestamp() <= _as_of_epoch(ctx):
            snapshot = {
                "usd": to_number(btc.get("usd")),
                "change_24h_pct": to_number(btc.get("usd_24h_change")),
                "last_updated_ts": stamp,
            }
        else:
            result.error = result.error or "late_data"
            result.detail = "BTC price timestamp is missing or later than as_of_ts"
    ctx._btc_snapshot = {"as_of_ts": ctx.as_of_ts, "snapshot": snapshot, "result": result}
    return snapshot, result


def load_operator_file(config: Any, dotted: str) -> Any:
    """Read an operator-supplied JSON file. Absent means unknown, never invented."""
    path = config.path(dotted)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def spread_pct(trades: list[dict[str, Any]]) -> float | None:
    buys = [item["price_usd"] for item in trades if item["side"] == "buy" and item["price_usd"]]
    sells = [item["price_usd"] for item in trades if item["side"] == "sell" and item["price_usd"]]
    if not buys or not sells:
        return None
    mid = (median(buys) + median(sells)) / 2
    if mid <= 0:
        return None
    return round(max(0.0, 100 * (median(sells) - median(buys)) / mid), 4)
