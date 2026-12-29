import csv
import json

from conftest import FakeFetcher

from phase8.wallets import WalletTracker, compute_positions, load_leaderboard, summarise_wallets


def _candidate(ctx, **extra):
    base = {
        "token_id": "solana:Candidate111111",
        "chain": "solana",
        "address": "Candidate111111",
        "pair_address": "Pair111",
        "symbol": "PEPEAI",
        "name": "Pepe AI",
        "liquidity_usd": 10000,
        "price_usd": 0.002,
        "first_seen_ts": "2026-12-19T10:00:00Z",
        "source": "dexscreener",
        "source_url": "https://api.dexscreener.com/tokens/v1/solana/Candidate111111",
        "observed_ts": ctx.as_of_ts,
    }
    base.update(extra)
    return base


def _trade(ts, side, trader, volume, price, *, token="Candidate111111",
           tx="tx1", anomalous=False):
    return {
        "attributes": {
            "block_timestamp": ts,
            "kind": side,
            "volume_in_usd": str(volume) if volume is not None else None,
            "tx_from_address": trader,
            "from_token_address": token if side == "sell" else "So1111111111",
            "to_token_address": "So1111111111" if side == "sell" else token,
            "price_from_in_usd": str(price) if price is not None else None,
            "price_to_in_usd": str(price) if price is not None else None,
            "tx_hash": tx,
            "is_anomalous": anomalous,
        }
    }


def _payload(trades):
    return {"data": trades}


def test_positions_use_average_cost_and_mark_open_holdings():
    trades = [
        {"trade_id": "t1", "wallet_id": "solana:W1", "wallet": "W1", "chain": "solana",
         "token_id": "solana:T", "symbol": "T", "side": "buy", "volume_usd": 100.0,
         "price_usd": 0.001, "ts": "2026-12-19T11:00:00Z", "epoch": 100, "trade_id_src": "x"},
        {"trade_id": "t2", "wallet_id": "solana:W1", "wallet": "W1", "chain": "solana",
         "token_id": "solana:T", "symbol": "T", "side": "sell", "volume_usd": 150.0,
         "price_usd": 0.0015, "ts": "2026-12-19T11:30:00Z", "epoch": 200},
        {"trade_id": "t3", "wallet_id": "solana:W1", "wallet": "W1", "chain": "solana",
         "token_id": "solana:T", "symbol": "T", "side": "buy", "volume_usd": 50.0,
         "price_usd": 0.0025, "ts": "2026-12-19T11:40:00Z", "epoch": 300},
    ]
    prices = {"solana:T": (400, 0.002)}
    positions = compute_positions(trades, prices)
    assert len(positions) == 1
    position = positions[0]
    assert position["status"] == "open"
    assert round(position["realized_pnl_usd"], 2) == 50.0
    assert round(position["unrealized_pnl_usd"], 2) == -10.0
    assert round(position["total_pnl_usd"], 2) == 40.0
    assert round(position["roi_pct"], 2) == 26.67
    assert position["basis"] == "complete"


def test_unmatched_sells_and_missing_marks_stay_unknown_not_invented():
    trades = [
        {"trade_id": "s1", "wallet_id": "solana:W2", "wallet": "W2", "chain": "solana",
         "token_id": "solana:T", "symbol": "T", "side": "sell", "volume_usd": 80.0,
         "price_usd": 0.002, "ts": "2026-12-19T11:00:00Z", "epoch": 100},
        {"trade_id": "b1", "wallet_id": "solana:W2", "wallet": "W2", "chain": "solana",
         "token_id": "solana:T", "symbol": "T", "side": "buy", "volume_usd": 20.0,
         "price_usd": 0.001, "ts": "2026-12-19T11:10:00Z", "epoch": 200},
    ]
    position = compute_positions(trades, {})[0]
    assert position["status"] == "open"
    assert position["unmatched_sell_usd"] == 80.0
    # The open lot is marked at the last observed trade price, but profit stays
    # partial because the sell that came before the first observed buy has no cost basis.
    assert position["mark_price_source"] == "last_trade"
    assert position["realized_pnl_usd"] == 0.0
    assert position["basis"] == "partial"


def test_wallet_without_priced_buy_has_no_invented_profit(config):
    trades = [
        {"trade_id": "b1", "wallet_id": "solana:W3", "wallet": "W3", "chain": "solana",
         "token_id": "solana:T", "symbol": "T", "side": "buy", "volume_usd": 20.0,
         "price_usd": None, "ts": "2026-12-19T11:10:00Z", "epoch": 200},
    ]
    position = compute_positions(trades, {})[0]
    assert position["realized_pnl_usd"] is None
    assert position["total_pnl_usd"] is None
    assert position["basis"] == "none"
    wallets = summarise_wallets(trades, [position], config)
    assert wallets[0]["wallet_status"] == "unknown"
    assert wallets[0]["profit_rank"] is None


