"""Security agent: honeypot, mint, LP lock, holders and deployer checks."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from .infra import make_record
from .schemas import (
    COMMON_COLUMNS, REASON_COLUMNS, SECURITY_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)
from .sources import fetch_goplus_batch
from .util import flag, iso_from_epoch, to_percent

FIELDS = [
    "is_honeypot", "contract_verified", "owner_can_mint", "mint_authority_revoked",
    "lp_locked", "lp_lock_pct", "lp_unlock_ts", "top10_holder_pct",
    "deployer_holder_pct", "buy_tax_pct", "sell_tax_pct",
    "cannot_sell_all", "transfer_pausable", "blacklisted",
]


def _percent_of(holder: Mapping[str, Any]) -> float | None:
    return to_percent(holder.get("percent"))


def _holder_concentration(holders: Any) -> float | None:
    if not isinstance(holders, list) or not holders:
        return None
    values = [_percent_of(item) for item in holders[:10] if isinstance(item, dict)]
    values = [value for value in values if value is not None]
    return round(sum(values), 4) if values else None


def _deployer_percent(holders: Any, deployer_address: Any) -> float | None:
    if not deployer_address or not isinstance(holders, list):
        return None
    wanted = str(deployer_address).lower()
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        tagged = "deployer" in str(holder.get("tag") or "").lower()
        address = str(holder.get("address") or holder.get("token_account") or "").lower()
        if tagged or (wanted and address == wanted):
            return _percent_of(holder)
    return None


def _lp_state(holders: Any) -> tuple[bool | None, float | None, str | None]:
    if not isinstance(holders, list) or not holders:
        return None, None, None
    locked: list[float] = []
    unlocks: list[datetime] = []
    saw_entry = False
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        saw_entry = True
        if flag(holder.get("is_locked")) is True:
            percent = _percent_of(holder)
            if percent is not None:
                locked.append(percent)
            for detail in holder.get("locked_detail") or []:
                end = iso_from_epoch((detail or {}).get("end_time"))
                if end:
                    unlocks.append(datetime.strptime(end, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
    if not saw_entry:
        return None, None, None
    is_locked = bool(locked)
    unlock_ts = None
    if unlocks:
        unlock_ts = min(unlocks).strftime("%Y-%m-%dT%H:%M:%SZ")
    return is_locked, round(sum(locked), 4) if locked else 0.0, unlock_ts


def _parse_evm(data: Mapping[str, Any]) -> dict[str, Any]:
    mintable = flag(data.get("is_mintable"))
    owner = data.get("owner_address")
    if mintable is None:
        can_mint, revoked = None, None
    elif owner == "":
        can_mint, revoked = False, True
    else:
        can_mint, revoked = mintable, not mintable
    return {
        "is_honeypot": flag(data.get("is_honeypot")),
        "contract_verified": flag(data.get("is_open_source")),
        "owner_can_mint": can_mint,
        "mint_authority_revoked": revoked,
        "top10_holder_pct": _holder_concentration(data.get("holders")),
        "deployer_holder_pct": _deployer_percent(data.get("holders"), data.get("creator_address")),
        "buy_tax_pct": to_percent(data.get("buy_tax")),
        "sell_tax_pct": to_percent(data.get("sell_tax")),
        "cannot_sell_all": flag(data.get("cannot_sell_all")),
        "transfer_pausable": flag(data.get("transfer_pausable")),
        "blacklisted": flag(data.get("is_blacklisted")),
    }


def _parse_solana(data: Mapping[str, Any]) -> dict[str, Any]:
    mintable_obj = data.get("mintable") if isinstance(data.get("mintable"), dict) else {}
    mintable = flag(mintable_obj.get("status"))
    creator_obj = data.get("creator") if isinstance(data.get("creator"), dict) else {}
    freezable_obj = data.get("freezable") if isinstance(data.get("freezable"), dict) else {}
    return {
        "is_honeypot": None,  # GoPlus Solana API has no honeypot field
        "contract_verified": None,
        "owner_can_mint": mintable,
        "mint_authority_revoked": None if mintable is None else not mintable,
        "top10_holder_pct": _holder_concentration(data.get("holders")),
        "deployer_holder_pct": _deployer_percent(data.get("holders"), creator_obj.get("address")),
        "buy_tax_pct": None,
        "sell_tax_pct": None,
        "cannot_sell_all": flag(data.get("non_transferable")),
        "transfer_pausable": flag(freezable_obj.get("status")),
        "blacklisted": flag((data.get("transfer_hook") or {}).get("malicious_address")),
    }


class SecurityAnalyzer:
    def __init__(self, config: Any):
        self.config = config

    def run(self, ctx: Any, fetcher: Any, candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        directory = ctx.config.path("storage.root") / "security"
        ensure_agent_files(directory, SECURITY_COLUMNS)
        records: list[dict[str, Any]] = []
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        chain_columns = [*COMMON_COLUMNS, *SECURITY_COLUMNS]

        grouped: dict[str, list[dict[str, Any]]] = {}
        for candidate in candidates:
            grouped.setdefault(str(candidate.get("chain") or ""), []).append(candidate)

        for chain, items in grouped.items():
            addresses = [str(item.get("address") or "") for item in items]
            security_by_address, batch_result = fetch_goplus_batch(ctx, fetcher, chain, addresses)
            for candidate in items:
                token_id = candidate.get("token_id") or "unknown"
                address = str(candidate.get("address") or "").lower()
                raw = security_by_address.get(address)
                security = {"data": raw} if raw is not None else None
                records.append(make_record(
                    ctx.run_id, "security", token_id, ctx.as_of_ts, "goplus",
                    "security_snapshot", security["data"] if security else None, batch_result,
                ))
                if security is None:
                    row = self._row(candidate, {key: None for key in FIELDS}, "unknown", [], None)
                    if batch_result.error is None and batch_result.ok:
                        code = "DATA_INCOMPLETE"
                        detail = "token missing from the GoPlus batch response"
                    else:
                        code = "API_ERROR"
                        detail = batch_result.detail or batch_result.error or "no security data"
                    rejected.append({**row, "reason_code": code, "reason_detail": detail})
                    continue

                parsed = _parse_evm(security["data"]) if candidate.get("chain") != "solana" else _parse_solana(security["data"])
                lp_locked, lp_pct, lp_unlock = _lp_state(security["data"].get("lp_holders"))
                parsed["lp_locked"] = lp_locked
                parsed["lp_lock_pct"] = lp_pct
                parsed["lp_unlock_ts"] = lp_unlock
                for field, value in parsed.items():
                    records.append(make_record(
                        ctx.run_id, "security", token_id, ctx.as_of_ts, "goplus",
                        field, value, batch_result,
                    ))

                verdict, reasons, code = self._verdict(parsed, batch_result.observed_ts or ctx.as_of_ts, str(candidate.get("chain") or ""))
                score = {"pass": 100, "watch": 50, "fail": 0, "unknown": None}[verdict]
                row = self._row(candidate, parsed, verdict, reasons, score)
                if verdict in ("pass", "watch"):
                    approved.append(row)
                else:
                    rejected.append({**row, "reason_code": code or "DATA_INCOMPLETE", "reason_detail": "; ".join(reasons)})

        write_rows(directory / "approved.csv", chain_columns, approved)
        write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *SECURITY_COLUMNS], rejected)
        append_jsonl(directory / "raw.jsonl", records)
        return approved, rejected

    def _row(self, candidate: Mapping[str, Any], parsed: Mapping[str, Any], verdict: str, reasons: list[str], score: Any) -> dict[str, Any]:
        values = {**blank_row([*COMMON_COLUMNS, *SECURITY_COLUMNS]), **candidate, **parsed}
        values["security_verdict"] = verdict
        values["security_score"] = score
        values["reasons"] = json.dumps(reasons, ensure_ascii=False)
        return values

    def _verdict(self, parsed: Mapping[str, Any], observed_ts: str, chain: str) -> tuple[str, list[str], str | None]:
        reasons: list[str] = []
        suffix = f"goplus, {observed_ts}"

        def add(text: str) -> None:
            reasons.append(f"{text} ({suffix})")

        required = [parsed.get("owner_can_mint"), parsed.get("top10_holder_pct")]
        if chain != "solana":
            required.append(parsed.get("is_honeypot"))  # GoPlus Solana API has no honeypot field
        if any(value is None for value in required):
            add("required security field missing")
            return "unknown", reasons, "DATA_INCOMPLETE"

        max_top = float(self.config.get("agents.security.max_top10_pct", 60))
        max_deployer = float(self.config.get("agents.security.max_deployer_pct", 10))
        max_buy = float(self.config.get("agents.security.max_buy_tax_pct", 10))
        max_sell = float(self.config.get("agents.security.max_sell_tax_pct", 10))
        min_lock_days = float(self.config.get("agents.security.min_lp_lock_days", 7))

        if parsed.get("is_honeypot") is True:
            add("honeypot flagged")
            return "fail", reasons, "HONEYPOT"
        if parsed.get("owner_can_mint") is True:
            add("owner can mint")
            return "fail", reasons, "MINT_ACTIVE"
        if parsed.get("cannot_sell_all") is True:
            add("cannot sell all")
            return "fail", reasons, "CANT_SELL_ALL"
        if parsed.get("transfer_pausable") is True:
            add("transfer can be paused")
            return "fail", reasons, "PAUSABLE"
        if parsed.get("blacklisted") is True:
            add("blacklist or malicious hook flagged")
            return "fail", reasons, "BLACKLIST"
        top10 = float(parsed["top10_holder_pct"])
        if top10 > max_top:
            add(f"top10 holders {top10}% exceeds {max_top}%")
            return "fail", reasons, "TOP10_HIGH"
        deployer = parsed.get("deployer_holder_pct")
        if deployer is not None and float(deployer) > max_deployer:
            add(f"deployer holds {deployer}%")
            return "fail", reasons, "DEPLOYER_HIGH"
        sell_tax = parsed.get("sell_tax_pct")
        buy_tax = parsed.get("buy_tax_pct")
        if (sell_tax is not None and float(sell_tax) > max_sell) or (buy_tax is not None and float(buy_tax) > max_buy):
            add("buy or sell tax above limit")
            return "fail", reasons, "TAX_HIGH"

        if parsed.get("lp_locked") is False:
            add("LP not marked locked")
        elif parsed.get("lp_unlock_ts"):
            unlock = datetime.strptime(parsed["lp_unlock_ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if unlock < datetime.now(timezone.utc) + timedelta(days=min_lock_days):
                add("LP unlocks sooner than the minimum lock window")
        if parsed.get("contract_verified") is False:
            add("contract source not verified")
        if top10 > max_top * 0.7:
            add(f"top10 holders {top10}% is elevated")
        if deployer is not None and float(deployer) > max_deployer * 0.7:
            add(f"deployer holds {deployer}%")

        return ("watch" if reasons else "pass"), reasons, None
