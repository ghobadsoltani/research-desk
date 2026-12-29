"""Local inputs shared by Phase 4 agents: intents, ledger and evidence.

No network access happens here. Operator files are optional: an absent file
means unknown, never a guessed value. Rows dated after the run snapshot are
ignored so a decision cannot see the future.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from phase1.schemas import (
    COMMON_COLUMNS, REASON_COLUMNS, LEDGER_COLUMNS,
    append_jsonl, blank_row, ensure_agent_files, write_rows,
)
from phase1.util import parse_ts, to_number
from phase3.history import load_prices, load_signals
from phase3.rules import kill_switch_path


def configured_path(config: Any, dotted: str, default_relative: str) -> Path:
    """A leading '/' is project-root relative; any other path is storage-root relative."""
    root = config.path("storage.root")
    value = config.get(dotted)
    if not value:
        return root / default_relative
    raw = str(value).replace("\\", "/")
    if raw.startswith("/"):
        return config.resolve(raw)
    path = Path(raw)
    return path if path.is_absolute() else root / path


def buy_requests_path(config: Any) -> Path:
    return configured_path(config, "risk.buy_requests_file", "state/buy_requests.jsonl")


def post_entry_dir(config: Any) -> Path:
    return configured_path(config, "risk.post_entry_dir", "state/post_entry")


def ledger_path(config: Any) -> Path:
    return config.path("storage.root") / "capital_manager" / "ledger.csv"


def load_buy_requests(config: Any, as_of_ts: str | None = None) -> list[dict[str, Any]]:
    """Operator intent rows. A row timestamped after as_of_ts is not visible."""
    path = buy_requests_path(config)
    if not path.is_file():
        return []
    cutoff = parse_ts(as_of_ts)
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        stamp = parse_ts(item.get("as_of_ts") or item.get("ts"))
        if cutoff and stamp and stamp > cutoff:
            continue
        rows.append(item)
    return rows


def latest_signal(
    config: Any, token_id: str, before_ts: str | None = None,
) -> dict[str, Any] | None:
    """Most recent signal for a token whose own timestamp is at or before before_ts."""
    cutoff = parse_ts(before_ts)
    found: dict[str, Any] | None = None
    found_ts = None
    for signal in load_signals(config):
        if str(signal.get("token_id")) != str(token_id):
            continue
        stamp = parse_ts(signal.get("as_of_ts"))
        if stamp is None or (cutoff and stamp > cutoff):
            continue
        if found_ts is None or stamp > found_ts:
            found, found_ts = signal, stamp
    return found


def load_post_entry(config: Any, token_id: str) -> dict[str, Any] | None:
    """Optional operator snapshot of post-entry security flags."""
    filename = str(token_id).replace(":", "_") + ".json"
    path = post_entry_dir(config) / filename
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def post_entry_flag(
    payload: Mapping[str, Any] | None, key: str, as_of_ts: str,
) -> tuple[Any, str, str | None, str | None]:
    """Return (value, source, observed_ts, null_reason) for one flag."""
    if not payload or key not in payload:
        return None, "operator", None, "no_data"
    item = payload[key]
    if isinstance(item, dict):
        value = item.get("value")
        source = str(item.get("source") or "operator")
        observed = item.get("observed_ts")
        url = item.get("source_url")
    else:
        value, source, observed, url = item, "operator", payload.get("as_of_ts"), None
    parsed, cutoff = parse_ts(observed), parse_ts(as_of_ts)
    if parsed is None:
        return None, source, None, "missing_timestamp"
    if cutoff and parsed > cutoff:
        return None, source, None, "late_data"
    return value, source, str(observed), None


def load_ledger(config: Any) -> list[dict[str, Any]]:
    path = ledger_path(config)
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_ledger(config: Any, rows: Sequence[Mapping[str, Any]]) -> None:
    path = ledger_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_rows(path, LEDGER_COLUMNS, rows)


def append_ledger(config: Any, rows: Sequence[Mapping[str, Any]]) -> None:
    if not rows:
        return
    path = ledger_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        write_rows(path, LEDGER_COLUMNS, [])
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=LEDGER_COLUMNS, extrasaction="ignore")
        for row in rows:
            writer.writerow({key: row.get(key) for key in LEDGER_COLUMNS})


def positions_from_ledger(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Rebuild open positions from BUY/SELL events; SELL keeps the entry average."""
    book: dict[str, dict[str, Any]] = {}
    for row in rows:
        token = str(row.get("token_id") or "")
        event = str(row.get("event") or "")
        if not token or event not in {"BUY", "SELL", "STOP_UPDATE"}:
            continue
        state = book.setdefault(token, {
            "token_id": token,
            "chain": row.get("chain"),
            "qty": 0.0,
            "notional": 0.0,
            "entry_price_usd": None,
            "stop_price_usd": None,
            "tp_ladder": [],
            "opened_ts": None,
            "source": row.get("source"),
            "observed_ts": row.get("observed_ts"),
        })
        quantity = to_number(row.get("quantity")) or 0.0
        amount = to_number(row.get("amount_usd")) or 0.0
        price = to_number(row.get("price_usd")) or 0.0
        if event == "BUY" and quantity > 0:
            state["qty"] += quantity
            state["notional"] += amount
            state["entry_price_usd"] = state["notional"] / state["qty"]
            state["stop_price_usd"] = to_number(row.get("stop_price_usd")) or state["stop_price_usd"]
            state["opened_ts"] = state["opened_ts"] or row.get("as_of_ts")
            state["source"] = row.get("source") or state["source"]
            state["observed_ts"] = row.get("observed_ts") or state["observed_ts"]
            try:
                ladder = json.loads(row.get("tp_ladder") or "[]")
            except (TypeError, json.JSONDecodeError):
                ladder = []
            if isinstance(ladder, list):
                state["tp_ladder"] = [item for item in ladder if isinstance(item, dict)]
        elif event == "SELL" and quantity > 0:
            if state["entry_price_usd"] is None and price > 0:
                state["entry_price_usd"] = price
            state["qty"] = max(0.0, state["qty"] - quantity)
            state["notional"] = state["qty"] * (state["entry_price_usd"] or 0.0)
        elif event == "STOP_UPDATE":
            stop = to_number(row.get("stop_price_usd"))
            if stop is not None and (state["stop_price_usd"] is None or stop > state["stop_price_usd"]):
                state["stop_price_usd"] = stop
    return {token: state for token, state in book.items() if state["qty"] > 0}