def test_wallet_tracker_records_trades_and_ranks_profitable_wallets(config, ctx):
    from phase3.history import append_prices

    append_prices(config, [_candidate(ctx)], ctx)
    trades = [
        _trade("2026-12-19T11:00:00Z", "buy", "WalletGood111", 100, 0.001, tx="txb1"),
        _trade("2026-12-19T11:30:00Z", "sell", "WalletGood111", 150, 0.0015, tx="txs1"),
        _trade("2026-12-19T11:40:00Z", "buy", "WalletGood111", 50, 0.0025, tx="txb2"),
        _trade("2026-12-19T11:05:00Z", "buy", "WalletSmall111", 30, 0.001, tx="txb3"),
        _trade("2026-12-19T11:06:00Z", "buy", "WalletNoPrice111", 30, None, tx="txb4"),
        _trade("2026-12-19T11:07:00Z", "buy", "WalletAnom111", 80, 0.001, tx="txb5", anomalous=True),
        _trade("2026-12-19T11:08:00Z", "buy", "WalletDust111", 1, 0.001, tx="txb6"),
        _trade("2026-12-19T12:05:00Z", "buy", "WalletFuture111", 80, 0.001, tx="txb7"),
        _trade("2026-12-19T11:20:00Z", "sell", "WalletLose111", 100, 0.001, tx="txs2"),
        _trade("2026-12-19T11:10:00Z", "buy", "WalletLose111", 100, 0.002, tx="txb8"),
        _trade("2026-12-19T11:15:00Z", "buy", "WalletLose111", 100, 0.002, tx="txb9"),
    ]
    fetcher = FakeFetcher({"/trades": _payload(trades)})
    tracker = WalletTracker(config)
    summary = tracker.run(ctx, fetcher, [_candidate(ctx)])

    assert summary["status"] == "ok"
    assert summary["counts"]["trades_total"] == 8  # future trade dropped before tracker
    assert summary["counts"]["trades_new"] == 8
    top = summary["top_wallets"]
    assert [row["wallet"] for row in top] == ["WalletGood111"]
    good = top[0]
    assert good["rank"] == 1
    assert round(good["total_pnl_usd"], 2) == 40.0
    # The token still has an open lot, so the position is not counted as closed.
    assert good["closed_positions"] == 0
    assert good["win_rate_pct"] is None
    assert good["confidence"] == "low"

    directory = config.path("storage.root") / "wallets"
    with (directory / "wallet_trades.csv").open(newline="", encoding="utf-8") as handle:
        ledger = list(csv.DictReader(handle))
    assert len(ledger) == 8
    assert all(row["source"] == "geckoterminal" and row["source_url"] for row in ledger)

    with (directory / "wallets.csv").open(newline="", encoding="utf-8") as handle:
        wallets = {row["wallet_id"]: row for row in csv.DictReader(handle)}
    assert "solana:WalletLose111" in wallets  # losers are kept, not dropped
    assert wallets["solana:WalletGood111"]["wallet_status"] == "profitable"
    assert wallets["solana:WalletLose111"]["wallet_status"] == "losing"
    assert wallets["solana:WalletLose111"]["profit_rank"] == "2"
    # One buy only: observed but not eligible for ranking.
    assert "solana:WalletSmall111" in wallets
    assert wallets["solana:WalletSmall111"]["profit_rank"] == ""
    assert wallets["solana:WalletSmall111"]["wallet_status"] == "profitable"  # visible gain, not enough evidence
    # No price on the buy: cost basis stays unknown.
    assert wallets["solana:WalletNoPrice111"]["wallet_status"] == "unknown"
    # Anomalous, dust and future trades never entered the ledger.
    assert not any("Anom" in key or "Dust" in key or "Future" in key for key in wallets)

    for name in ("approved.csv", "rejected.csv", "raw.jsonl"):
        assert (directory / name).is_file()
    rejected = (directory / "rejected.csv").read_text(encoding="utf-8")
    assert "INSUFFICIENT_TRADES" in rejected
    assert "WalletLose111" not in rejected
    assert "WalletGood111" in (directory / "followed_activity.csv").read_text(encoding="utf-8")

    # A second pass over the same feed does not duplicate the ledger.
    again = tracker.run(ctx, fetcher, [_candidate(ctx)])
    assert again["counts"]["trades_new"] == 0
    assert again["counts"]["trades_total"] == 8
    with (directory / "wallet_trades.csv").open(newline="", encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 8
    assert load_leaderboard(config)["top_wallets"][0]["wallet"] == "WalletGood111"


def test_wallet_tracker_disabled_writes_no_fabricated_leader(config, ctx):
    config.data["wallet_tracking"]["enabled"] = False
    fetcher = FakeFetcher({"/trades": _payload([])})
    summary = WalletTracker(config).run(ctx, fetcher, [_candidate(ctx)])
    assert summary["status"] == "disabled"
    assert summary["top_wallets"] == []
    assert fetcher.calls == []
    directory = config.path("storage.root") / "wallets"
    assert (directory / "summary.json").is_file()
    assert json.loads((directory / "summary.json").read_text(encoding="utf-8"))["status"] == "disabled"
