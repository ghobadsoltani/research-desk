"""Narrative agent: transparent theme tags plus an operator-dated catalyst.

Theme tags are keyword matches against the token's source-reported name and
symbol. Catalysts are never scraped or guessed: they are read from an operator
file and discarded if dated after the run snapshot.
"""

from __future__ import annotations

import json
import re
from typing import Any

from phase1.schemas import NARRATIVE_COLUMNS
from phase1.util import iso_from_epoch, parse_ts

from .base import Analysis, BaseAgent, reason
from .data import provider_result

NULL_FIELDS = ["theme_tags", "narrative_score", "catalyst_type", "catalyst_ts"]


def _safe_name(token_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", token_id)


class NarrativeAgent(BaseAgent):
    name = "narrative"
    columns = NARRATIVE_COLUMNS

    def analyse(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> Analysis:
        token_id = candidate.get("token_id") or "unknown"
        analysis = Analysis()
        text = " ".join(str(candidate.get(field) or "") for field in ("name", "symbol")).lower()
        if not text.strip():
            analysis.fields = self.null_fields(NULL_FIELDS, "no_data")
            analysis.reasons = [reason("no source-reported name or symbol", "collector", candidate.get("observed_ts"))]
            analysis.code = "NO_DATA"
            return analysis

        themes = self.config.get("agents.narrative.themes", {}) or {}
        tags = [name for name, words in themes.items() if any(str(word).lower() in text for word in words or [])]
        analysis.fields["theme_tags"] = json.dumps(tags, ensure_ascii=False)
        analysis.fields["narrative_score"] = min(100, len(tags) * 35)
        provenance = provider_result(candidate)
        for field_name in ("theme_tags", "narrative_score"):
            analysis.records.append(self.record(
                ctx, self.name, token_id, provenance.source, field_name,
                analysis.fields[field_name], provenance,
            ))

        directory = self.config.path("agents.narrative.catalyst_dir")
        path = directory / f"{_safe_name(token_id)}.json"
        catalyst = None
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    catalyst = loaded
            except (OSError, json.JSONDecodeError):
                catalyst = None
        if catalyst:
            stamp = iso_from_epoch(catalyst.get("ts"))
            parsed = parse_ts(stamp)
            as_of = parse_ts(ctx.as_of_ts)
            if parsed is None or (as_of is not None and parsed > as_of):
                analysis.reasons.append(reason("catalyst is undated or later than as_of_ts", "operator", None))
                analysis.fields.update(self.null_fields(["catalyst_type", "catalyst_ts"], "no_data"))
                analysis.records.append(self.record(
                    ctx, self.name, token_id, "operator", "catalyst", None, null_reason="no_data",
                ))
                catalyst = None
            else:
                analysis.fields["catalyst_type"] = catalyst.get("type")
                analysis.fields["catalyst_ts"] = stamp
                analysis.records.append(self.record(
                    ctx, self.name, token_id, "operator", "catalyst",
                    {"type": catalyst.get("type"), "ts": stamp},
                ))
        else:
            analysis.fields.update(self.null_fields(["catalyst_type", "catalyst_ts"], "no_data"))
            analysis.records.append(self.record(
                ctx, self.name, token_id, "operator", "catalyst", None, null_reason="no_data",
            ))

        verdict, code = self._verdict(analysis.fields)
        suffix = (provenance.source, provenance.observed_ts)
        if verdict == "pass":
            analysis.reasons.append(reason(f"themes matched: {', '.join(tags) or 'none'}", *suffix))
        elif verdict == "fail":
            analysis.reasons.append(reason("narrative catalyst failed the time check", *suffix))
        else:
            analysis.reasons.append(reason("no strong narrative theme in source metadata", *suffix))
        analysis.verdict, analysis.code = verdict, code
        return analysis

    def _verdict(self, fields: dict[str, Any]) -> tuple[str, str | None]:
        score = fields.get("narrative_score")
        if score is None:
            return "unknown", "DATA_INCOMPLETE"
        minimum = float(self.config.get("agents.narrative.min_score", 20))
        if score >= minimum:
            return "pass", None
        return "watch", None
