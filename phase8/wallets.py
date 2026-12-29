"""Wallet tracker: who traded which token, and which observed wallets made money.

Every run reads the public GeckoTerminal trades of the tokens the desk is
already analysing (same calls the On-chain agent makes, so no extra API load)
and appends each new buy/sell to a cumulative ledger under ``data/wallets/``:
wallet, chain, token, side, USD size, token price and amount, tx hash, time,
and the source URL. Nothing is invented: a missing field stays null.

From that ledger positions are rebuilt deterministically with average-cost
accounting:
* realised PnL comes from sells matched against observed buys,
* unrealised PnL marks an open position at the latest observed price in the
  price history (or the latest observed trade price when history has none),
* a wallet with no priced buy has unknown cost basis, so its PnL is null
  rather than a made-up number,
* sells larger than the observed holdings are only matched for the part whose
  cost was observed; the rest is reported as unmatched and makes the basis
  "partial". Trades older than the first observation of a pool are invisible
  on the free feed, which is why every output is labelled experimental.

Outputs (all under ``data/wallets/``):
* ``wallet_trades.csv``: cumulative observed buy/sell ledger (deduplicated),
* ``positions.csv``: per wallet + token position, PnL and open/closed status,
* ``wallets.csv``: one summary row per observed wallet, losers included,
* ``top_wallets.csv``: profitable wallets ranked by total observed PnL,
* ``followed_activity.csv``: latest buys/sells of those top wallets,
* ``approved.csv`` / ``rejected.csv`` / ``raw.jsonl``: factor files,
* ``summary.json``: counts, top list and recent activity for reports.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from phase1.infra import FetchResult, make_record
from phase1.schemas import (
    COMMON_COLUMNS, FOLLOWED_ACTIVITY_COLUMNS, REASON_COLUMNS, WALLET_COLUMNS,
    WALLET_POSITION_COLUMNS, WALLET_SUMMARY_COLUMNS, WALLET_TRADE_COLUMNS,
    append_jsonl, ensure_agent_files, write_rows,
)
from phase1.util import iso_from_epoch, parse_ts, to_number
from phase2.data import fetch_trades
from phase3.history import load_prices

METHOD = "observed_pool_trades_v1"
NOTE = (
    "Profit is estimated only from buys and sells visible in observed pools. Trades before "
    "monitoring started can be missing, so the leaderboard is experimental and not financial advice."
)
SOURCE = "geckoterminal"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
EPS = 1e-12


def _r(value: float | None, digits: int = 4) -> float | None:
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return round(float(value), digits)


def _wallet_norm(chain: str, raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if len(text) < 8 or text.lower() == ZERO_ADDRESS:
        return None
    return text if chain == "solana" else text.lower()


def _is_true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes"}


def _trade_id(
    chain: str, wallet: str, token_id: str, side: str, ts: str, tx_hash: Any,
    volume: float, price: float | None,
) -> str:
    seed = "|".join([
        chain, wallet, token_id, side, str(ts), str(tx_hash or ""),
        f"{volume:.8f}", "" if price is None else f"{price:.12g}",
    ])
    return "wt-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:24]


def latest_prices(config: Any, as_of_epoch: int) -> dict[str, tuple[int, float]]:
    """Latest price at or before the snapshot time for every token in history."""
    output: dict[str, tuple[int, float]] = {}
    for token, series in load_prices(config).items():
        found: tuple[int, float] | None = None
        for epoch, price, _source in series:
            if epoch > as_of_epoch:
                break
            found = (epoch, price)
        if found is not None:
            output[token] = found
    return output


def _load_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for raw in csv.DictReader(handle):
            if not raw.get("trade_id") or not raw.get("wallet_id"):
                continue
            side = str(raw.get("side") or "").lower()
            if side not in {"buy", "sell"}:
                continue
            epoch_raw = to_number(raw.get("epoch"))
            rows.append({
                "trade_id": raw.get("trade_id"),
                "wallet_id": raw.get("wallet_id"),
                "wallet": raw.get("wallet"),
                "chain": raw.get("chain"),
                "token_id": raw.get("token_id"),
                "symbol": raw.get("symbol") or "",
                "side": side,
                "volume_usd": to_number(raw.get("volume_usd")),
                "price_usd": to_number(raw.get("price_usd")),
                "token_amount": to_number(raw.get("token_amount")),
                "ts": raw.get("ts") or "",
                "epoch": int(epoch_raw) if epoch_raw is not None else 0,
                "tx_hash": raw.get("tx_hash") or None,
                "pair_address": raw.get("pair_address") or None,
                "source": raw.get("source") or SOURCE,
                "source_url": raw.get("source_url") or None,
                "run_id": raw.get("run_id") or None,
                "observed_ts": raw.get("observed_ts") or None,
            })
    return rows


def _load_previous_summaries(path: Path) -> dict[str, dict[str, str]]:
    """First-seen time per wallet survives even if old ledger rows are pruned."""
    if not path.is_file():
        return {}
    output: dict[str, dict[str, str]] = {}
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                wallet_id = row.get("wallet_id")
                if wallet_id:
                    output[str(wallet_id)] = {
                        "first_seen_ts": row.get("first_seen_ts") or "",
                        "wallet": row.get("wallet") or "",
                        "chain": row.get("chain") or "",
                    }
    except OSError:
        return {}
    return output


def compute_positions(
    trades: Sequence[Mapping[str, Any]], prices: Mapping[str, tuple[int, float]],
) -> list[dict[str, Any]]:
    """Average-cost positions and PnL for every wallet + token pair in the ledger."""
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for trade in trades:
        wallet_id = str(trade.get("wallet_id") or "")
        token_id = str(trade.get("token_id") or "")
        if not wallet_id or not token_id:
            continue
        groups.setdefault((wallet_id, token_id), []).append(trade)

    positions: list[dict[str, Any]] = []
    for (wallet_id, token_id), items in sorted(groups.items()):
        items = sorted(items, key=lambda item: (int(item.get("epoch") or 0), str(item.get("trade_id") or "")))
        first = items[0]
        symbol = ""
        buys = sells = priced_trades = unpriced_trades = 0
        buy_volume = sell_volume = priced_buy_volume = priced_sell_volume = 0.0
        qty = cost = realized = unmatched_sell = 0.0
        bought_qty = sold_qty = 0.0
        mark_price: float | None = None
        mark_price_source: str | None = None
        mark_ts: str | None = None
        last_trade_price: float | None = None
        last_trade_ts: str | None = None
        last_price_epoch = -1
        first_ts: str | None = None
        last_ts: str | None = None
        for trade in items:
            side = str(trade.get("side") or "").lower()
            volume = to_number(trade.get("volume_usd"))
            price = to_number(trade.get("price_usd"))
            epoch = int(trade.get("epoch") or 0)
            ts = str(trade.get("ts") or "")
            if trade.get("symbol") and not symbol:
                symbol = str(trade.get("symbol"))
            if first_ts is None and ts:
                first_ts = ts
            if ts:
                last_ts = ts
            if volume is None or volume <= 0:
                unpriced_trades += 1
                continue
            if price is not None and price > 0 and epoch >= last_price_epoch:
                last_trade_price, last_trade_ts, last_price_epoch = price, ts, epoch
            if side == "buy":
                buys += 1
                buy_volume += volume
                if price is None or price <= 0:
                    unpriced_trades += 1
                    continue
                priced_trades += 1
                amount = volume / price
                bought_qty += amount
                priced_buy_volume += volume
                qty += amount
                cost += volume
            elif side == "sell":
                sells += 1
                sell_volume += volume
                if price is None or price <= 0:
                    unpriced_trades += 1
                    continue
                priced_trades += 1
                amount = volume / price
                sold_qty += amount
                priced_sell_volume += volume
                if qty > EPS and amount > 0:
                    matched = min(amount, qty)
                    proceeds = volume * (matched / amount)
                    cost_matched = cost * (matched / qty)
                    realized += proceeds - cost_matched
                    qty -= matched
                    cost -= cost_matched
                    if qty < EPS:
                        qty, cost = 0.0, 0.0
                    if amount - matched > EPS:
                        unmatched_sell += volume - proceeds
                else:
                    unmatched_sell += volume
            else:
                unpriced_trades += 1

        pnl_known = priced_buy_volume > 0
        open_position = qty > EPS
        history = prices.get(token_id)
        if history is not None:
            mark_price, mark_price_source, mark_ts = history[1], "price_history", iso_from_epoch(history[0])
        elif last_trade_price is not None:
            mark_price, mark_price_source, mark_ts = last_trade_price, "last_trade", last_trade_ts
        market_value: float | None = None
        unrealized: float | None = 0.0 if not open_position else None
        if open_position and mark_price is not None and mark_price > 0:
            market_value = qty * mark_price
            unrealized = market_value - cost
        if pnl_known:
            realized_out: float | None = realized
            total_pnl: float | None = None if unrealized is None else realized + unrealized
        else:
            realized_out = None
            total_pnl = None
        if not pnl_known:
            basis = "none"
        elif unpriced_trades > 0 or unmatched_sell > 0 or (open_position and unrealized is None):
            basis = "partial"
        else:
            basis = "complete"
        if open_position:
            status = "open"
        elif sells > 0:
            status = "closed"
        else:
            status = "unknown"
        roi = (100.0 * total_pnl / priced_buy_volume) if total_pnl is not None and priced_buy_volume > 0 else None
        positions.append({
            "wallet_id": wallet_id,
            "wallet": first.get("wallet"),
            "chain": first.get("chain"),
            "token_id": token_id,
            "symbol": symbol,
            "buys": buys,
            "sells": sells,
            "buy_volume_usd": _r(buy_volume, 6),
            "sell_volume_usd": _r(sell_volume, 6),
            "priced_buy_volume_usd": _r(priced_buy_volume, 6),
            "realized_pnl_usd": _r(realized_out),
            "unrealized_pnl_usd": _r(unrealized),
            "total_pnl_usd": _r(total_pnl),
            "roi_pct": _r(roi, 2),
            "token_qty_open": _r(qty, 8) if open_position else 0.0,
            "cost_basis_open_usd": _r(cost, 6) if open_position else 0.0,
            "mark_price_usd": _r(mark_price, 12) if mark_price is not None else None,
            "mark_price_source": mark_price_source,
            "mark_price_ts": mark_ts,
            "market_value_usd": _r(market_value),
            "avg_buy_price_usd": _r(priced_buy_volume / bought_qty, 12) if bought_qty > 0 else None,
            "avg_sell_price_usd": _r(priced_sell_volume / sold_qty, 12) if sold_qty > 0 else None,
            "unmatched_sell_usd": _r(unmatched_sell, 6),
            "priced_trades": priced_trades,
            "unpriced_trades": unpriced_trades,
            "basis": basis,
            "status": status,
            "first_trade_ts": first_ts,
            "last_trade_ts": last_ts,
        })
    return positions


def summarise_wallets(
    trades: Sequence[Mapping[str, Any]], positions: Sequence[Mapping[str, Any]],
    config: Any, previous: Mapping[str, Mapping[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate positions and raw trades into one row per wallet plus eligibility."""
    by_wallet: dict[str, list[Mapping[str, Any]]] = {}
    for position in positions:
        by_wallet.setdefault(str(position["wallet_id"]), []).append(position)
    trades_by_wallet: dict[str, list[Mapping[str, Any]]] = {}
    for trade in trades:
        trades_by_wallet.setdefault(str(trade.get("wallet_id") or ""), []).append(trade)
    min_trades = int(config.get("wallet_tracking.min_trades_for_ranking", 2) or 2)
    min_volume = float(config.get("wallet_tracking.min_buy_volume_usd", 20.0) or 0.0)
    medium_closed = int(config.get("wallet_tracking.confidence_medium_closed", 2) or 2)
    high_closed = int(config.get("wallet_tracking.confidence_high_closed", 5) or 5)

    wallets: list[dict[str, Any]] = []
    for wallet_id in sorted(set(by_wallet) | set(trades_by_wallet)):
        token_trades = [t for t in trades_by_wallet.get(wallet_id, []) if t.get("wallet_id") == wallet_id]
        token_positions = by_wallet.get(wallet_id, [])
        if not token_trades and not token_positions:
            continue
        first_trade = min(token_trades, key=lambda t: int(t.get("epoch") or 0)) if token_trades else {}
        last_trade = max(token_trades, key=lambda t: (int(t.get("epoch") or 0), str(t.get("trade_id") or ""))) if token_trades else {}
        chain = str(first_trade.get("chain") or (token_positions[0].get("chain") if token_positions else "") or "")
        wallet = str(first_trade.get("wallet") or (token_positions[0].get("wallet") if token_positions else "") or "")
        buys = sum(int(p.get("buys") or 0) for p in token_positions)
        sells = sum(int(p.get("sells") or 0) for p in token_positions)
        trades_observed = len(token_trades) if token_trades else buys + sells
        buy_volume = sum(float(p.get("buy_volume_usd") or 0) for p in token_positions)
        sell_volume = sum(float(p.get("sell_volume_usd") or 0) for p in token_positions)
        priced_buy_volume = sum(float(p.get("priced_buy_volume_usd") or 0) for p in token_positions)
        known = [p for p in token_positions if p.get("total_pnl_usd") is not None]
        realized_values = [p for p in token_positions if p.get("realized_pnl_usd") is not None]
        realized = sum(float(p["realized_pnl_usd"]) for p in realized_values) if realized_values else None
        unrealized = sum(float(p["unrealized_pnl_usd"]) for p in token_positions if p.get("unrealized_pnl_usd") is not None)
        partial_mark = any(p.get("status") == "open" and p.get("unrealized_pnl_usd") is None for p in token_positions)
        total_pnl = (realized + unrealized) if realized is not None and not partial_mark else None
        if realized is None:
            basis = "none"
        elif partial_mark or any(p.get("basis") == "partial" for p in token_positions):
            basis = "partial"
        else:
            basis = "complete"
        priced_trades = sum(int(p.get("priced_trades") or 0) for p in token_positions)
        closed = [p for p in token_positions if p.get("status") == "closed" and p.get("realized_pnl_usd") is not None]
        winning = [p for p in closed if float(p["realized_pnl_usd"]) > 0]
        open_positions = [p for p in token_positions if p.get("status") == "open"]
        best = max(known, key=lambda p: (float(p["total_pnl_usd"]), str(p.get("token_id"))), default=None)
        buys_list = [t for t in token_trades if t.get("side") == "buy"]
        sells_list = [t for t in token_trades if t.get("side") == "sell"]
        last_buy = max(buys_list, key=lambda t: (int(t.get("epoch") or 0), str(t.get("trade_id") or "")), default=None)
        last_sell = max(sells_list, key=lambda t: (int(t.get("epoch") or 0), str(t.get("trade_id") or "")), default=None)
        previous_row = (previous or {}).get(wallet_id) or {}
        seen_candidates = [
            value for value in [
                previous_row.get("first_seen_ts"), first_trade.get("ts"),
                *(p.get("first_trade_ts") for p in token_positions),
            ] if value
        ]
        first_seen = min(str(value) for value in seen_candidates) if seen_candidates else None

        total_trades = int(trades_observed or 0)
        reason_code: str | None = None
        reason_detail: str | None = None
        if total_trades < min_trades:
            reason_code, reason_detail = "INSUFFICIENT_TRADES", f"{total_trades} observed trade(s), need at least {min_trades}"
        elif priced_buy_volume <= 0:
            reason_code, reason_detail = "NO_PRICED_BUYS", "no observed buy with a usable price, cost basis unknown"
        elif total_pnl is None:
            reason_code, reason_detail = "PNL_UNKNOWN", "profit could not be computed from observed trades"
        elif priced_buy_volume < min_volume:
            reason_code, reason_detail = "BELOW_MIN_VOLUME", f"priced buy volume {round(priced_buy_volume, 2)} USD is below {min_volume} USD"
        eligible = reason_code is None
        if total_pnl is None:
            status = "unknown"
        elif total_pnl > 0:
            status = "profitable"
        elif total_pnl < 0:
            status = "losing"
        else:
            status = "flat"
        if basis == "complete" and len(closed) >= high_closed and len({p["token_id"] for p in token_positions}) >= 3:
            confidence = "high"
        elif len(closed) >= medium_closed and total_trades >= 4:
            confidence = "medium"
        else:
            confidence = "low"
        wallets.append({
            "wallet_id": wallet_id,
            "wallet": wallet,
            "chain": chain,
            "trades_observed": total_trades,
            "buys": buys,
            "sells": sells,
            "tokens_seen": len({p["token_id"] for p in token_positions}),
            "tokens_bought": len({p["token_id"] for p in token_positions if int(p.get("buys") or 0) > 0}),
            "tokens_sold": len({p["token_id"] for p in token_positions if int(p.get("sells") or 0) > 0}),
            "buy_volume_usd": _r(buy_volume, 4),
            "sell_volume_usd": _r(sell_volume, 4),
            "net_flow_usd": _r(sell_volume - buy_volume, 4),
            "realized_pnl_usd": _r(realized),
            "unrealized_pnl_usd": _r(unrealized) if realized is not None else None,
            "total_pnl_usd": _r(total_pnl),
            "roi_pct": _r(100.0 * total_pnl / priced_buy_volume, 2) if total_pnl is not None and priced_buy_volume > 0 else None,
            "closed_positions": len(closed),
            "winning_positions": len(winning),
            "win_rate_pct": _r(100.0 * len(winning) / len(closed), 2) if closed else None,
            "open_positions": len(open_positions),
            "best_token_id": best.get("token_id") if best else None,
            "best_token_symbol": best.get("symbol") if best else None,
            "best_token_pnl_usd": _r(float(best["total_pnl_usd"])) if best else None,
            "last_buy_ts": last_buy.get("ts") if last_buy else None,
            "last_buy_symbol": last_buy.get("symbol") if last_buy else None,
            "last_sell_ts": last_sell.get("ts") if last_sell else None,
            "last_sell_symbol": last_sell.get("symbol") if last_sell else None,
            "first_seen_ts": first_seen,
            "last_active_ts": last_trade.get("ts") if last_trade else None,
            "pnl_basis": basis,
            "wallet_confidence": confidence,
            "wallet_status": status,
            "profit_rank": None,
            "reason_code": reason_code,
            "reason_detail": reason_detail,
            "_eligible": eligible,
            "_priced_buy_volume": priced_buy_volume,
            "_priced_trades": priced_trades,
        })

    eligible_rows = [row for row in wallets if row["_eligible"]]
    eligible_rows.sort(key=lambda row: (
        -(float(row["total_pnl_usd"]) if row["total_pnl_usd"] is not None else -1e18),
        -(float(row["realized_pnl_usd"]) if row["realized_pnl_usd"] is not None else -1e18),
        -float(row["buy_volume_usd"] or 0),
        str(row["wallet_id"]),
    ))
    for rank, row in enumerate(eligible_rows, start=1):
        row["profit_rank"] = rank
    return wallets


