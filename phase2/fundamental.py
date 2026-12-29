"""Fundamental agent: presence and tokenomics checks from free, keyless sources.

Every field is either fetched with provenance or left ``null`` with a reason.
Vesting schedules and audits have no free, reliable source here, so they are
always ``null`` (reason ``no_free_source``) rather than guessed from a website.

Verdicts are ``pass``, ``watch`` or ``unknown``. Thin presence lowers the score
but never produces ``fail``: missing social links are weak evidence, not fraud.
"""

from __future__ import annotations

import re
from typing import Any

from phase1.schemas import FUNDAMENTAL_COLUMNS
from phase1.util import flag, iso_from_epoch, parse_ts, to_number

from .base import Analysis, BaseAgent, reason

GT_BASE = "https://api.geckoterminal.com/api/v2"
DEX_BASE = "https://api.dexscreener.com"
GH_BASE = "https://api.github.com"
GT_NETWORKS = {"solana": "solana", "base": "base", "bsc": "bsc"}
GITHUB_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")

WEIGHTS = {
    "website": 20.0, "twitter": 15.0, "telegram": 10.0, "discord": 5.0,
    "coingecko_listed": 10.0, "supply": 10.0, "github": 15.0, "fdv_to_market_cap": 15.0,
}


def _same_chain_address(chain: str, left: Any, right: Any) -> bool:
    if not left or not right:
        return False
    if chain == "solana":
        return str(left) == str(right)
    return str(left).lower() == str(right).lower()


