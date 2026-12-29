"""Social agent: optional public-sample metrics, null when no sample is supplied.

No social API key is assumed and no mentions are invented. An operator may drop
`{"ts": ..., "author": ..., "text": ...}` lines into the configured sample
folder; rows dated after `as_of_ts` are ignored.
"""

from __future__ import annotations

import json
import re
from typing import Any

from phase1.schemas import SOCIAL_COLUMNS
from phase1.util import parse_ts, to_number

from .base import Analysis, BaseAgent, reason
from .data import _safe_epoch

NULL_FIELDS = ["bot_score", "unique_authors_ratio", "mention_velocity", "sentiment_score"]


def _safe_name(token_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", token_id)


class SocialAgent(BaseAgent):
    name = "social"
    columns = SOCIAL_COLUMNS

    def analyse(self, ctx: Any, fetcher: Any, candidate: dict[str, Any]) -> Analysis:
        token_id = candidate.get("token_id") or "unknown"
        analysis = Analysis()
        directory = self.config.path("agents.social.sample_dir")
        path = directory / f"{_safe_name(token_id)}.jsonl"
        mentions: list[dict[str, Any]] = []
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        continue
                    epoch = _safe_epoch(item.get("ts"))
                    if epoch and epoch <= _safe_epoch(ctx.as_of_ts):
                        mentions.append({
                            "epoch": epoch,
                            "author": str(item.get("author") or ""),
                            "text": str(item.get("text") or "").lower(),
                        })
            except (OSError, json.JSONDecodeError):
                mentions = []
        analysis.records.append(self.record(
            ctx, self.name, token_id, "operator", "mentions_observed",
            len(mentions) if path.is_file() else None, null_reason=None if path.is_file() else "no_data",
        ))

        if not mentions:
            analysis.fields = {**self.null_fields(NULL_FIELDS, "no_data"), "mentions_observed": 0}
            analysis.reasons = [reason("no operator-supplied social sample", "operator", None)]
            analysis.code = "NO_DATA"
            return analysis
        analysis.fields["mentions_observed"] = len(mentions)

        authors: dict[str, list[int]] = {}
        for item in mentions:
            authors.setdefault(item["author"], []).append(item["epoch"])
        burst_authors = sum(
            1 for stamps in authors.values()
            if len(stamps) >= 5 and max(stamps) - min(stamps) <= 60
        )
        numeric_authors = sum(1 for author in authors if re.search(r"\d{4,}", author))
        analysis.fields["bot_score"] = round(
            100 * (burst_authors + numeric_authors) / max(1, len(authors)), 4
        )
        analysis.fields["unique_authors_ratio"] = round(len(authors) / len(mentions), 4)
        window_hours = max(1.0, (max(item["epoch"] for item in mentions) - min(item["epoch"] for item in mentions)) / 3600)
        analysis.fields["mention_velocity"] = round(len(mentions) / window_hours, 4)

        positive = list(self.config.get("agents.social.positive_words", []) or [])
        negative = list(self.config.get("agents.social.negative_words", []) or [])
        pos = sum(any(word in item["text"] for word in positive) for item in mentions)
        neg = sum(any(word in item["text"] for word in negative) for item in mentions)
        analysis.fields["sentiment_score"] = round(100 * (pos - neg) / (pos + neg), 4) if pos + neg else 0.0

        for field_name, value in analysis.fields.items():
            analysis.records.append(self.record(ctx, self.name, token_id, "operator", field_name, value))

        verdict, code = self._verdict(analysis.fields)
        if verdict == "fail":
            text = "bot-like authors or low author diversity"
        elif verdict == "watch":
            text = "thin or bot-leaning social sample"
        else:
            text = "no social red flag in the supplied sample"
        analysis.reasons.append(reason(text, "operator", ctx.as_of_ts))
        analysis.verdict, analysis.code = verdict, code
        return analysis

    def _verdict(self, fields: dict[str, Any]) -> tuple[str, str | None]:
        bot = to_number(fields.get("bot_score"))
        unique = to_number(fields.get("unique_authors_ratio"))
        if bot is None or unique is None:
            return "unknown", "DATA_INCOMPLETE"
        max_bot = float(self.config.get("agents.social.max_bot_score", 60))
        minimum_authors = float(self.config.get("agents.social.min_authors", 5))
        mentions = to_number(fields.get("mentions_observed")) or 0
        if bot > max_bot or unique < 0.3:
            return "fail", "SOCIAL_BOT_LIKE"
        if bot > max_bot * 0.7 or mentions < minimum_authors:
            return "watch", None
        return "pass", None
