"""Free-source adapters: DexScreener, GeckoTerminal and GoPlus.

Confirmed against the providers' own API references:
- DexScreener /token-profiles/latest/v1 and /tokens/v1/{chain}/{addresses}
- GeckoTerminal /api/v2/networks/{network}/new_pools
- GoPlus /api/v1/token_security/{chain_id} and /api/v1/solana/token_security
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .infra import FetchResult, make_record
from .util import iso_from_ms, iso_from_epoch, to_number, token_key

DEX_BASE = "https://api.dexscreener.com"
GT_BASE = "https://api.geckoterminal.com/api/v2"
GOPLUS_BASE = "https://api.gopluslabs.io/api/v1"

EVM_CHAIN_IDS = {"base": "8453", "bsc": "56"}
GT_NETWORKS = {"solana": "solana", "base": "base", "bsc": "bsc"}


def _common_from_source(
    chain: str, address: str, symbol: Any, name: Any, pair_address: Any,
    dex: Any, liquidity: Any, volume: Any, price: Any, first_seen: Any,
    result: FetchResult,
) -> dict[str, Any]:
    return {
        "token_id": token_key(chain, address),
        "chain": chain,
        "address": address,
        "symbol": symbol if symbol not in ("", None) else None,
        "name": name if name not in ("", None) else None,
        "pair_address": pair_address,
        "dex": dex,
        "liquidity_usd": to_number(liquidity),
        "volume_24h_usd": to_number(volume),
        "price_usd": to_number(price),
        "first_seen_ts": first_seen,
        "source": result.source,
        "source_url": result.url,
        "observed_ts": result.observed_ts,
        "ingest_status": "ok",
    }


def _chunks(items: list[str], size: int = 30) -> list[list[str]]:
    return [items[index:index + size] for index in range(0, len(items), size)]


def discover_dexscreener(fetcher: Any, ctx: Any, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = fetcher.get_json(f"{DEX_BASE}/token-profiles/latest/v1", source="dexscreener", as_of_ts=ctx.as_of_ts)
    if not result.ok:
        records.append(make_record(ctx.run_id, "collector", "*", ctx.as_of_ts, "dexscreener", "token_profiles", None, result))
        return []

    profiles = result.payload if isinstance(result.payload, list) else []
    allowed = set(ctx.config.get("chains", []))
    by_chain: dict[str, list[str]] = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        chain = str(profile.get("chainId") or "").lower()
        address = profile.get("tokenAddress")
        if chain in allowed and address:
            by_chain.setdefault(chain, []).append(str(address))
        else:
            records.append(make_record(
                ctx.run_id, "collector", "*", ctx.as_of_ts, "dexscreener", "token_profile_skipped",
                {"chain": chain, "tokenAddress": address}, result,
            ))

    candidates: list[dict[str, Any]] = []
    for chain, addresses in by_chain.items():
        for chunk in _chunks(addresses):
            pairs_result = fetcher.get_json(
                f"{DEX_BASE}/tokens/v1/{chain}/{','.join(chunk)}",
                source="dexscreener", as_of_ts=ctx.as_of_ts,
            )
            if not pairs_result.ok:
                for address in chunk:
                    records.append(make_record(
                        ctx.run_id, "collector", token_key(chain, address), ctx.as_of_ts,
                        "dexscreener", "pair_snapshot", None, pairs_result,
                    ))
                continue
            pairs = pairs_result.payload if isinstance(pairs_result.payload, list) else []
            lowered = {address.lower(): address for address in chunk}
            best: dict[str, dict[str, Any]] = {}
            for pair in pairs:
                if not isinstance(pair, dict):
                    continue
                base = str(((pair.get("baseToken") or {}).get("address") or "")).lower()
                if base not in lowered:
                    continue
                liquidity = to_number((pair.get("liquidity") or {}).get("usd"))
                current = best.get(base)
                current_liq = to_number((current or {}).get("_liquidity"))
                if current is None or (liquidity or -1) > (current_liq or -1):
                    pair = dict(pair)
                    pair["_liquidity"] = liquidity
                    best[base] = pair
            for address in chunk:
                pair = best.get(address.lower())
                if not pair:
                    records.append(make_record(
                        ctx.run_id, "collector", token_key(chain, address), ctx.as_of_ts,
                        "dexscreener", "pair_snapshot", None, pairs_result, null_reason="no_data",
                    ))
                    continue
                base_token = pair.get("baseToken") or {}
                created = iso_from_ms(pair.get("pairCreatedAt"))
                records.append(make_record(
                    ctx.run_id, "collector", token_key(chain, address), ctx.as_of_ts,
                    "dexscreener", "pair_snapshot",
                    {"pairAddress": pair.get("pairAddress"), "pairCreatedAt": created},
                    pairs_result,
                ))
                candidates.append(_common_from_source(
                    chain=chain,
                    address=address,
                    symbol=base_token.get("symbol"),
                    name=base_token.get("name"),
                    pair_address=pair.get("pairAddress"),
                    dex=pair.get("dexId"),
                    liquidity=pair.get("liquidity", {}).get("usd") if isinstance(pair.get("liquidity"), dict) else None,
                    volume=(pair.get("volume") or {}).get("h24"),
                    price=pair.get("priceUsd"),
                    first_seen=created,
                    result=pairs_result,
                ))
    return candidates


def discover_geckoterminal(fetcher: Any, ctx: Any, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    allowed = set(ctx.config.get("chains", []))
    for chain, network in GT_NETWORKS.items():
        if chain not in allowed:
            continue
        result = fetcher.get_json(
            f"{GT_BASE}/networks/{network}/new_pools", source="geckoterminal",
            params={"include": "base_token,quote_token,dex", "page": 1}, as_of_ts=ctx.as_of_ts,
        )
        if not result.ok:
            records.append(make_record(ctx.run_id, "collector", "*", ctx.as_of_ts, "geckoterminal", "new_pools", None, result))
            continue
        payload = result.payload if isinstance(result.payload, dict) else {}
        pools = payload.get("data") or []
        included = {
            (item.get("type"), item.get("id")): item
            for item in (payload.get("included") or []) if isinstance(item, dict)
        }
        for pool in pools:
            if not isinstance(pool, dict):
                continue
            attrs = pool.get("attributes") or {}
            base_rel = ((pool.get("relationships") or {}).get("base_token") or {}).get("data") or {}
            resource_id = str(base_rel.get("id") or "")
            if "_" not in resource_id:
                continue
            address = resource_id.split("_", 1)[1]
            token_item = included.get(("token", resource_id)) or {}
            token_attrs = token_item.get("attributes") or {}
            dex_id = (((pool.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
            dex_name = (included.get(("dex", dex_id)) or {}).get("attributes", {}).get("name")
            created = iso_from_epoch(attrs.get("pool_created_at"))
            records.append(make_record(
                ctx.run_id, "collector", token_key(chain, address), ctx.as_of_ts,
                "geckoterminal", "pool_snapshot",
                {"address": attrs.get("address"), "pool_created_at": created}, result,
            ))
            candidates.append(_common_from_source(
                chain=chain,
                address=address,
                symbol=token_attrs.get("symbol"),
                name=token_attrs.get("name"),
                pair_address=attrs.get("address"),
                dex=dex_name or dex_id,
                liquidity=attrs.get("reserve_in_usd"),
                volume=(attrs.get("volume") or {}).get("h24"),
                price=attrs.get("base_token_price_usd"),
                first_seen=created,
                result=result,
            ))
    return candidates


def discover_geckoterminal_trending(
    fetcher: Any, ctx: Any, records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Established-token universe: pools trending on GeckoTerminal, marked for the age gate."""
    if (ctx.config.get("discovery.established", {}) or {}).get("enabled", False) is False:
        return []
    candidates: list[dict[str, Any]] = []
    allowed = set(ctx.config.get("chains", []))
    for chain, network in GT_NETWORKS.items():
        if chain not in allowed:
            continue
        result = fetcher.get_json(
            f"{GT_BASE}/networks/{network}/trending_pools", source="geckoterminal",
            params={"include": "base_token,quote_token,dex", "page": 1}, as_of_ts=ctx.as_of_ts,
        )
        if not result.ok:
            records.append(make_record(
                ctx.run_id, "collector", "*", ctx.as_of_ts, "geckoterminal", "trending_pools", None, result,
            ))
            continue
        payload = result.payload if isinstance(result.payload, dict) else {}
        pools = payload.get("data") or []
        included = {
            (item.get("type"), item.get("id")): item
            for item in (payload.get("included") or []) if isinstance(item, dict)
        }
        for pool in pools:
            if not isinstance(pool, dict):
                continue
            attrs = pool.get("attributes") or {}
            base_rel = ((pool.get("relationships") or {}).get("base_token") or {}).get("data") or {}
            resource_id = str(base_rel.get("id") or "")
            if "_" not in resource_id:
                continue
            address = resource_id.split("_", 1)[1]
            token_item = included.get(("token", resource_id)) or {}
            token_attrs = token_item.get("attributes") or {}
            dex_id = (((pool.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
            dex_name = (included.get(("dex", dex_id)) or {}).get("attributes", {}).get("name")
            created = iso_from_epoch(attrs.get("pool_created_at"))
            records.append(make_record(
                ctx.run_id, "collector", token_key(chain, address), ctx.as_of_ts,
                "geckoterminal", "trending_pool",
                {"address": attrs.get("address"), "pool_created_at": created}, result,
            ))
            candidates.append({
                **_common_from_source(
                    chain=chain,
                    address=address,
                    symbol=token_attrs.get("symbol"),
                    name=token_attrs.get("name"),
                    pair_address=attrs.get("address"),
                    dex=dex_name or dex_id,
                    liquidity=attrs.get("reserve_in_usd"),
                    volume=(attrs.get("volume_usd") or {}).get("h24"),
                    price=attrs.get("base_token_price_usd"),
                    first_seen=created,
                    result=result,
                ),
                "_established_candidate": True,
            })
    return candidates


DISCOVERERS: dict[str, Callable[[Any, Any, list[dict[str, Any]]], list[dict[str, Any]]]] = {
    "dexscreener": discover_dexscreener,
    "geckoterminal": discover_geckoterminal,
    "geckoterminal_trending": discover_geckoterminal_trending,
}


def _goplus_endpoint(chain: str) -> tuple[str, str] | None:
    """Return (url, cache_scope) for a supported chain, else None."""
    if chain == "solana":
        return f"{GOPLUS_BASE}/solana/token_security", "solana"
    if chain in EVM_CHAIN_IDS:
        return f"{GOPLUS_BASE}/token_security/{EVM_CHAIN_IDS[chain]}", str(EVM_CHAIN_IDS[chain])
    return None


def _goplus_memory(fetcher: Any) -> dict[str, tuple[dict[str, Any], str | None]]:
    """Per-run cache on the fetcher object: one security call per token per run."""
    cache = getattr(fetcher, "_goplus_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            setattr(fetcher, "_goplus_cache", cache)
        except (AttributeError, TypeError):
            pass
    return cache


def fetch_goplus_batch(
    ctx: Any, fetcher: Any, chain: str, addresses: list[str],
) -> tuple[dict[str, dict[str, Any]], FetchResult]:
    """Fetch GoPlus security records for the given addresses, one call per token.

    GoPlus returns only the first token when several addresses are joined, so
    requests must stay single-address. Results are cached on the fetcher for the
    rest of the run, so On-chain does not pay for the same token twice.
    """
    endpoint = _goplus_endpoint(chain)
    unique: list[str] = []
    seen: set[str] = set()
    for address in addresses:
        text = str(address or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            unique.append(text)
    if endpoint is None:
        return {}, FetchResult("goplus", "", error="unsupported_chain", detail=chain)
    if not unique:
        return {}, FetchResult("goplus", "", error="no_data", detail="no addresses to check")

    url, _scope = endpoint
    found: dict[str, dict[str, Any]] = {}
    cache = _goplus_memory(fetcher)
    last = FetchResult("goplus", url)
    for address in unique:
        result = fetcher.get_json(
            url, source="goplus", params={"contract_addresses": address},
            key_env="GOPLUS_API_KEY", as_of_ts=ctx.as_of_ts,
        )
        last = result
        if not result.ok:
            continue
        payload = result.payload if isinstance(result.payload, dict) else {}
        code = payload.get("code")
        if code not in (None, 0, "0", 1, "1"):  # GoPlus reports success as 1 ("ok" / "OK")
            result.error = "api_error"
            result.detail = f"GoPlus code={code} message={payload.get('message')}"
            continue
        raw_result = payload.get("result")
        if not isinstance(raw_result, dict):
            result.error = "no_data"
            result.detail = "no token security object in GoPlus response"
            continue
        for key, value in raw_result.items():
            if isinstance(value, dict):
                found[str(key).lower()] = value
                cache[str(key).lower()] = (value, result.observed_ts)
    if found:
        last.error = None
        last.detail = None
    return found, last


def fetch_goplus(ctx: Any, fetcher: Any, candidate: Mapping[str, Any]) -> tuple[dict[str, Any] | None, FetchResult]:
    """Return the raw GoPlus token record plus its fetch provenance."""
    chain = str(candidate.get("chain") or "")
    address = str(candidate.get("address") or "")
    if not address:
        return None, FetchResult("goplus", "", error="no_data", detail="missing token address")
    cache = _goplus_memory(fetcher)
    cached = cache.get(address.lower())
    if cached is not None:
        data, observed = cached
        return {"data": data}, FetchResult(
            "goplus", _goplus_endpoint(chain)[0] if _goplus_endpoint(chain) else "",
            payload=data, http_status=200, observed_ts=observed,
        )
    records, result = fetch_goplus_batch(ctx, fetcher, chain, [address])
    data = records.get(address.lower())
    if data is None:
        return None, result
    return {"data": data}, result
