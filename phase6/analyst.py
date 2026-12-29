"""LLM Analyst: a research note per top signal, built only from that run's evidence.

The model receives a compact JSON digest and must answer with strict JSON:
thesis, entry conditions, invalidation conditions, risks, a confidence number
and evidence references chosen from a fixed list. Anything that does not match
is rejected and stored in ``rejected.csv`` with a reason. Approved notes go to
``theses.jsonl`` and the reports. Nothing here feeds back into scores, vetoes,
rules or the strategy hash.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

from phase1.schemas import LLM_COLUMNS
from phase1.util import to_number
from phase4.data import base_row, record, write_agent_files

from .llm import LLMClient, LLMResult

SYSTEM = (
    "You are a cautious crypto research analyst helping a paper-trading research desk. "
    "Use ONLY the evidence JSON provided. Never invent prices, dates, news, names or numbers. "
    "If evidence is missing, say so and lower your confidence. "
    "Do not give financial advice and do not tell anyone to buy or sell. "
    "Reply with one strict JSON object and nothing else."
)
ALLOWED_REFS = ("features", "fundamental", "reasons", "risks", "rules", "score", "strategy", "verdicts")
REQUIRED_KEYS = ("thesis", "entry_conditions", "invalidation_conditions", "risks", "confidence_0_100", "evidence_refs")
FEATURE_KEYS = (
    "price_usd", "liquidity_usd", "volume_24h_usd", "age_min", "top10_holder_pct",
    "sniper_share_pct", "wash_volume_pct", "exit_slippage_sell_pct", "rsi_1h",
    "breakout_detected", "late_pump_flag", "btc_24h_change_pct", "fundamental_score",
)


def evidence_digest(signal: Mapping[str, Any], card: Mapping[str, Any] | None) -> dict[str, Any]:
    features = signal.get("features") if isinstance(signal.get("features"), Mapping) else {}
    card = card or {}
    return {
        "token": signal.get("symbol") or signal.get("token_id"),
        "chain": signal.get("chain"),
        "score": signal.get("score"),
        "verdicts": signal.get("verdicts") or {},
        "rule_status": signal.get("rule_status"),
        "matched_rule_ids": signal.get("matched_rule_ids") or [],
        "reasons": [str(item) for item in (signal.get("reasons") or [])][:8],
        "risks": [str(item) for item in (signal.get("risks") or [])][:8],
        "features": {key: features.get(key) for key in FEATURE_KEYS},
        "strategy": {
            "id": card.get("strategy_id"), "status": card.get("status"),
            "hash": card.get("strategy_hash"),
        },
    }


def build_prompt(signal: Mapping[str, Any], card: Mapping[str, Any] | None) -> str:
    digest = evidence_digest(signal, card)
    return (
        "Evidence JSON:\n" + json.dumps(digest, ensure_ascii=False, sort_keys=True) + "\n\n"
        "Return JSON with exactly these keys: "
        "thesis (string, at most 60 words), entry_conditions (array of strings; empty array only if no entry is justified), "
        "invalidation_conditions (array of strings, at least one), risks (array of strings), "
        "confidence_0_100 (integer 0 to 100), evidence_refs (non-empty array using only: "
        + ", ".join(ALLOWED_REFS) + ")."
    )


def _string_list(value: Any, limit: int = 6, width: int = 240, allow_empty: bool = False) -> list[str] | None:
    if not isinstance(value, list):
        return None
    if not value:
        return [] if allow_empty else None
    items: list[str] = []
    for item in value[:limit]:
        if not isinstance(item, (str, int, float)) or isinstance(item, bool):
            return None
        text = str(item).strip()[:width]
        if text:
            items.append(text)
    return items or None


def parse_thesis(text: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """Validate the model answer. Returns (parsed, error_code)."""
    if not text:
        return None, "LLM_EMPTY"
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        payload = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return None, "LLM_BAD_JSON"
    if not isinstance(payload, dict):
        return None, "LLM_INVALID_SCHEMA"
    if any(key not in payload for key in REQUIRED_KEYS):
        return None, "LLM_INVALID_SCHEMA"
    thesis = payload.get("thesis")
    if not isinstance(thesis, str) or not thesis.strip():
        return None, "LLM_INVALID_SCHEMA"
    entry = _string_list(payload.get("entry_conditions"), allow_empty=True)
    invalidation = _string_list(payload.get("invalidation_conditions"))
    risks = _string_list(payload.get("risks"))
    confidence = to_number(payload.get("confidence_0_100"))
    refs = payload.get("evidence_refs")
    if entry is None or invalidation is None or risks is None or confidence is None:
        return None, "LLM_INVALID_SCHEMA"
    if not 0 <= confidence <= 100 or not isinstance(refs, list) or not refs:
        return None, "LLM_INVALID_SCHEMA"
    refs_text = [str(item) for item in refs]
    if any(ref not in ALLOWED_REFS for ref in refs_text):
        return None, "LLM_UNKNOWN_EVIDENCE_REF"
    return {
        "thesis": thesis.strip()[:600],
        "entry_conditions": entry,
        "invalidation_conditions": invalidation,
        "risks": risks,
        "confidence_0_100": int(round(confidence)),
        "evidence_refs": sorted(set(refs_text)),
    }, None


class LLMAnalyst:
    name = "llm_analyst"
    COLUMNS = LLM_COLUMNS

    def __init__(self, config: Any, client: LLMClient | None = None):
        self.config = config
        self.client = client or LLMClient(config)

    def _row(self, ctx: Any, signal: Mapping[str, Any] | None, result: LLMResult | None,
             parsed: Mapping[str, Any] | None, code: str | None) -> dict[str, Any]:
        token_id = str((signal or {}).get("token_id") or "*")
        provider = (result.provider if result else None) or self.client.provider
        model = (result.model if result else None) or str(self.config.get("llm.model", "")) or None
        row = {
            **base_row(ctx, token_id),
            "source": f"llm:{provider}",
            "observed_ts": (result.observed_ts if result else None) or ctx.as_of_ts,
            "token_id": token_id,
            "llm_provider": provider,
            "llm_model": model,
            "llm_status": "ok" if parsed else (code or "LLM_UNAVAILABLE"),
            "thesis": parsed["thesis"] if parsed else None,
            "confidence_0_100": parsed["confidence_0_100"] if parsed else None,
            "entry_conditions": json.dumps(parsed["entry_conditions"], ensure_ascii=False) if parsed else None,
            "invalidation_conditions": json.dumps(parsed["invalidation_conditions"], ensure_ascii=False) if parsed else None,
            "llm_risks": json.dumps(parsed["risks"], ensure_ascii=False) if parsed else None,
            "evidence_refs": json.dumps(parsed["evidence_refs"], ensure_ascii=False) if parsed else None,
            "llm_verdict": "ok" if parsed else "fail",
            "reasons": json.dumps(
                [f"text-only research note ({provider}, {row_ts(ctx, result)}); "
                 "not used in score, veto or strategy hash"] if parsed
                else [f"rejected: {code}; nothing added to score or strategy"],
                ensure_ascii=False,
            ),
        }
        return row

    def run(
        self, ctx: Any, signals: Sequence[Mapping[str, Any]],
        card: Mapping[str, Any] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        directory = ctx.config.path("storage.root") / self.name
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []
        theses: list[dict[str, Any]] = []

        if not self.client.enabled:
            row = self._row(ctx, None, LLMResult(ok=False, error="llm_disabled"), None, "LLM_DISABLED")
            row["reason_code"] = "LLM_DISABLED"
            row["reason_detail"] = "llm.enabled is false or provider is none; deterministic pipeline unaffected"
            rejected.append(row)
            records.append(record(ctx, self.name, "*", "llm_status", "LLM_DISABLED", "config", ctx.as_of_ts))
            write_agent_files(directory, self.COLUMNS, approved, rejected, records)
            return approved, rejected

        top_n = int(self.config.get("llm.top_n", 2) or 0)
        ranked = sorted(
            signals, key=lambda item: to_number(item.get("score")) or 0, reverse=True,
        )[:max(0, top_n)]
        if not ranked:
            row = self._row(ctx, None, LLMResult(ok=False, error="no_signals"), None, "LLM_NO_SIGNALS")
            row["reason_code"] = "LLM_NO_SIGNALS"
            row["reason_detail"] = "no signal in this run crossed the threshold; nothing to analyse"
            rejected.append(row)
            records.append(record(ctx, self.name, "*", "llm_status", "LLM_NO_SIGNALS", "signals", ctx.as_of_ts))
            write_agent_files(directory, self.COLUMNS, approved, rejected, records)
            return approved, rejected

        for signal in ranked:
            token_id = str(signal.get("token_id") or "*")
            result = self.client.generate(SYSTEM, build_prompt(signal, card))
            records.append(record(
                ctx, self.name, token_id, "llm_status",
                "ok" if result.ok else result.error, f"llm:{result.provider or self.client.provider}",
                result.observed_ts, None if result.ok else (result.detail or result.error),
            ))
            if not result.ok:
                row = self._row(ctx, signal, result, None, "LLM_UNAVAILABLE")
                row["reason_code"] = "LLM_UNAVAILABLE"
                row["reason_detail"] = result.detail or result.error or "model unavailable"
                rejected.append(row)
                continue
            parsed, code = parse_thesis(result.text)
            if parsed is None:
                row = self._row(ctx, signal, result, None, code)
                row["reason_code"] = code or "LLM_BAD_JSON"
                row["reason_detail"] = "model answer failed schema or evidence-reference validation"
                rejected.append(row)
                continue
            row = self._row(ctx, signal, result, parsed, None)
            approved.append(row)
            theses.append({
                "run_id": ctx.run_id, "as_of_ts": ctx.as_of_ts, "token_id": token_id,
                "symbol": signal.get("symbol"), "signal_score": signal.get("score"),
                "strategy_id": (card or {}).get("strategy_id"),
                "strategy_hash": (card or {}).get("strategy_hash"),
                "provider": result.provider, "model": result.model,
                "confidence_0_100": parsed["confidence_0_100"], "thesis": parsed["thesis"],
                "entry_conditions": parsed["entry_conditions"],
                "invalidation_conditions": parsed["invalidation_conditions"],
                "risks": parsed["risks"], "evidence_refs": parsed["evidence_refs"],
                "cached": result.cached, "observed_ts": result.observed_ts,
                "text_only": True, "disclaimer": "not financial advice",
            })

        write_agent_files(directory, self.COLUMNS, approved, rejected, records)
        if theses:
            with (directory / "theses.jsonl").open("a", encoding="utf-8") as handle:
                for item in theses:
                    handle.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")
        return approved, rejected


def row_ts(ctx: Any, result: LLMResult | None) -> str:
    return (result.observed_ts if result else None) or ctx.as_of_ts