def load_leaderboard(config: Any) -> dict[str, Any] | None:
    """Read the latest wallet summary written by the tracker, if any."""
    path = config.path("storage.root") / "wallets" / "summary.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


class WalletTracker:
    """Phase 8 agent: observe wallet flows and rank wallets by observed profit."""

    name = "wallets"

    def __init__(self, config: Any):
        self.config = config

    def _observed(self, ctx: Any) -> FetchResult:
        return FetchResult("derived", "", payload={}, observed_ts=ctx.as_of_ts)

    def _fetch_universe_trades(
        self, ctx: Any, fetcher: Any, candidates: Sequence[Mapping[str, Any]],
    ) -> tuple[list[Mapping[str, Any]], int, int]:
        """Collect new deduplicated trades from every token in the active universe."""
        min_trade = float(self.config.get("wallet_tracking.min_trade_usd", 5.0) or 0.0)
        observed: list[Mapping[str, Any]] = []
        tokens_failed = 0
        skipped = 0
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            chain = str(candidate.get("chain") or "")
            token_id = str(candidate.get("token_id") or "")
            pair = candidate.get("pair_address")
            symbol = str(candidate.get("symbol") or "")
            if not chain or not token_id:
                continue
            trades, result = fetch_trades(ctx, fetcher, dict(candidate))
            if not result.ok:
                tokens_failed += 1
                continue
            for trade in trades:
                side = str(trade.get("side") or "").lower()
                if side not in {"buy", "sell"}:
                    skipped += 1
                    continue
                if _is_true(trade.get("is_anomalous")):
                    skipped += 1
                    continue
                volume = to_number(trade.get("volume_usd"))
                price = to_number(trade.get("price_usd"))
                wallet = _wallet_norm(chain, trade.get("trader"))
                if volume is None or volume <= 0 or wallet is None:
                    skipped += 1
                    continue
                if volume < min_trade:
                    skipped += 1
                    continue
                epoch = int(trade.get("epoch") or 0)
                ts = str(trade.get("ts") or "")
                if epoch <= 0 or not ts:
                    skipped += 1
                    continue
                if price is not None and price <= 0:
                    price = None
                amount = _r(volume / price, 8) if price else None
                wallet_id = f"{chain}:{wallet}"
                tx_hash = trade.get("tx_hash")
                observed.append({
                    "trade_id": _trade_id(chain, wallet, token_id, side, ts, tx_hash, volume, price),
                    "wallet_id": wallet_id,
                    "wallet": wallet,
                    "chain": chain,
                    "token_id": token_id,
                    "symbol": symbol,
                    "side": side,
                    "volume_usd": _r(volume, 8),
                    "price_usd": _r(price, 12) if price is not None else None,
                    "token_amount": amount,
                    "ts": ts,
                    "epoch": epoch,
                    "tx_hash": tx_hash,
                    "pair_address": candidate.get("pair_address"),
                    "is_anomalous": False,
                    "source": SOURCE,
                    "source_url": result.url,
                    "run_id": ctx.run_id,
                    "observed_ts": result.observed_ts or ctx.as_of_ts,
                })
        return observed, tokens_failed, skipped

    def run(
        self, ctx: Any, fetcher: Any, candidates: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        directory = self.config.path("storage.root") / self.name
        ensure_agent_files(directory, WALLET_COLUMNS)
        as_of = parse_ts(ctx.as_of_ts)
        as_of_epoch = int(as_of.timestamp()) if as_of else 0
        enabled = bool(self.config.get("wallet_tracking.enabled", True)) and bool(self.config.get(f"agents.enabled.{self.name}", True))
        if not enabled:
            summary = {
                "status": "disabled", "as_of_ts": ctx.as_of_ts, "run_id": ctx.run_id,
                "method": METHOD, "note": NOTE, "counts": {
                    "wallets_seen": 0, "eligible": 0, "top": 0, "trades_new": 0,
                    "trades_total": 0, "tokens_tracked": 0, "tokens_failed": 0,
                },
                "top_wallets": [], "recent_activity": [],
            }
            self._write_summary(directory, summary)
            return summary

        ledger_path = directory / "wallet_trades.csv"
        previous = {row["trade_id"]: row for row in _load_ledger(ledger_path)}
        before = len(previous)

        fresh, tokens_failed, skipped = self._fetch_universe_trades(ctx, fetcher, candidates)
        new_count = 0
        for row in fresh:
            if row["trade_id"] not in previous:
                previous[row["trade_id"]] = row
                new_count += 1
        ledger = sorted(previous.values(), key=lambda row: (int(row.get("epoch") or 0), str(row.get("trade_id") or "")))
        write_rows(ledger_path, WALLET_TRADE_COLUMNS, ledger)

        as_of_ledger = [row for row in ledger if int(row.get("epoch") or 0) <= as_of_epoch] if as_of_epoch else ledger
        prices = latest_prices(self.config, as_of_epoch) if as_of_epoch else {}
        prior_summaries = _load_previous_summaries(directory / "wallets.csv")
        positions = compute_positions(as_of_ledger, prices)
        wallets = summarise_wallets(as_of_ledger, positions, self.config, prior_summaries)

        top_n = int(self.config.get("wallet_tracking.top_n", 25) or 25)
        activity_limit = int(self.config.get("wallet_tracking.activity_limit", 300) or 300)

        summary_rows: list[dict[str, Any]] = []
        approved_rows: list[dict[str, Any]] = []
        rejected_rows: list[dict[str, Any]] = []
        raw_records: list[dict[str, Any]] = []
        derived = self._observed(ctx)
        for wallet in wallets:
            public = {key: value for key, value in wallet.items() if not str(key).startswith("_")}
            summary_rows.append(public)
            reasons = [NOTE] if wallet["profit_rank"] else [str(wallet.get("reason_detail") or "not eligible for ranking")]
            row = {
                **{key: None for key in [*COMMON_COLUMNS, *WALLET_COLUMNS]},
                "run_id": ctx.run_id,
                "token_id": wallet["wallet_id"],
                "chain": wallet["chain"],
                "address": wallet["wallet"],
                "symbol": wallet["wallet_id"],
                "name": None,
                "pair_address": None,
                "as_of_ts": ctx.as_of_ts,
                "observed_ts": wallet.get("last_active_ts") or ctx.as_of_ts,
                "source": "geckoterminal",
                "source_url": None,
                **{key: public.get(key) for key in WALLET_COLUMNS if key in public},
                "wallet_id": wallet["wallet_id"],
                "wallet": wallet["wallet"],
                "wallet_verdict": "eligible" if wallet["profit_rank"] else "insufficient_evidence",
                "experimental": True,
                "reasons": json.dumps(reasons, ensure_ascii=False),
            }
            if wallet["profit_rank"]:
                approved_rows.append(row)
                raw_records.append(make_record(
                    ctx.run_id, self.name, wallet["wallet_id"], ctx.as_of_ts, "derived",
                    "total_pnl_usd", wallet["total_pnl_usd"], derived,
                ))
            else:
                rejected_rows.append({
                    **row,
                    "reason_code": wallet.get("reason_code") or "NOT_ELIGIBLE",
                    "reason_detail": wallet.get("reason_detail") or "not enough observed evidence to rank",
                })
                raw_records.append(make_record(
                    ctx.run_id, self.name, wallet["wallet_id"], ctx.as_of_ts, "derived",
                    "total_pnl_usd", None, derived,
                    null_reason=wallet.get("reason_code") or "NOT_ELIGIBLE",
                ))

        ordered_approved = sorted(approved_rows, key=lambda row: int(row.get("profit_rank") or 10**9))
        write_rows(directory / "wallets.csv", WALLET_SUMMARY_COLUMNS, summary_rows)
        write_rows(directory / "positions.csv", WALLET_POSITION_COLUMNS, positions)
        write_rows(directory / "approved.csv", [*COMMON_COLUMNS, *WALLET_COLUMNS], ordered_approved)
        write_rows(directory / "rejected.csv", [*COMMON_COLUMNS, *REASON_COLUMNS, *WALLET_COLUMNS], rejected_rows)
        append_jsonl(directory / "raw.jsonl", raw_records)

        top_rows = [
            row for row in ordered_approved
            if row.get("wallet_status") == "profitable" and int(row.get("profit_rank") or 0) > 0
        ][:top_n]
        top_ids = {str(row["wallet_id"]): int(row["profit_rank"]) for row in top_rows}
        write_rows(directory / "top_wallets.csv", WALLET_SUMMARY_COLUMNS, [
            {**{key: row.get(key) for key in WALLET_SUMMARY_COLUMNS}, "wallet": row.get("wallet") or row.get("address")}
            for row in top_rows
        ])
        followed = sorted(
            [trade for trade in as_of_ledger if str(trade.get("wallet_id")) in top_ids],
            key=lambda trade: (int(trade.get("epoch") or 0), str(trade.get("trade_id") or "")),
            reverse=True,
        )[:activity_limit]
        activity_rows = [{
            "ts": trade.get("ts"), "wallet_id": trade.get("wallet_id"), "wallet": trade.get("wallet"),
            "chain": trade.get("chain"), "tracked_rank": top_ids.get(str(trade.get("wallet_id"))),
            "symbol": trade.get("symbol"), "token_id": trade.get("token_id"), "side": trade.get("side"),
            "volume_usd": trade.get("volume_usd"), "price_usd": trade.get("price_usd"),
            "token_amount": trade.get("token_amount"), "tx_hash": trade.get("tx_hash"),
            "source": trade.get("source"), "source_url": trade.get("source_url"),
        } for trade in followed]
        write_rows(directory / "followed_activity.csv", FOLLOWED_ACTIVITY_COLUMNS, activity_rows)

        top_compact = [{
            "rank": row["profit_rank"], "wallet_id": row["wallet_id"], "wallet": row["wallet"],
            "chain": row["chain"], "total_pnl_usd": row["total_pnl_usd"],
            "realized_pnl_usd": row["realized_pnl_usd"], "unrealized_pnl_usd": row["unrealized_pnl_usd"],
            "roi_pct": row["roi_pct"], "win_rate_pct": row["win_rate_pct"],
            "closed_positions": row["closed_positions"], "buys": row["buys"], "sells": row["sells"],
            "tokens_seen": row["tokens_seen"], "best_token_symbol": row["best_token_symbol"],
            "last_active_ts": row["last_active_ts"], "confidence": row["wallet_confidence"],
            "status": row["wallet_status"],
        } for row in top_rows]
        summary = {
            "status": "ok",
            "as_of_ts": ctx.as_of_ts,
            "run_id": ctx.run_id,
            "method": METHOD,
            "note": NOTE,
            "counts": {
                "wallets_seen": len(wallets),
                "eligible": len(ordered_approved),
                "top": len(top_rows),
                "trades_total": len(ledger),
                "trades_previous": before,
                "trades_new": new_count,
                "tokens_tracked": len(candidates),
                "tokens_failed": tokens_failed,
                "skipped_trades": skipped,
            },
            "top_wallets": top_compact,
            "recent_activity": activity_rows[:20],
        }
        self._write_summary(directory, summary)
        return summary

    @staticmethod
    def _write_summary(directory: Path, summary: Mapping[str, Any]) -> None:
        (directory / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8",
        )