class FundamentalAgent(BaseAgent):
    name = "fundamental"
    columns = FUNDAMENTAL_COLUMNS

    def _profile(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> tuple[dict[str, Any] | None, Any]:
        chain = str(candidate.get("chain") or "")
        address = str(candidate.get("address") or "")
        if not chain or not address:
            return None, None
        result = fetcher.get_json(
            f"{DEX_BASE}/tokens/v1/{chain}/{address}", source="dexscreener", as_of_ts=ctx.as_of_ts,
        )
        if not result.ok or not isinstance(result.payload, list):
            return None, result
        best: dict[str, Any] | None = None
        best_liq = -1.0
        for pair in result.payload:
            if not isinstance(pair, dict):
                continue
            base = (pair.get("baseToken") or {}).get("address")
            if not _same_chain_address(chain, base, address):
                continue
            liquidity = to_number((pair.get("liquidity") or {}).get("usd")) or 0.0
            if liquidity > best_liq:
                best, best_liq = pair, liquidity
        if best is None:
            return None, result
        info = best.get("info") if isinstance(best.get("info"), dict) else {}
        websites = [
            str(item.get("url")) for item in (info.get("websites") or [])
            if isinstance(item, dict) and item.get("url")
        ]
        socials = [
            {"type": str(item.get("type") or "").lower(), "url": str(item.get("url") or "")}
            for item in (info.get("socials") or []) if isinstance(item, dict) and item.get("url")
        ]
        links = websites + [item["url"] for item in socials]
        return {"websites": websites, "socials": socials, "links": links}, result

    def _token_info(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> tuple[dict[str, Any] | None, Any]:
        network = GT_NETWORKS.get(str(candidate.get("chain") or ""))
        address = str(candidate.get("address") or "")
        if not network or not address:
            return None, None
        result = fetcher.get_json(
            f"{GT_BASE}/networks/{network}/tokens/{address}", source="geckoterminal", as_of_ts=ctx.as_of_ts,
        )
        if not result.ok or not isinstance(result.payload, dict):
            return None, result
        data = result.payload.get("data") if isinstance(result.payload.get("data"), dict) else {}
        attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else None
        return attrs, result

    def _github(self, ctx: Any, fetcher: Any, url: str) -> tuple[dict[str, Any] | None, Any]:
        match = GITHUB_RE.search(url)
        if not match:
            return None, None
        owner, repo = match.group(1), match.group(2).removesuffix(".git")
        result = fetcher.get_json(
            f"{GH_BASE}/repos/{owner}/{repo}", source="github", key_env="GITHUB_TOKEN", as_of_ts=ctx.as_of_ts,
        )
        if not result.ok or not isinstance(result.payload, dict):
            return None, result
        payload = result.payload
        pushed = parse_ts(payload.get("pushed_at"))
        return {
            "stars": to_number(payload.get("stargazers_count")),
            "last_push_ts": pushed.strftime("%Y-%m-%dT%H:%M:%SZ") if pushed else None,
            "archived": flag(payload.get("archived")),
        }, result

    def analyse(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> Analysis:
        token_id = str(candidate.get("token_id") or "unknown")
        analysis = Analysis()
        fields: dict[str, Any] = {column: None for column in FUNDAMENTAL_COLUMNS if column != "reasons"}
        records = analysis.records

        # --- presence metadata (DexScreener pair info) ---
        meta, profile_result = self._profile(ctx, fetcher, candidate)
        profile_ok = meta is not None
        profile_error = None if profile_result is None else (profile_result.error or "no_matching_pair")
        links = meta["links"] if meta else []
        social_types = {item["type"] for item in meta["socials"]} if meta else set()
        lowered = [item.lower() for item in links]
        website_present = any("github.com" not in item for item in meta["websites"]) if meta else None
        twitter_present = ("twitter" in social_types or "x" in social_types
                           or any("twitter.com" in item or "//x.com" in item for item in lowered)) if meta else None
        telegram_present = "telegram" in social_types if meta else None
        discord_present = "discord" in social_types if meta else None
        github_link = next((item for item in links if "github.com/" in item.lower()), None) if meta else None

        presence = {
            "website_present": website_present, "twitter_present": twitter_present,
            "telegram_present": telegram_present, "discord_present": discord_present,
            "github_url": github_link,
        }
        for field_name, value in presence.items():
            fields[field_name] = value
            records.append(self.record(
                ctx, self.name, token_id, "dexscreener", field_name, value, profile_result,
                profile_error if value is None else None,
            ))

        # --- tokenomics and listing (GeckoTerminal token info) ---
        gt_attrs, gt_result = self._token_info(ctx, fetcher, candidate)
        gt_ok = gt_attrs is not None
        gt_error = None if gt_ok else (
            gt_result.error if gt_result is not None else "unsupported_chain"
        )
        listed = bool(gt_attrs.get("coingecko_coin_id")) if gt_ok else None
        supply = to_number(gt_attrs.get("total_supply")) if gt_ok else None
        market_cap = to_number(gt_attrs.get("market_cap_usd")) if gt_ok else None
        fdv = to_number(gt_attrs.get("fdv_usd")) if gt_ok else None
        ratio = round(fdv / market_cap, 4) if fdv is not None and market_cap and market_cap > 0 else None
        for field_name, value, source_result, null_reason in (
            ("coingecko_listed", listed, gt_result, gt_error),
            ("total_supply", supply, gt_result, gt_error),
            ("market_cap_usd", market_cap, gt_result, gt_error),
            ("fdv_usd", fdv, gt_result, gt_error),
            ("fdv_to_market_cap", ratio, gt_result, gt_error or "no_data"),
        ):
            fields[field_name] = value
            records.append(self.record(
                ctx, self.name, token_id, "geckoterminal", field_name, value, source_result,
                null_reason if value is None else None,
            ))

        # --- GitHub repository health, only when the metadata links one ---
        repo, gh_result = (None, None)
        gh_error = "no_github_link"
        if github_link:
            repo, gh_result = self._github(ctx, fetcher, github_link)
            if repo is None:
                gh_error = "invalid_github_url" if gh_result is None else (gh_result.error or "no_data")
        fields["github_stars"] = repo["stars"] if repo else None
        fields["github_last_push_ts"] = repo["last_push_ts"] if repo else None
        fields["github_archived"] = repo["archived"] if repo else None
        for field_name in ("github_stars", "github_last_push_ts", "github_archived"):
            records.append(self.record(
                ctx, self.name, token_id, "github", field_name, fields[field_name], gh_result,
                gh_error if fields[field_name] is None else None,
            ))

        # --- fields with no free, reliable source ---
        for field_name in ("vesting_known", "audit_known"):
            records.append(self.record(
                ctx, self.name, token_id, "none", field_name, None, null_reason="no_free_source",
            ))

        # --- transparent weighted score over the components we could check ---
        earned = 0.0
        known = 0.0

        def component(weight: float, value: bool | None) -> None:
            nonlocal earned, known
            if value is None:
                return
            known += weight
            if value:
                earned += weight

        component(WEIGHTS["website"], website_present)
        component(WEIGHTS["twitter"], twitter_present)
        component(WEIGHTS["telegram"], telegram_present)
        component(WEIGHTS["discord"], discord_present)
        component(WEIGHTS["coingecko_listed"], listed)
        component(WEIGHTS["supply"], None if supply is None else supply > 0)
        if meta is not None:
            if github_link is None:
                component(WEIGHTS["github"], False)
            elif repo is not None and repo["archived"] is not True:
                component(WEIGHTS["github"], True)
        component(WEIGHTS["fdv_to_market_cap"], None if ratio is None else ratio <= 1.5)

        score = round(100.0 * earned / known, 2) if known > 0 else None
        fields["fundamental_score"] = score
        records.append(self.record(
            ctx, self.name, token_id, "derived", "fundamental_score", score, null_reason="no_data",
        ))

        safety = "github.com" in " ".join(lowered)
        observed = (profile_result.observed_ts if profile_ok else None) or (
            gt_result.observed_ts if gt_ok else None
        ) or candidate.get("observed_ts")
        source = "dexscreener" if profile_ok else ("geckoterminal" if gt_ok else "none")
        if score is None:
            analysis.fields = fields
            analysis.verdict = "unknown"
            analysis.code = "DATA_INCOMPLETE"
            analysis.reasons = [reason("no profile or token metadata available", source, observed)]
            return analysis

        pass_score = float(self.config.get("agents.fundamental.pass_score", 60))
        watch_score = float(self.config.get("agents.fundamental.watch_score", 30))
        if score >= pass_score:
            verdict = "pass"
        else:
            verdict = "watch"
        fields["reasons"] = None
        analysis.fields = fields
        analysis.verdict = verdict
        analysis.code = None if verdict == "pass" else "THIN_FUNDAMENTALS"
        analysis.reasons = [reason(
            f"fundamental score {score}/100 over {known:g} checkable weight; website={website_present}, "
            f"twitter={twitter_present}, telegram={telegram_present}, discord={discord_present}, "
            f"coingecko_listed={listed}, github={'yes' if safety else 'no'}, "
            f"fdv/market_cap={ratio}; vesting and audit unknown (no_free_source)",
            source, observed,
        )]
        return analysis