def price_at_or_before(
    series: Sequence[tuple[int, float, str | None]], epoch: int,
) -> tuple[int, float, str | None] | None:
    found = None
    for item in series:
        if item[0] > epoch:
            break
        found = item
    return found


def price_history(config: Any) -> dict[str, list[tuple[int, float, str | None]]]:
    return load_prices(config)


def write_agent_files(
    directory: Path, columns: Sequence[str],
    approved: Sequence[Mapping[str, Any]],
    rejected: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
) -> None:
    ensure_agent_files(directory, columns)
    write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *columns], approved)
    write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *columns], rejected)
    append_jsonl(directory / "raw.jsonl", records)


def record(
    ctx: Any, agent: str, token_id: str, field_name: str, value: Any,
    source: str, observed_ts: str | None = None,
    null_reason: str | None = None, source_url: str | None = None,
) -> dict[str, Any]:
    """One auditable datapoint: value or null with a reason, always with a source."""
    return {
        "run_id": ctx.run_id,
        "agent": agent,
        "token_id": str(token_id),
        "as_of_ts": ctx.as_of_ts,
        "observed_ts": observed_ts,
        "source": source or "unknown",
        "source_url": source_url,
        "field": field_name,
        "value": value if value is not None else None,
        "null_reason": None if value is not None else (null_reason or "no_data"),
        "http_status": 0,
        "raw_hash": None,
    }


def base_row(ctx: Any, token_id: str, **values: Any) -> dict[str, Any]:
    return blank_row(COMMON_COLUMNS, **{
        "run_id": ctx.run_id,
        "token_id": str(token_id),
        "as_of_ts": ctx.as_of_ts,
        **values,
    })


def disabled(config: Any) -> bool:
    return kill_switch_path(config).is_file()
