"""Reporter: one readable research report per run, in Persian and English.

Every number in the report is copied from a file the pipeline already wrote:
the strategy card, the run manifest, the signals, the Phase 4 plans and the
paper ledger. Nothing is estimated here, and no order or message is sent.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from phase1.schemas import REPORT_COLUMNS
from phase1.util import to_number
from phase4.capital import pnl_summary
from phase4.data import base_row, record, write_agent_files

from .data import load_strategy_card, report_dir

DISCLAIMER = "not financial advice"

LABELS: dict[str, dict[str, str]] = {
    "fa": {
        "title": "گزارش تحقیقاتی",
        "as_of": "زمان داده",
        "mode": "حالت",
        "rule_status": "وضعیت قواعد",
        "strategy": "استراتژی فعال",
        "id": "شناسه",
        "hash": "هش",
        "status": "وضعیت",
        "universe": "جهان جستجو",
        "entry": "ورود",
        "size": "اندازه و ریسک",
        "exit": "خروج",
        "approval": "تأیید اپراتور",
        "approved": "تأیید شده",
        "not_approved": "تأیید نشده",
        "signals": "سیگنال‌های این اجرا",
        "none": "هیچ",
        "token": "توکن",
        "score": "امتیاز",
        "rules": "قواعد",
        "cap": "سقف اندازه (دلار)",
        "risks": "ریسک‌های اصلی",
        "llm": "دید مدل زبانی (فقط متن پژوهشی، بدون اثر در امتیاز)",
        "llm_none": "هیچ یادداشت مدل زبانی برای این اجرا ثبت نشده است.",
        "plans": "برنامه‌های خروج و سرمایه",
        "exits": "برنامه خروج",
        "capital": "برنامه سرمایه",
        "ledger": "دفتر کاغذی",
        "pnl": "سود/زیان محقق‌شده",
        "closed": "معاملات بسته",
        "open": "پوزیشن باز",
        "exposure": "ریسک باز",
        "sources": "منابع داده",
        "validation": "اعتبارسنجی",
        "forecast_policy": "چشم‌انداز رشد و زمان (آزمایشی)",
        "forecast": "پیش‌بینی رشد و زمان برای سیگنال‌های این اجرا",
        "forecast_none": "برای این سیگنال هنوز مورد تاریخی تکمیل‌شدهٔ کافی وجود ندارد؛ پیش‌بینی‌ای ارائه نمی‌شود.",
        "forecast_off": "موتور پیش‌بینی در این اجرا غیرفعال یا در دسترس نبود.",
        "regime": "رژیم کلان بازار",
        "regime_none": "دادهٔ رژیم بازار در این اجرا در دسترس نبود.",
        "wallets": "رصد کیف‌پول‌ها (آزمایشی)",
        "wallets_none": "هنوز کیف‌پولی با شواهد کافی برای رتبه‌بندی ثبت نشده است.",
        "wallets_off": "رصد کیف‌پول‌ها در این اجرا غیرفعال یا در دسترس نبود.",
        "wallet_col": "کیف‌پول",
        "rank": "رتبه",
        "wallet_pnl": "سود/زیان تخمینی (دلار)",
        "wallet_roi": "بازده",
        "wallet_win": "نرخ برد",
        "wallet_trades": "معاملات",
        "wallet_confidence": "اطمینان",
        "wallet_counts": "کیف‌پول‌های دیده‌شده",
        "wallet_tracked": "در صدر پیگیری",
        "wallet_note": "سود فقط از خرید و فروش‌های قابل‌مشاهده در استخرهای رصدشده تخمین زده می‌شود؛ معاملات قدیمی‌تر ممکن است دیده نشده باشند.",
        "note": "این گزارش فقط تحقیق است و توصیه مالی نیست.",
        "extra": "فایل‌های خام هر عامل در پوشه data موجود است.",
    },
    "en": {
        "title": "Research report",
        "as_of": "Data time",
        "mode": "Mode",
        "rule_status": "Rule status",
        "strategy": "Active strategy",
        "id": "Id",
        "hash": "Hash",
        "status": "Status",
        "universe": "Universe",
        "entry": "Entry",
        "size": "Size and risk",
        "exit": "Exit",
        "approval": "Operator approval",
        "approved": "approved",
        "not_approved": "not approved",
        "signals": "Signals in this run",
        "none": "none",
        "token": "Token",
        "score": "Score",
        "rules": "Rules",
        "cap": "Max size (USD)",
        "risks": "Top risks",
        "llm": "LLM view (research text only, not used in scoring)",
        "llm_none": "No language-model note recorded for this run.",
        "plans": "Exit and capital plans",
        "exits": "Exit plans",
        "capital": "Capital plans",
        "ledger": "Paper ledger",
        "pnl": "Realized PnL",
        "closed": "Closed trades",
        "open": "Open positions",
        "exposure": "Open exposure",
        "sources": "Data sources",
        "validation": "Validation",
        "forecast_policy": "Growth and timing outlook (experimental)",
        "forecast": "Growth and timing outlook for this run's signals",
        "forecast_none": "Not enough completed historical cases yet; no forecast is shown for this signal.",
        "forecast_off": "The forecast engine was disabled or unavailable in this run.",
        "regime": "Macro market regime",
        "regime_none": "No market regime data was available in this run.",
        "wallets": "Wallet tracking (experimental)",
        "wallets_none": "No wallet has enough observed evidence to be ranked yet.",
        "wallets_off": "Wallet tracking was disabled or unavailable in this run.",
        "wallet_col": "Wallet",
        "rank": "Rank",
        "wallet_pnl": "Estimated PnL (USD)",
        "wallet_roi": "ROI",
        "wallet_win": "Win rate",
        "wallet_trades": "Trades",
        "wallet_confidence": "Confidence",
        "wallet_counts": "Wallets seen",
        "wallet_tracked": "Followed top wallets",
        "wallet_note": "Profit is estimated only from buys and sells visible in observed pools; older trades may be missing.",
        "note": "This report is research only and not financial advice.",
        "extra": "Raw evidence stays in each agent folder under data.",
    },
}


def supported_languages(config: Any) -> list[str]:
    raw = config.get("telegram.report_languages", ["fa", "en"]) or []
    languages = [str(item).lower() for item in raw]
    default = str(config.get("telegram.language_default", "en")).lower()
    if default and default not in languages:
        languages.insert(0, default)
    return languages or ["en"]


def _money(value: Any) -> str:
    number = to_number(value)
    return "null" if number is None else f"{number:,.2f}"


def _pct(value: Any) -> str:
    number = to_number(value)
    return "null" if number is None else f"{number:.0f}%"


def _hours(value: Any) -> str:
    number = to_number(value)
    return "null" if number is None else f"{number:.1f}h"


def _signed(value: Any, suffix: str = "%") -> str:
    number = to_number(value)
    return "null" if number is None else f"{number:+.1f}{suffix}"


class Reporter:
    name = "reporter"
    COLUMNS = REPORT_COLUMNS

    def __init__(self, config: Any):
        self.config = config

    def _risks(self, signals: Sequence[Mapping[str, Any]], limit: int = 5) -> list[str]:
        seen: list[str] = []
        for signal in signals:
            for item in signal.get("risks") or []:
                text = str(item)
                if text not in seen:
                    seen.append(text)
            if len(seen) >= limit:
                break
        return seen[:limit]

    def _llm_rows(self, run_id: str) -> list[dict[str, Any]]:
        """Approved text-only model notes for this run; malformed lines are skipped."""
        path = self.config.path("storage.root") / "llm_analyst" / "theses.jsonl"
        if not path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return []
        for line in content.splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("run_id") == run_id:
                rows.append(item)
            if len(rows) >= 2:
                break
        return rows

    def _latest_regime(self) -> dict[str, Any] | None:
        """Newest macro regime snapshot already written to disk, if any."""
        path = self.config.path("storage.root") / "history" / "market_context.jsonl"
        if not path.is_file():
            return None
        latest: dict[str, Any] | None = None
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return None
        for line in content.splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("status") == "ok":
                latest = item
        return latest

    def _wallet_summary(self) -> dict[str, Any] | None:
        path = self.config.path("storage.root") / "wallets" / "summary.json"
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _short_wallet(value: Any) -> str:
        text = str(value or "")
        return f"{text[:6]}…{text[-4:]}" if len(text) > 14 else text

    def _wallet_lines(self, labels: Mapping[str, str]) -> list[str]:
        summary = self._wallet_summary()
        if not summary:
            return [f"- {labels['wallets_off']}"]
        if summary.get("status") == "disabled":
            return [f"- {labels['wallets_off']}"]
        counts = summary.get("counts") or {}
        top = [row for row in (summary.get("top_wallets") or []) if isinstance(row, Mapping)]
        lines = [
            f"- {labels['wallet_counts']}: {counts.get('wallets_seen', 0)}, "
            f"{labels['wallet_tracked']}: {counts.get('top', len(top))} "
            f"({summary.get('as_of_ts') or 'unknown time'})"
        ]
        if not top:
            lines.append(f"- {labels['wallets_none']}")
        else:
            lines.append(
                f"| {labels['rank']} | {labels['wallet_col']} | {labels['wallet_pnl']} | "
                f"{labels['wallet_roi']} | {labels['wallet_win']} | {labels['wallet_trades']} | "
                f"{labels['wallet_confidence']} |"
            )
            lines.append("|---|---|---|---|---|---|---|")
            for row in top[:10]:
                lines.append(
                    f"| {row.get('rank')} | `{self._short_wallet(row.get('wallet'))}` ({row.get('chain')}) | "
                    f"{_money(row.get('total_pnl_usd'))} | {_signed(row.get('roi_pct'))} | "
                    f"{_pct(row.get('win_rate_pct'))} | {row.get('buys', 0)}/{row.get('sells', 0)} | "
                    f"{row.get('confidence')} |"
                )
        lines.append(f"- {labels['wallet_note']}")
        return lines

    def _regime_lines(self, labels: Mapping[str, str]) -> list[str]:
        regime = self._latest_regime()
        if not regime:
            return [f"- {labels['regime_none']}"]
        parts = [
            f"{labels['regime']}: {regime.get('risk_regime') or 'unknown'}",
            f"Fear & Greed {regime.get('fear_greed') if regime.get('fear_greed') is not None else 'null'}"
            f" ({regime.get('fear_greed_class') or 'n/a'})",
            f"BTC 24h {_signed(regime.get('btc_24h_change_pct'))} / 7d {_signed(regime.get('btc_7d_change_pct'))}",
            f"stablecoin supply 7d {_signed(regime.get('stablecoin_change_7d_pct'))}",
        ]
        return [f"- {', '.join(parts)} ({regime.get('as_of_ts') or 'unknown time'})"]

    def _forecast_lines(self, signals: Sequence[Mapping[str, Any]], top: Sequence[Mapping[str, Any]], labels: Mapping[str, str]) -> list[str]:
        if not signals:
            return [f"- {labels['none']}"]
        lines: list[str] = []
        for signal in top:
            symbol = signal.get("symbol") or signal.get("token_id")
            forecast = signal.get("forecast")
            if not isinstance(forecast, Mapping) or forecast.get("result") in {"disabled", None}:
                lines.append(f"- {symbol}: {labels['forecast_off']}")
                continue
            if forecast.get("result") != "ok":
                reason = forecast.get("reason") or forecast.get("result")
                lines.append(f"- {symbol}: {labels['forecast_none']} ({reason})")
                continue
            targets: list[str] = []
            for target in forecast.get("targets") or []:
                if not isinstance(target, Mapping):
                    continue
                probability = target.get("probability")
                if probability is None:
                    targets.append(f"+{_pct(target.get('target_pct'))} in {target.get('window')}: no data")
                    continue
                low, high = target.get("probability_ci_low"), target.get("probability_ci_high")
                interval = (
                    f", 90% range {_pct((low or 0) * 100)}-{_pct((high or 0) * 100)}"
                    if low is not None and high is not None else ""
                )
                median = target.get("median_hours_to_hit")
                median_text = f", median time to first hit {_hours(median)}" if median is not None else ""
                targets.append(
                    f"+{_pct(target.get('target_pct'))} in {target.get('window')}: "
                    f"{_pct(float(probability) * 100)} probability ({target.get('hit_cases')}/{target.get('cases')} cases"
                    f"{interval}){median_text}"
                )
            peak = forecast.get("peak_return_pct") or {}
            peak_time = forecast.get("time_to_peak_hours") or {}
            confidence = forecast.get("confidence") or "none"
            summary = (
                f"- {symbol}: {forecast.get('based_on_cases')} completed reference case(s) "
                f"[{forecast.get('match_level')}], confidence {confidence}, experimental and not calibrated"
            )
            lines.append(summary)
            lines.extend(f"  - {item}" for item in targets)
            lines.append(
                f"  - Peak return inside {forecast.get('peak_window')}: median {_signed(peak.get('median'))} "
                f"(25-75% range {_signed(peak.get('p25'))} to {_signed(peak.get('p75'))}, {peak.get('n')} cases)"
            )
            lines.append(
                f"  - Time to peak: median {_hours(peak_time.get('median'))} "
                f"(25-75% range {_hours(peak_time.get('p25'))} to {_hours(peak_time.get('p75'))})"
            )
            if forecast.get("exit_deadline_hours") is not None:
                lines.append(
                    f"  - Experimental time-based exit deadline: {_hours(forecast.get('exit_deadline_hours'))} "
                    f"(75th percentile of historical time to peak)"
                )
        return lines

    def render(
        self, ctx: Any, language: str, signals: Sequence[Mapping[str, Any]],
        card: Mapping[str, Any] | None,
        phase4: Mapping[str, Any] | None = None,
    ) -> str:
        labels = LABELS.get(language, LABELS["en"])
        card = card or {}
        entry = card.get("entry") or {}
        size = card.get("size") or {}
        exit_rules = card.get("exit") or {}
        stats = card.get("stats") or {}
        approval = card.get("approval") or {}
        disclosure = self.config.get("telegram.mode", "RESEARCH")
        approved_exits, approved_capital = 0, 0
        if phase4:
            approved_exits = len((phase4.get("exit_strategist") or ([], []))[0])
            approved_capital = len((phase4.get("capital_manager") or ([], []))[0])
        summary = pnl_summary(self.config)
        top = sorted(signals, key=lambda item: to_number(item.get("score")) or 0, reverse=True)[:5]
        low_high = (card.get("universe") or {}).get("age_min_range") or [None, None]
        established = (card.get("universe") or {}).get("established") or {}
        if established.get("enabled"):
            established_text = (
                f"; established {established.get('age_days_range', [None, None])[0]}-"
                f"{established.get('age_days_range', [None, None])[1]} days, min liquidity "
                f"{established.get('min_liquidity_usd')} USD"
            )
        else:
            established_text = "; established universe disabled"

        lines = [
            f"# {labels['title']} {ctx.run_id}",
            "",
            f"- {labels['as_of']}: {ctx.as_of_ts} (UTC)",
            f"- {labels['mode']}: {str(disclosure).upper()}",
            f"- {labels['rule_status']}: {card.get('status') or 'none'}",
            "",
            f"## {labels['strategy']}",
            f"- {labels['id']}: {card.get('strategy_id') or 'none'}",
            f"- {labels['hash']}: {card.get('strategy_hash') or 'none'}",
            f"- {labels['status']}: {card.get('status') or 'none'}",
            f"- {labels['universe']}: {', '.join((card.get('universe') or {}).get('chains') or []) or 'none'}"
            f" (new-token age {low_high[0]} - {low_high[1]} min{established_text})",
            f"- {labels['entry']}: score >= {entry.get('min_score_to_signal')}, "
            f"veto {', '.join(entry.get('veto_on_fail') or []) or 'none'}, "
            f"{len(entry.get('active_rules') or [])} validated rule(s)",
            f"- {labels['size']}: max {size.get('max_position_usd')} USD, "
            f"{size.get('max_liquidity_pct')}% of liquidity, daily loss budget "
            f"{size.get('daily_loss_budget_usd')} USD",
            f"- {labels['exit']}: stop {exit_rules.get('initial_stop_pct')}% (never lower: "
            f"{exit_rules.get('never_lower_stop')}), TP "
            f"{[step.get('target_pct') for step in exit_rules.get('tp_ladder') or []]}%, trailing "
            f"{exit_rules.get('trailing_trigger_pct')}/{exit_rules.get('trailing_stop_pct')}%",
            f"- {labels['approval']}: "
            f"{labels['approved'] if approval.get('approved') else labels['not_approved']}"
            f" ({approval.get('reason') or 'hash matches'})",
            f"- {labels['validation']}: {stats.get('trades')} test trade(s), net "
            f"{stats.get('net_return_pct')}%, win {stats.get('win_rate_pct')}% "
            f"({stats.get('source') or 'state/rule_registry.json'}, "
            f"missing: {stats.get('reason') or 'none'})",
        ]
        forecast_policy = card.get("forecast") or {}
        policy_targets = forecast_policy.get("targets") or []
        if policy_targets:
            lines.append(
                f"- {labels['forecast_policy']}: "
                + ", ".join(f"+{_pct(step.get('pct'))} in {step.get('window')}" for step in policy_targets)
                + f"; peak window {forecast_policy.get('peak_window')}, "
                f"min cases {forecast_policy.get('min_cases')}, "
                f"exit deadline = {forecast_policy.get('exit_deadline_percentile')} percentile of time to peak"
            )
        lines.extend(self._regime_lines(labels))
        lines.extend([
            "",
            f"## {labels['wallets']}",
            *self._wallet_lines(labels),
            "",
            f"## {labels['signals']} ({len(signals)})",
        ])
        if top:
            lines.append(f"| {labels['token']} | {labels['score']} | {labels['rules']} | {labels['cap']} |")
            lines.append("|---|---|---|---|")
            for signal in top:
                lines.append(
                    f"| {signal.get('symbol') or signal.get('token_id')} | {signal.get('score')} | "
                    f"{signal.get('rule_status') or 'experimental'} | "
                    f"{_money(signal.get('max_size_usd'))} |"
                )
        else:
            lines.append(f"- {labels['none']}")
        lines.extend(["", f"## {labels['risks']}"])
        risks = self._risks(top)
        lines.extend([f"- {item}" for item in risks] or [f"- {labels['none']}"])
        lines.extend(["", f"## {labels['forecast']}"])
        lines.extend(self._forecast_lines(signals, top, labels))
        lines.extend(["", f"## {labels['llm']}"])
        llm_rows = self._llm_rows(ctx.run_id)
        if llm_rows:
            for item in llm_rows:
                invalidation = "; ".join(item.get("invalidation_conditions") or []) or "none"
                lines.append(
                    f"- {item.get('symbol') or item.get('token_id')}: {item.get('thesis')} "
                    f"(confidence {item.get('confidence_0_100')}, {item.get('provider')}/{item.get('model')}; "
                    f"invalidation: {invalidation})"
                )
        else:
            lines.append(f"- {labels['llm_none']}")
        lines.extend([
            "",
            f"## {labels['plans']}",
            f"- {labels['exits']}: {approved_exits}",
            f"- {labels['capital']}: {approved_capital}",
            "",
            f"## {labels['ledger']}",
            f"- {labels['pnl']}: {_money(summary.get('realized_pnl_usd'))} USD",
            f"- {labels['closed']}: {summary.get('closed_trades')}",
            f"- {labels['open']}: {summary.get('open_positions')}",
            f"- {labels['exposure']}: {_money(summary.get('open_exposure_usd'))} USD",
            "",
            f"## {labels['sources']}",
            f"- {', '.join(self.config.get('sources.fallback_order', []) or []) or 'none'}",
            f"- {labels['extra']}",
            "",
            f"_{labels['note']}_",
        ])
        return "\n".join(lines) + "\n"

    def digest(self, language: str = "en") -> str:
        """A chat-safe report built from the newest files, never from memory."""
        path = report_dir(self.config) / f"latest.{language}.md"
        if path.is_file():
            return path.read_text(encoding="utf-8")[:3800]
        from phase1.runner import create_context
        from phase3.history import load_signals

        card = load_strategy_card(self.config)
        if not card:
            return "No report and no strategy card yet. Run: python -m phase1.cli run-once"
        ctx = create_context(self.config)
        signals = load_signals(self.config)
        latest_run = signals[-1].get("run_id") if signals else None
        current = [item for item in signals if item.get("run_id") == latest_run] if latest_run else []
        return self.render(ctx, language, current, card, None)[:3800]

    def run(
        self, ctx: Any, signals: Sequence[Mapping[str, Any]],
        card: Mapping[str, Any] | None,
        phase4: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        directory = ctx.config.path("storage.root") / self.name
        output = report_dir(ctx.config)
        output.mkdir(parents=True, exist_ok=True)
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []
        top = max(signals, key=lambda item: to_number(item.get("score")) or 0, default={})
        for language in supported_languages(ctx.config):
            text = self.render(ctx, language, signals, card, phase4)
            path = output / f"report-{ctx.run_id}.{language}.md"
            path.write_text(text, encoding="utf-8")
            (output / f"latest.{language}.md").write_text(text, encoding="utf-8")
            report_id = f"report-{ctx.run_id}-{language}"
            records.append(record(ctx, self.name, report_id, "report_path", str(path),
                                  "reporter", ctx.as_of_ts))
            approved.append({
                **base_row(ctx, report_id),
                "source": "reporter",
                "observed_ts": ctx.as_of_ts,
                "report_id": report_id,
                "language": language,
                "path": str(path),
                "signals_count": len(signals),
                "top_signal": top.get("token_id"),
                "strategy_id": (card or {}).get("strategy_id"),
                "strategy_hash": (card or {}).get("strategy_hash"),
                "report_verdict": "ok",
                "reasons": json.dumps([f"{language} report written from run files"], ensure_ascii=False),
            })
        if not approved:
            rejected.append({
                **base_row(ctx, f"report-{ctx.run_id}"),
                "source": "reporter",
                "observed_ts": ctx.as_of_ts,
                "report_id": f"report-{ctx.run_id}",
                "report_verdict": "fail",
                "reason_code": "NO_LANGUAGE",
                "reason_detail": "telegram.report_languages produced no supported language",
            })
        write_agent_files(directory, self.COLUMNS, approved, rejected, records)
        return approved, rejected
