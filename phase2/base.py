"""Shared agent plumbing: one analysis, three deterministic output files."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from phase1.infra import make_record
from phase1.schemas import (
    COMMON_COLUMNS, REASON_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)


@dataclass
class Analysis:
    fields: dict[str, Any] = field(default_factory=dict)
    verdict: str = "unknown"
    reasons: list[str] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)
    code: str | None = None


def reason(text: str, source: str, observed_ts: Any) -> str:
    """Attach provenance to a human-readable reason, as the architecture requires."""
    return f"{text} ({source}, {observed_ts or 'unknown'})"


class BaseAgent:
    name = "base"
    columns: Sequence[str] = ()

    def __init__(self, config: Any):
        self.config = config

    def analyse(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> Analysis:
        raise NotImplementedError

    def run(
        self, ctx: Any, fetcher: Any, candidates: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        directory = ctx.config.path("storage.root") / self.name
        extra = [*self.columns, f"{self.name}_verdict"]
        ensure_agent_files(directory, extra)
        records: list[dict[str, Any]] = []
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        for candidate in candidates:
            analysis = self.analyse(ctx, fetcher, candidate)
            records.extend(analysis.records)
            row = {
                **blank_row([*COMMON_COLUMNS, *extra]),
                **candidate,
                **analysis.fields,
                f"{self.name}_verdict": analysis.verdict,
                "reasons": json.dumps(analysis.reasons, ensure_ascii=False),
            }
            if analysis.verdict in ("pass", "watch"):
                approved.append(row)
            else:
                rejected.append({
                    **row,
                    "reason_code": analysis.code or "DATA_INCOMPLETE",
                    "reason_detail": "; ".join(analysis.reasons) or "required data missing",
                })

        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *extra], approved)
        write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *extra], rejected)
        append_jsonl(directory / "raw.jsonl", records)
        return approved, rejected

    @staticmethod
    def record(
        ctx: Any, agent: str, token_id: str, source: str, field_name: str,
        value: Any, result: Any = None, null_reason: str | None = None,
    ) -> dict[str, Any]:
        return make_record(
            ctx.run_id, agent, token_id, ctx.as_of_ts, source, field_name,
            value, result, null_reason,
        )

    @staticmethod
    def null_fields(names: Sequence[str], why: str) -> dict[str, Any]:
        """Values we could not source are null, never guessed."""
        return {name: None for name in names}
