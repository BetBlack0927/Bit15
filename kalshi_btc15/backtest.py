from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import sys
import time
from itertools import product
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .config import load_settings
from .database import MarketSnapshot, SnapshotDatabase
from .model import FairValueModel, ModelSignal
from .paper_trader import PaperTrader, Position
from .time_features import parse_datetime


SWEEP_MIN_GROSS_EDGE = (0.03, 0.05, 0.07, 0.10, 0.15)
SWEEP_MIN_NET_EDGE_AFTER_FEES = (0.02, 0.04, 0.06, 0.08)
SWEEP_MIN_EXIT_GROSS_PROFIT = (0.03, 0.05, 0.07, 0.10)
SWEEP_STOP_LOSS_NET = (-0.03, -0.05, -0.08, -0.10)
SWEEP_MAX_HOLD_SECONDS = (60.0, 120.0, 180.0, 300.0)
SWEEP_EXCLUDE_FIRST_SECONDS = (0.0, 60.0, 120.0, 180.0, 300.0)
SWEEP_MAX_SECONDS_TO_EXPIRATION = (900.0, 600.0, 300.0, 180.0, 120.0, 60.0)

QUICK_SWEEP_MIN_GROSS_EDGE = (0.05, 0.10, 0.15)
QUICK_SWEEP_MIN_NET_EDGE_AFTER_FEES = (0.04, 0.08)
QUICK_SWEEP_MIN_EXIT_GROSS_PROFIT = (0.05, 0.10)
QUICK_SWEEP_STOP_LOSS_NET = (-0.08, -0.15)
QUICK_SWEEP_MAX_HOLD_SECONDS = (120.0, 300.0)
QUICK_SWEEP_EXCLUDE_FIRST_SECONDS = (0.0, 300.0)
QUICK_SWEEP_MAX_SECONDS_TO_EXPIRATION = (600.0, 300.0, 180.0)
SWEEP_PROGRESS_INTERVAL = 25


@dataclass(frozen=True)
class MarketCompletion:
    market_ticker: str
    completed: bool
    settlement_result: str | None
    yes_settlement_price: float | None
    settlement_source: str | None
    last_snapshot: MarketSnapshot | None


def run_backtest(
    database_path: Path,
    *,
    ticker: str | None = None,
    starting_cash: float = 1000.0,
    trade_quantity: float = 1.0,
    entry_edge: float = 0.03,
    exit_edge: float = 0.005,
    max_position_per_market: float = 5.0,
    max_spread: float = 0.08,
    taker_fee_rate: float = 0.07,
    min_snapshots_per_market: int = 2,
    use_sample_data: bool = False,
    cooldown_seconds: float = 30.0,
    max_trades_per_market: int = 2,
    min_gross_edge: float = 0.03,
    min_net_edge_after_fees: float = 0.02,
    min_expected_profit_after_fees: float = 0.01,
    min_hold_seconds: float = 10.0,
    min_exit_gross_profit: float = 0.03,
    exit_only_if_net_profitable: bool = True,
    max_hold_seconds: float = 180.0,
    stop_loss_net: float = -0.05,
    fee_sensitivity_fee_per_contract: float = 0.01,
    min_seconds_to_expiration: float | None = None,
    max_seconds_to_expiration: float | None = None,
    exclude_first_seconds_of_market: float = 0.0,
    snapshots: list[MarketSnapshot] | None = None,
    persist_trades: bool = True,
    include_detailed: bool = True,
) -> dict:
    database = SnapshotDatabase(database_path)
    if snapshots is None or persist_trades:
        database.initialize()
    if persist_trades:
        database.clear_paper_trade_logs()
    model = FairValueModel()
    trader = PaperTrader(
        starting_cash=starting_cash,
        trade_quantity=trade_quantity,
        entry_edge=entry_edge,
        exit_edge=exit_edge,
        max_position_per_market=max_position_per_market,
        max_spread=max_spread,
        taker_fee_rate=taker_fee_rate,
        cooldown_seconds=cooldown_seconds,
        max_trades_per_market=max_trades_per_market,
        min_gross_edge=min_gross_edge,
        min_net_edge_after_fees=min_net_edge_after_fees,
        min_expected_profit_after_fees=min_expected_profit_after_fees,
        min_hold_seconds=min_hold_seconds,
        min_exit_gross_profit=min_exit_gross_profit,
        exit_only_if_net_profitable=exit_only_if_net_profitable,
        max_hold_seconds=max_hold_seconds,
        stop_loss_net=stop_loss_net,
        min_seconds_to_expiration=min_seconds_to_expiration,
        max_seconds_to_expiration=max_seconds_to_expiration,
        exclude_first_seconds_of_market=exclude_first_seconds_of_market,
    )
    last_snapshots: dict[str, MarketSnapshot] = {}
    last_signals: dict[str, ModelSignal] = {}
    equity_curve: list[float] = [starting_cash]
    completed_count = 0
    skipped = defaultdict(int)

    if snapshots is None:
        snapshots = [database.row_to_snapshot(row) for row in database.iter_snapshots(ticker=ticker)]
    elif ticker:
        snapshots = [snapshot for snapshot in snapshots if snapshot.market_ticker == ticker]
    market_completion = _classify_markets(snapshots)
    snapshots_by_market = _snapshots_by_market(snapshots)
    market_counts = defaultdict(int)
    for snapshot in snapshots:
        market_counts[snapshot.market_ticker] += 1

    for snapshot in snapshots:
        skip_reason = _snapshot_skip_reason(
            snapshot,
            market_counts,
            min_snapshots_per_market=min_snapshots_per_market,
            max_spread=max_spread,
            use_sample_data=use_sample_data,
        )
        if skip_reason:
            skipped[skip_reason] += 1
            continue
        last_snapshots[snapshot.market_ticker] = snapshot
        signal = model.update(snapshot)
        last_signals[snapshot.market_ticker] = signal
        trader.step(snapshot, signal)
        if persist_trades:
            completed_count = _save_new_completed_trades(database, trader, completed_count)
        else:
            completed_count = len(trader.completed_trades)
        equity_curve.append(_portfolio_equity(trader.cash, trader.positions, last_snapshots))

    _settle_completed_open_positions(trader, market_completion, last_signals)
    if persist_trades:
        completed_count = _save_new_completed_trades(database, trader, completed_count)
    else:
        completed_count = len(trader.completed_trades)
    equity_curve.append(_portfolio_equity(trader.cash, trader.positions, last_snapshots))

    completed_trades = trader.completed_trades
    final_trades = [
        trade
        for trade in completed_trades
        if _trade_counts_for_final_performance(trade, market_completion)
    ]
    unfinished_rows = _unfinished_completed_trade_rows(completed_trades, market_completion)
    mark_to_market_rows = _open_mark_to_market_rows(trader, market_completion)
    detailed_rows = (_detailed_trades(final_trades) + unfinished_rows + mark_to_market_rows) if include_detailed else []
    net_pnls = [trade.net_pnl for trade in final_trades]
    gross_pnls = [trade.gross_pnl for trade in final_trades]
    wins = [pnl for pnl in net_pnls if pnl > 0]
    gross_wins = [pnl for pnl in gross_pnls if pnl > 0]
    closed_equity_curve = _closed_equity_curve(final_trades, starting_cash)
    skipped_unfinished = len(unfinished_rows) + len(mark_to_market_rows)
    skipped_settlement_unavailable = sum(
        1
        for trade in completed_trades
        if _market_is_completed_without_settlement(trade.market_ticker, market_completion)
    )
    return {
        "number_of_trades": len(final_trades),
        "win_rate": (len(wins) / len(net_pnls)) if net_pnls else 0.0,
        "gross_win_rate": (len(gross_wins) / len(gross_pnls)) if gross_pnls else 0.0,
        "net_win_rate": (len(wins) / len(net_pnls)) if net_pnls else 0.0,
        "average_profit": (sum(net_pnls) / len(net_pnls)) if net_pnls else 0.0,
        "total_profit_loss": sum(net_pnls),
        "max_drawdown": _max_drawdown(closed_equity_curve),
        "biggest_losing_streak": _biggest_losing_streak(net_pnls),
        "performance_by_hour_utc": _performance_by(final_trades, lambda trade: f"{trade.hour_utc:02d}:00 UTC"),
        "performance_by_hour_ny": _performance_by(final_trades, lambda trade: f"{trade.hour_ny:02d}:00 NY"),
        "performance_by_time_bucket": _performance_by(final_trades, lambda trade: trade.time_bucket),
        "performance_by_weekday_vs_weekend": _performance_by(
            final_trades,
            lambda trade: "weekend" if trade.is_weekend else "weekday",
        ),
        "performance_by_day_of_week": _performance_by(final_trades, lambda trade: trade.day_of_week),
        "performance_by_seconds_to_expiration_bucket": _performance_by(
            final_trades,
            lambda trade: _expiration_bucket(trade.seconds_to_expiration),
        ),
        "profit_by_time_to_expiration_bucket": _profit_by(
            final_trades,
            lambda trade: _expiration_bucket(trade.seconds_to_expiration),
        ),
        "best_performing_entry_reasons": _entry_reason_rankings(final_trades, reverse=True),
        "worst_performing_entry_reasons": _entry_reason_rankings(final_trades, reverse=False),
        "average_entry_edge": _average([trade.estimated_edge_at_entry for trade in final_trades]),
        "average_edge_vs_actual_profit": _edge_profit_summary(final_trades),
        "profit_before_fees": sum(gross_pnls),
        "profit_after_fees": sum(net_pnls),
        "estimated_fees": sum(trade.estimated_fees for trade in final_trades),
        "fee_sensitivity": _fee_sensitivity(final_trades, fee_sensitivity_fee_per_contract),
        "zero_fee_profit_loss": sum(gross_pnls),
        "trades_rejected_expected_net_edge_too_small": trader.skipped_expected_net_edge_too_small,
        "trades_rejected_expected_fees_killed_edge": trader.skipped_expected_fees_killed_edge,
        "trades_rejected_min_seconds_to_expiration": trader.skipped_min_seconds_to_expiration,
        "trades_rejected_max_seconds_to_expiration": trader.skipped_max_seconds_to_expiration,
        "trades_rejected_exclude_first_seconds_of_market": trader.skipped_exclude_first_seconds_of_market,
        "trades_exited_net_profitable": trader.exited_net_profitable,
        "trades_exited_by_stop_loss": trader.exited_stop_loss,
        "trades_exited_by_max_hold": trader.exited_max_hold,
        "average_gross_move_captured": _average([trade.exit_price - trade.entry_price for trade in final_trades]),
        "average_fees_as_percent_of_gross_profit": _average_fees_as_percent_of_gross_profit(final_trades),
        "average_seconds_to_expiration_at_entry": _average(
            [trade.seconds_to_expiration_at_entry for trade in final_trades]
        ),
        "average_hold_time_seconds": _average([_trade_hold_seconds(trade) for trade in final_trades]),
        "entry_time_diagnostics": _entry_time_diagnostics(final_trades),
        "hold_to_settlement_comparison": _hold_to_settlement_comparison(
            final_trades,
            snapshots_by_market,
            market_completion,
            taker_fee_rate,
        ),
        "stop_loss_diagnostics": _stop_loss_diagnostics(final_trades, min_hold_seconds),
        "trades_skipped_due_to_missing_btc_price": skipped["missing_btc_price"],
        "trades_skipped_due_to_missing_bid_ask": skipped["missing_bid_ask"],
        "trades_skipped_due_to_missing_target": skipped["missing_target"],
        "trades_skipped_due_to_missing_expiration": skipped["missing_expiration"],
        "trades_skipped_due_to_too_few_snapshots": skipped["too_few_snapshots"],
        "trades_skipped_due_to_sample_data": skipped["sample_data_disabled"],
        "trades_skipped_due_to_invalid_snapshot": skipped["invalid_snapshot"],
        "trades_skipped_due_to_already_in_position": trader.skipped_already_in_position,
        "trades_skipped_due_to_cooldown_active": trader.skipped_cooldown_active,
        "trades_skipped_due_to_max_trades_per_market": trader.skipped_max_trades_per_market,
        "trades_skipped_due_to_unfinished_market": skipped_unfinished,
        "trades_skipped_due_to_settlement_unavailable": skipped_settlement_unavailable,
        "trades_skipped_due_to_wide_spread": skipped["wide_spread"] + trader.skipped_wide_spread,
        "trades_skipped_due_to_missing_data": (
            skipped["missing_btc_price"]
            + skipped["missing_bid_ask"]
            + skipped["missing_target"]
            + skipped["missing_expiration"]
            + skipped["invalid_snapshot"]
            + trader.skipped_missing_data
        ),
        "detailed_trades": detailed_rows,
        "open_mark_to_market_trades": unfinished_rows + mark_to_market_rows,
        "ending_cash": trader.cash,
        "raw_trade_count": len(trader.trades),
    }


def run_parameter_sweep(
    database_path: Path,
    *,
    ticker: str | None = None,
    starting_cash: float = 1000.0,
    trade_quantity: float = 1.0,
    entry_edge: float = 0.03,
    exit_edge: float = 0.005,
    max_position_per_market: float = 5.0,
    max_spread: float = 0.08,
    taker_fee_rate: float = 0.07,
    min_snapshots_per_market: int = 2,
    use_sample_data: bool = False,
    cooldown_seconds: float = 30.0,
    max_trades_per_market: int = 2,
    min_expected_profit_after_fees: float = 0.01,
    min_hold_seconds: float = 10.0,
    exit_only_if_net_profitable: bool = True,
    min_seconds_to_expiration: float | None = None,
    fee_sensitivity_fee_per_contract: float = 0.01,
    top_n: int = 25,
    max_combinations: int | None = None,
    full: bool = False,
    progress: bool = True,
    csv_path: Path | None = None,
) -> dict:
    database = SnapshotDatabase(database_path)
    database.initialize()
    snapshots = [database.row_to_snapshot(row) for row in database.iter_snapshots(ticker=ticker)]
    results = []
    grid = _sweep_grid(full=full)
    total_possible = _grid_size(grid)
    total_to_run = min(total_possible, max_combinations) if max_combinations is not None else total_possible
    combinations = product(*grid)
    started_at = time.monotonic()
    best_net_pnl = None
    best_gross_pnl = None
    for index, (
        min_gross_edge,
        min_net_edge_after_fees,
        min_exit_gross_profit,
        stop_loss_net,
        max_hold_seconds,
        exclude_first_seconds,
        max_seconds_to_expiration,
    ) in enumerate(combinations, start=1):
        if index > total_to_run:
            break
        metrics = run_backtest(
            database_path,
            ticker=ticker,
            starting_cash=starting_cash,
            trade_quantity=trade_quantity,
            entry_edge=entry_edge,
            exit_edge=exit_edge,
            max_position_per_market=max_position_per_market,
            max_spread=max_spread,
            taker_fee_rate=taker_fee_rate,
            min_snapshots_per_market=min_snapshots_per_market,
            use_sample_data=use_sample_data,
            cooldown_seconds=cooldown_seconds,
            max_trades_per_market=max_trades_per_market,
            min_gross_edge=min_gross_edge,
            min_net_edge_after_fees=min_net_edge_after_fees,
            min_expected_profit_after_fees=min_expected_profit_after_fees,
            min_hold_seconds=min_hold_seconds,
            min_exit_gross_profit=min_exit_gross_profit,
            exit_only_if_net_profitable=exit_only_if_net_profitable,
            max_hold_seconds=max_hold_seconds,
            stop_loss_net=stop_loss_net,
            fee_sensitivity_fee_per_contract=fee_sensitivity_fee_per_contract,
            min_seconds_to_expiration=min_seconds_to_expiration,
            max_seconds_to_expiration=max_seconds_to_expiration,
            exclude_first_seconds_of_market=exclude_first_seconds,
            snapshots=snapshots,
            persist_trades=False,
            include_detailed=False,
        )
        row = _sweep_result_row(metrics, {
            "min_gross_edge": min_gross_edge,
            "min_net_edge_after_fees": min_net_edge_after_fees,
            "min_exit_gross_profit": min_exit_gross_profit,
            "stop_loss_net": stop_loss_net,
            "max_hold_seconds": max_hold_seconds,
            "exclude_first_seconds_of_market": exclude_first_seconds,
            "max_seconds_to_expiration": max_seconds_to_expiration,
        })
        results.append(row)
        best_net_pnl = row["net_pnl"] if best_net_pnl is None else max(best_net_pnl, row["net_pnl"])
        best_gross_pnl = row["gross_pnl"] if best_gross_pnl is None else max(best_gross_pnl, row["gross_pnl"])
        if progress and (index % SWEEP_PROGRESS_INTERVAL == 0 or index == total_to_run):
            elapsed = time.monotonic() - started_at
            print(
                "sweep progress: "
                f"{index}/{total_to_run} combos, "
                f"best net P/L={best_net_pnl:.4f}, "
                f"best gross P/L={best_gross_pnl:.4f}, "
                f"elapsed={elapsed:.1f}s",
                file=sys.stderr,
                flush=True,
            )

    ranked = sorted(
        results,
        key=lambda row: (-row["net_pnl"], row["max_drawdown"], -row["number_of_trades"]),
    )
    best_zero_fee = max(results, key=lambda row: row["zero_fee_pnl"], default=None)
    output_csv = csv_path or Path("data/sweep_results.csv")
    _write_sweep_csv(output_csv, ranked)
    return {
        "parameter_sets_tested": len(results),
        "total_possible_parameter_sets": total_possible,
        "total_parameter_sets_requested": total_to_run,
        "sweep_mode": "full" if full else "quick",
        "csv_path": str(output_csv),
        "ranking": ranked[:top_n],
        "all_results": results,
        "best_zero_fee_result": best_zero_fee,
        "top_n": top_n,
    }


def _sweep_grid(*, full: bool) -> tuple[tuple[float, ...], ...]:
    if full:
        return (
            SWEEP_MIN_GROSS_EDGE,
            SWEEP_MIN_NET_EDGE_AFTER_FEES,
            SWEEP_MIN_EXIT_GROSS_PROFIT,
            SWEEP_STOP_LOSS_NET,
            SWEEP_MAX_HOLD_SECONDS,
            SWEEP_EXCLUDE_FIRST_SECONDS,
            SWEEP_MAX_SECONDS_TO_EXPIRATION,
        )
    return (
        QUICK_SWEEP_MIN_GROSS_EDGE,
        QUICK_SWEEP_MIN_NET_EDGE_AFTER_FEES,
        QUICK_SWEEP_MIN_EXIT_GROSS_PROFIT,
        QUICK_SWEEP_STOP_LOSS_NET,
        QUICK_SWEEP_MAX_HOLD_SECONDS,
        QUICK_SWEEP_EXCLUDE_FIRST_SECONDS,
        QUICK_SWEEP_MAX_SECONDS_TO_EXPIRATION,
    )


def _grid_size(grid: tuple[tuple[float, ...], ...]) -> int:
    size = 1
    for values in grid:
        size *= len(values)
    return size


def _write_sweep_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys()) if rows else []
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        if fieldnames:
            writer.writeheader()
            writer.writerows(rows)


def _sweep_result_row(metrics: dict, params: dict[str, float]) -> dict:
    row = {
        **params,
        "number_of_trades": metrics["number_of_trades"],
        "gross_pnl": metrics["profit_before_fees"],
        "net_pnl": metrics["profit_after_fees"],
        "zero_fee_pnl": metrics["zero_fee_profit_loss"],
        "gross_win_rate": metrics["gross_win_rate"],
        "net_win_rate": metrics["net_win_rate"],
        "average_trade": metrics["average_profit"],
        "max_drawdown": metrics["max_drawdown"],
        "biggest_losing_streak": metrics["biggest_losing_streak"],
        "average_seconds_to_expiration_at_entry": metrics["average_seconds_to_expiration_at_entry"],
        "average_hold_time_seconds": metrics["average_hold_time_seconds"],
        "rejected_expected_net_edge_too_small": metrics["trades_rejected_expected_net_edge_too_small"],
        "rejected_expected_fees_killed_edge": metrics["trades_rejected_expected_fees_killed_edge"],
        "rejected_min_seconds_to_expiration": metrics["trades_rejected_min_seconds_to_expiration"],
        "rejected_max_seconds_to_expiration": metrics["trades_rejected_max_seconds_to_expiration"],
        "rejected_exclude_first_seconds_of_market": metrics["trades_rejected_exclude_first_seconds_of_market"],
        "skipped_already_in_position": metrics["trades_skipped_due_to_already_in_position"],
        "skipped_cooldown_active": metrics["trades_skipped_due_to_cooldown_active"],
        "skipped_max_trades_per_market": metrics["trades_skipped_due_to_max_trades_per_market"],
        "skipped_wide_spread": metrics["trades_skipped_due_to_wide_spread"],
        "skipped_missing_data": metrics["trades_skipped_due_to_missing_data"],
    }
    row["fee_sensitive_unusable"] = row["zero_fee_pnl"] > 0 and row["net_pnl"] <= 0
    return row


def _snapshot_skip_reason(
    snapshot: MarketSnapshot,
    market_counts: dict[str, int],
    *,
    min_snapshots_per_market: int,
    max_spread: float,
    use_sample_data: bool,
) -> str | None:
    if snapshot.is_sample_data and not use_sample_data:
        return "sample_data_disabled"
    if not snapshot.snapshot_valid:
        if snapshot.invalid_reason:
            if "btc_price" in snapshot.invalid_reason:
                return "missing_btc_price"
            if any(field in snapshot.invalid_reason for field in ("yes_bid", "yes_ask", "no_bid", "no_ask")):
                return "missing_bid_ask"
            if "target_price" in snapshot.invalid_reason:
                return "missing_target"
            if "expiration_time" in snapshot.invalid_reason:
                return "missing_expiration"
        return "invalid_snapshot"
    if market_counts[snapshot.market_ticker] < min_snapshots_per_market:
        return "too_few_snapshots"
    if snapshot.underlying_price is None:
        return "missing_btc_price"
    if snapshot.yes_bid is None or snapshot.yes_ask is None or snapshot.no_bid is None or snapshot.no_ask is None:
        return "missing_bid_ask"
    if snapshot.target_price is None:
        return "missing_target"
    if not snapshot.market_expiration_time:
        return "missing_expiration"
    yes_spread = snapshot.yes_ask - snapshot.yes_bid
    no_spread = snapshot.no_ask - snapshot.no_bid
    if yes_spread < 0 or no_spread < 0 or yes_spread > max_spread or no_spread > max_spread:
        return "wide_spread"
    return None


def _snapshots_by_market(snapshots: list[MarketSnapshot]) -> dict[str, list[MarketSnapshot]]:
    grouped: dict[str, list[MarketSnapshot]] = defaultdict(list)
    for snapshot in snapshots:
        grouped[snapshot.market_ticker].append(snapshot)
    return {
        ticker: sorted(rows, key=lambda snapshot: snapshot.timestamp_utc)
        for ticker, rows in grouped.items()
    }


def _save_new_completed_trades(database: SnapshotDatabase, trader: PaperTrader, completed_count: int) -> int:
    for trade in trader.completed_trades[completed_count:]:
        database.insert_paper_trade_log(trade)
    return len(trader.completed_trades)


def _settle_completed_open_positions(
    trader: PaperTrader,
    market_completion: dict[str, MarketCompletion],
    last_signals: dict[str, ModelSignal],
) -> None:
    for (ticker, side), position in list(trader.positions.items()):
        if position.quantity <= 0:
            continue
        completion = market_completion.get(ticker)
        if (
            not completion
            or not completion.completed
            or completion.yes_settlement_price is None
            or completion.last_snapshot is None
        ):
            continue
        settlement_price = (
            completion.yes_settlement_price
            if side == "YES"
            else 1.0 - completion.yes_settlement_price
        )
        reason = (
            "official_market_settlement"
            if completion.settlement_source == "official"
            else "inferred_market_settlement"
        )
        trader.settle(
            completion.last_snapshot,
            side,
            settlement_price,
            reason=reason,
            final_settlement_result=completion.settlement_result,
            signal=last_signals.get(ticker),
        )


def _classify_markets(snapshots: list[MarketSnapshot]) -> dict[str, MarketCompletion]:
    grouped: dict[str, list[MarketSnapshot]] = defaultdict(list)
    for snapshot in snapshots:
        grouped[snapshot.market_ticker].append(snapshot)

    classified: dict[str, MarketCompletion] = {}
    for ticker, rows in grouped.items():
        sorted_rows = sorted(rows, key=lambda item: item.timestamp_utc)
        last_snapshot = sorted_rows[-1] if sorted_rows else None
        official = _official_settlement_from_snapshots(sorted_rows)
        if official:
            result, yes_price = official
            classified[ticker] = MarketCompletion(ticker, True, result, yes_price, "official", last_snapshot)
            continue

        expiration = parse_datetime(last_snapshot.market_expiration_time if last_snapshot else None)
        last_time = parse_datetime(last_snapshot.timestamp_utc if last_snapshot else None)
        completed = bool(expiration and last_time and last_time >= expiration)
        if completed and last_snapshot:
            inferred = _infer_settlement_from_snapshot(last_snapshot)
            if inferred:
                result, yes_price = inferred
                classified[ticker] = MarketCompletion(ticker, True, result, yes_price, "inferred", last_snapshot)
                continue
        classified[ticker] = MarketCompletion(ticker, completed, None, None, None, last_snapshot)
    return classified


def _official_settlement_from_snapshots(snapshots: list[MarketSnapshot]) -> tuple[str, float] | None:
    for snapshot in reversed(snapshots):
        raw = snapshot.raw_market_json or {}
        settlement_value = raw.get("settlement_value_dollars")
        if settlement_value not in (None, ""):
            try:
                yes_price = float(settlement_value)
            except (TypeError, ValueError):
                yes_price = None
            if yes_price is not None:
                if yes_price > 1.0 and yes_price <= 100.0:
                    yes_price = yes_price / 100.0
                yes_price = max(0.0, min(1.0, yes_price))
                return ("YES" if yes_price >= 0.5 else "NO"), yes_price

        result = str(raw.get("result") or raw.get("expiration_value") or "").strip().lower()
        if result in {"yes", "y", "true", "1"}:
            return "YES", 1.0
        if result in {"no", "n", "false", "0"}:
            return "NO", 0.0
    return None


def _infer_settlement_from_snapshot(snapshot: MarketSnapshot) -> tuple[str, float] | None:
    if snapshot.underlying_price is None or snapshot.target_price is None:
        return None
    if snapshot.underlying_price >= snapshot.target_price:
        return "YES", 1.0
    return "NO", 0.0


def _trade_counts_for_final_performance(trade, market_completion: dict[str, MarketCompletion]) -> bool:
    completion = market_completion.get(trade.market_ticker)
    if not completion or not completion.completed:
        return False
    if completion.yes_settlement_price is None or completion.settlement_result is None:
        return False
    return trade.status in {"closed_settled", "closed_exited"}


def _market_is_completed_without_settlement(
    market_ticker: str,
    market_completion: dict[str, MarketCompletion],
) -> bool:
    completion = market_completion.get(market_ticker)
    return bool(completion and completion.completed and completion.settlement_result is None)


def _unfinished_completed_trade_rows(
    trades,
    market_completion: dict[str, MarketCompletion],
) -> list[dict]:
    rows = []
    for trade in trades:
        completion = market_completion.get(trade.market_ticker)
        if completion and completion.completed and completion.settlement_result is not None:
            continue
        status = "skipped_unfinished"
        rows.append(_trade_to_row(trade, status=status))
    return rows


def _open_mark_to_market_rows(
    trader: PaperTrader,
    market_completion: dict[str, MarketCompletion],
) -> list[dict]:
    rows = []
    for (ticker, side), position in trader.positions.items():
        if position.quantity <= 1e-9:
            continue
        completion = market_completion.get(ticker)
        snapshot = completion.last_snapshot if completion else None
        if not snapshot:
            continue
        bid = snapshot.yes_bid if side == "YES" else snapshot.no_bid
        bid_source = snapshot.yes_bid_source if side == "YES" else snapshot.no_bid_source
        if bid is None:
            continue
        for lot in position.lots:
            exit_fee = trader._estimate_fee(lot.quantity, bid)
            gross_pnl = (bid - lot.entry_price) * lot.quantity
            total_fees = lot.entry_fee + exit_fee
            rows.append(
                {
                    "market_ticker": ticker,
                    "side": side,
                    "entry_time": lot.entry_timestamp,
                    "exit_time": snapshot.timestamp_utc,
                    "seconds_to_expiration_at_entry": lot.seconds_to_expiration,
                    "seconds_to_expiration_at_exit": snapshot.seconds_to_expiration,
                    "entry_price": lot.entry_price,
                    "exit_price": bid,
                    "gross_pnl": gross_pnl,
                    "entry_fee": lot.entry_fee,
                    "exit_fee": exit_fee,
                    "total_fees": total_fees,
                    "net_pnl": gross_pnl - total_fees,
                    "status": "open_mark_to_market",
                    "reason_for_entry": lot.reason_for_entry,
                    "reason_for_exit": "mark_to_market_unfinished",
                    "entry_price_source": lot.entry_price_source,
                    "exit_price_source": bid_source or "unknown",
                }
            )
    return rows


def _portfolio_equity(
    cash: float,
    positions: dict[tuple[str, str], Position],
    last_snapshots: dict[str, MarketSnapshot],
) -> float:
    equity = cash
    for (ticker, side), position in positions.items():
        snapshot = last_snapshots.get(ticker)
        if not snapshot or position.quantity <= 0:
            continue
        bid = snapshot.yes_bid if side == "YES" else snapshot.no_bid
        equity += position.quantity * (bid if bid is not None else position.average_cost)
    return equity


def _max_drawdown(equity_curve: list[float]) -> float:
    peak = equity_curve[0] if equity_curve else 0.0
    max_dd = 0.0
    for equity in equity_curve:
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return max_dd


def _closed_equity_curve(trades, starting_cash: float) -> list[float]:
    equity = starting_cash
    curve = [equity]
    for trade in sorted(trades, key=lambda item: item.exit_timestamp):
        equity += trade.net_pnl
        curve.append(equity)
    return curve


def _biggest_losing_streak(pnls: list[float]) -> int:
    biggest = 0
    current = 0
    for pnl in pnls:
        if pnl < 0:
            current += 1
            biggest = max(biggest, current)
        else:
            current = 0
    return biggest


def _performance_by(trades, key_fn) -> dict[str, dict[str, float]]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for trade in trades:
        grouped[key_fn(trade)].append(trade.net_pnl)
    return {key: _performance_summary(pnls) for key, pnls in sorted(grouped.items())}


def _profit_by(trades, key_fn) -> dict[str, float]:
    grouped: dict[str, float] = defaultdict(float)
    for trade in trades:
        grouped[key_fn(trade)] += trade.net_pnl
    return dict(sorted(grouped.items()))


def _performance_summary(pnls: list[float]) -> dict[str, float]:
    wins = [pnl for pnl in pnls if pnl > 0]
    return {
        "trades": len(pnls),
        "win_rate": (len(wins) / len(pnls)) if pnls else 0.0,
        "average_profit": (sum(pnls) / len(pnls)) if pnls else 0.0,
        "total_profit_loss": sum(pnls),
    }


def _entry_reason_rankings(trades, reverse: bool) -> list[dict[str, float | str]]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for trade in trades:
        grouped[trade.reason_for_entry].append(trade.net_pnl)
    ranked = [
        {
            "reason_for_entry": reason,
            "trades": len(pnls),
            "average_net_pnl": sum(pnls) / len(pnls),
            "total_net_pnl": sum(pnls),
        }
        for reason, pnls in grouped.items()
    ]
    return sorted(ranked, key=lambda item: item["average_net_pnl"], reverse=reverse)


def _edge_profit_summary(trades) -> dict[str, float]:
    edges = [trade.estimated_edge_at_entry for trade in trades if trade.estimated_edge_at_entry is not None]
    profits = [trade.net_pnl for trade in trades]
    return {
        "average_entry_edge": _average(edges),
        "average_net_profit": _average(profits),
        "profit_per_edge_point": (sum(profits) / sum(edges)) if edges and abs(sum(edges)) > 1e-12 else 0.0,
    }


def _entry_time_diagnostics(trades) -> dict[str, dict[str, dict[str, float]]]:
    by_market_open: dict[str, list] = defaultdict(list)
    by_expiration: dict[str, list] = defaultdict(list)
    for trade in trades:
        by_market_open[_seconds_after_open_bucket(_seconds_after_market_open_for_trade(trade))].append(trade)
        by_expiration[_expiration_bucket(trade.seconds_to_expiration_at_entry)].append(trade)
    return {
        "by_seconds_after_market_open": {
            bucket: _trade_list_summary(rows)
            for bucket, rows in sorted(by_market_open.items(), key=lambda item: _entry_bucket_sort_key(item[0]))
        },
        "by_seconds_to_expiration": {
            bucket: _trade_list_summary(rows)
            for bucket, rows in sorted(by_expiration.items(), key=lambda item: _expiration_bucket_sort_key(item[0]))
        },
    }


def _trade_list_summary(trades) -> dict[str, float]:
    gross_pnls = [trade.gross_pnl for trade in trades]
    net_pnls = [trade.net_pnl for trade in trades]
    return {
        "trades": len(trades),
        "gross_pnl": sum(gross_pnls),
        "net_pnl": sum(net_pnls),
        "gross_win_rate": (len([pnl for pnl in gross_pnls if pnl > 0]) / len(gross_pnls)) if gross_pnls else 0.0,
        "net_win_rate": (len([pnl for pnl in net_pnls if pnl > 0]) / len(net_pnls)) if net_pnls else 0.0,
        "average_trade": _average(net_pnls),
        "average_seconds_to_expiration_at_entry": _average(
            [trade.seconds_to_expiration_at_entry for trade in trades]
        ),
        "average_hold_time_seconds": _average([_trade_hold_seconds(trade) for trade in trades]),
    }


def _hold_to_settlement_comparison(
    trades,
    snapshots_by_market: dict[str, list[MarketSnapshot]],
    market_completion: dict[str, MarketCompletion],
    taker_fee_rate: float,
) -> dict:
    scenarios = [
        ("current_exit_logic", None),
        ("hold_30_seconds", 30.0),
        ("hold_60_seconds", 60.0),
        ("hold_120_seconds", 120.0),
        ("hold_to_settlement", "settlement"),
    ]
    rows = []
    settlement_sources: dict[str, int] = defaultdict(int)
    for trade in trades:
        completion = market_completion.get(trade.market_ticker)
        source = completion.settlement_source if completion and completion.settlement_source else "unavailable"
        settlement_sources[source] += 1
    for name, hold_seconds in scenarios:
        outcomes = []
        for trade in trades:
            if hold_seconds is None:
                outcomes.append(
                    {
                        "gross_pnl": trade.gross_pnl,
                        "net_pnl": trade.net_pnl,
                        "exit_price": trade.exit_price,
                    }
                )
                continue
            outcome = _alternative_trade_outcome(
                trade,
                snapshots_by_market.get(trade.market_ticker, []),
                market_completion.get(trade.market_ticker),
                taker_fee_rate,
                hold_seconds,
            )
            if outcome:
                outcomes.append(outcome)
        rows.append(_alternative_summary(name, outcomes))

    current = rows[0]["net_pnl"] if rows else 0.0
    alternatives = [row for row in rows[1:] if row["trades"] > 0]
    best_alternative = max(alternatives, key=lambda row: row["net_pnl"], default=None)
    if not best_alternative:
        assessment = "not enough completed alternatives"
    elif current >= best_alternative["net_pnl"]:
        assessment = "current exit logic is helping or tied"
    else:
        delta = best_alternative["net_pnl"] - current
        assessment = f"current exit logic is hurting by {delta:.4f} vs {best_alternative['scenario']}"
    return {
        "assessment": assessment,
        "settlement_sources": dict(sorted(settlement_sources.items())),
        "scenarios": rows,
    }


def _alternative_trade_outcome(
    trade,
    snapshots: list[MarketSnapshot],
    completion: MarketCompletion | None,
    taker_fee_rate: float,
    hold_seconds,
) -> dict[str, float] | None:
    if hold_seconds == "settlement":
        if not completion or not completion.completed or completion.yes_settlement_price is None:
            return None
        exit_price = completion.yes_settlement_price if trade.side == "YES" else 1.0 - completion.yes_settlement_price
        exit_fee = 0.0
    else:
        entry_time = parse_datetime(trade.entry_timestamp)
        if not entry_time:
            return None
        target_time = entry_time + dt.timedelta(seconds=float(hold_seconds))
        snapshot = _first_snapshot_at_or_after(snapshots, target_time)
        if not snapshot:
            return None
        exit_price = snapshot.yes_bid if trade.side == "YES" else snapshot.no_bid
        if exit_price is None:
            return None
        exit_fee = _estimate_fee(taker_fee_rate, trade.quantity, exit_price)
    gross_pnl = (exit_price - trade.entry_price) * trade.quantity
    total_fees = trade.entry_fee + exit_fee
    return {
        "gross_pnl": gross_pnl,
        "net_pnl": gross_pnl - total_fees,
        "exit_price": exit_price,
    }


def _alternative_summary(name: str, outcomes: list[dict[str, float]]) -> dict[str, float | str]:
    gross_pnls = [outcome["gross_pnl"] for outcome in outcomes]
    net_pnls = [outcome["net_pnl"] for outcome in outcomes]
    return {
        "scenario": name,
        "trades": len(outcomes),
        "gross_pnl": sum(gross_pnls),
        "net_pnl": sum(net_pnls),
        "gross_win_rate": (len([pnl for pnl in gross_pnls if pnl > 0]) / len(gross_pnls)) if gross_pnls else 0.0,
        "net_win_rate": (len([pnl for pnl in net_pnls if pnl > 0]) / len(net_pnls)) if net_pnls else 0.0,
        "average_trade": _average(net_pnls),
    }


def _stop_loss_diagnostics(trades, min_hold_seconds: float) -> dict:
    stop_trades = [trade for trade in trades if trade.reason_for_exit == "stop_loss"]
    hold_times = [_trade_hold_seconds(trade) for trade in stop_trades]
    hold_times = [value for value in hold_times if value is not None]
    quick_stop_count = sum(1 for value in hold_times if value < min_hold_seconds)
    by_expiration: dict[str, list] = defaultdict(list)
    for trade in stop_trades:
        by_expiration[_expiration_bucket(trade.seconds_to_expiration_at_entry)].append(trade)
    average_hold = _average(hold_times)
    return {
        "stop_loss_trades": len(stop_trades),
        "average_time_until_stop_loss": average_hold,
        "quick_stop_loss_trades": quick_stop_count,
        "triggering_too_quickly": bool(stop_trades and average_hold < min_hold_seconds),
        "gross_pnl_before_stop_loss": sum(trade.gross_pnl for trade in stop_trades),
        "net_pnl_after_stop_loss": sum(trade.net_pnl for trade in stop_trades),
        "by_seconds_to_expiration": {
            bucket: _trade_list_summary(rows)
            for bucket, rows in sorted(by_expiration.items(), key=lambda item: _expiration_bucket_sort_key(item[0]))
        },
    }


def _fee_sensitivity(trades, user_fee_per_contract: float) -> list[dict[str, float | str]]:
    scenarios = [
        ("current_fee_model", lambda trade: trade.estimated_fees),
        ("50pct_current_fees", lambda trade: trade.estimated_fees * 0.5),
        ("25pct_current_fees", lambda trade: trade.estimated_fees * 0.25),
        ("zero_fees", lambda _trade: 0.0),
        (
            f"user_fee_per_contract_{user_fee_per_contract:.4f}",
            lambda trade: _user_defined_trade_fee(trade, user_fee_per_contract),
        ),
    ]
    rows = []
    gross_pnls = [trade.gross_pnl for trade in trades]
    gross_total = sum(gross_pnls)
    break_even_fee_per_trade = max(0.0, gross_total / len(trades)) if trades else 0.0
    gross_win_rate = (
        len([pnl for pnl in gross_pnls if pnl > 0]) / len(gross_pnls)
        if gross_pnls
        else 0.0
    )
    for name, fee_fn in scenarios:
        fees = [fee_fn(trade) for trade in trades]
        net_pnls = [trade.gross_pnl - fee for trade, fee in zip(trades, fees)]
        rows.append(
            {
                "scenario": name,
                "gross_pnl": gross_total,
                "net_pnl": sum(net_pnls),
                "gross_win_rate": gross_win_rate,
                "net_win_rate": (
                    len([pnl for pnl in net_pnls if pnl > 0]) / len(net_pnls)
                    if net_pnls
                    else 0.0
                ),
                "average_trade": _average(net_pnls),
                "break_even_fee_per_trade": break_even_fee_per_trade,
            }
        )
    return rows


def _user_defined_trade_fee(trade, fee_per_contract: float) -> float:
    fee_legs = 1 if trade.held_to_settlement else 2
    return fee_per_contract * trade.quantity * fee_legs


def _average_fees_as_percent_of_gross_profit(trades) -> float:
    percentages = [
        (trade.estimated_fees / trade.gross_pnl) * 100.0
        for trade in trades
        if trade.gross_pnl > 0
    ]
    return _average(percentages)


def _detailed_trades(trades) -> list[dict]:
    return [_trade_to_row(trade, status=trade.status) for trade in trades]


def _trade_to_row(trade, status: str) -> dict:
    return {
        "market_ticker": trade.market_ticker,
        "side": trade.side,
        "entry_time": trade.entry_timestamp,
        "exit_time": trade.exit_timestamp,
        "seconds_to_expiration_at_entry": trade.seconds_to_expiration_at_entry,
        "seconds_to_expiration_at_exit": trade.seconds_to_expiration_at_exit,
        "entry_price": trade.entry_price,
        "exit_price": trade.exit_price,
        "gross_pnl": trade.gross_pnl,
        "entry_fee": trade.entry_fee,
        "exit_fee": trade.exit_fee,
        "total_fees": trade.estimated_fees,
        "net_pnl": trade.net_pnl,
        "status": status,
        "reason_for_entry": trade.reason_for_entry,
        "reason_for_exit": trade.reason_for_exit,
        "entry_price_source": trade.entry_price_source,
        "exit_price_source": trade.exit_price_source,
    }


def _average(values) -> float:
    clean_values = [value for value in values if value is not None]
    return sum(clean_values) / len(clean_values) if clean_values else 0.0


def _trade_hold_seconds(trade) -> float | None:
    entry = parse_datetime(trade.entry_timestamp)
    exit_time = parse_datetime(trade.exit_timestamp)
    if not entry or not exit_time:
        return None
    return (exit_time - entry).total_seconds()


def _seconds_after_market_open_for_trade(trade) -> float | None:
    start = parse_datetime(trade.market_start_time)
    entry = parse_datetime(trade.entry_timestamp)
    if not start or not entry:
        return None
    return (entry - start).total_seconds()


def _seconds_after_open_bucket(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 60:
        return "first 0-60s of market"
    if seconds < 180:
        return "60-180s after open"
    if seconds < 300:
        return "180-300s after open"
    return "300+s after open"


def _entry_bucket_sort_key(bucket: str) -> int:
    order = {
        "first 0-60s of market": 0,
        "60-180s after open": 1,
        "180-300s after open": 2,
        "300+s after open": 3,
        "unknown": 4,
    }
    return order.get(bucket, 99)


def _expiration_bucket_sort_key(bucket: str) -> int:
    order = {
        "10m+": 0,
        "5-10m": 1,
        "3-5m": 2,
        "1-3m": 3,
        "0-1m": 4,
        "unknown": 5,
    }
    return order.get(bucket, 99)


def _first_snapshot_at_or_after(
    snapshots: list[MarketSnapshot],
    target_time: dt.datetime,
) -> MarketSnapshot | None:
    for snapshot in snapshots:
        timestamp = parse_datetime(snapshot.timestamp_utc)
        if timestamp and timestamp >= target_time:
            return snapshot
    return None


def _estimate_fee(taker_fee_rate: float, quantity: float, price: float) -> float:
    raw_fee = taker_fee_rate * quantity * price * (1.0 - price)
    if raw_fee <= 0:
        return 0.0
    return math.ceil(raw_fee * 100.0) / 100.0


def _expiration_bucket(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds <= 60:
        return "0-1m"
    if seconds <= 180:
        return "1-3m"
    if seconds <= 300:
        return "3-5m"
    if seconds <= 600:
        return "5-10m"
    return "10m+"


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest the Kalshi BTC 15-minute paper strategy.")
    parser.add_argument("--db", type=Path, default=None, help="SQLite database path")
    parser.add_argument("--ticker", default=None, help="Optional market ticker filter")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    args = parser.parse_args()

    settings = load_settings()
    metrics = run_backtest(
        args.db or settings.database_path,
        ticker=args.ticker,
        starting_cash=settings.paper_starting_cash,
        trade_quantity=settings.paper_trade_quantity,
        entry_edge=settings.paper_entry_edge,
        exit_edge=settings.paper_exit_edge,
        max_position_per_market=settings.paper_max_position_per_market,
        max_spread=settings.paper_max_spread,
        taker_fee_rate=settings.paper_taker_fee_rate,
        min_snapshots_per_market=settings.backtest_min_snapshots_per_market,
        use_sample_data=settings.use_sample_data,
        cooldown_seconds=settings.backtest_cooldown_seconds,
        max_trades_per_market=settings.backtest_max_trades_per_market,
        min_gross_edge=settings.min_gross_edge,
        min_net_edge_after_fees=settings.min_net_edge_after_fees,
        min_expected_profit_after_fees=settings.min_expected_profit_after_fees,
        min_hold_seconds=settings.min_hold_seconds,
        min_exit_gross_profit=settings.min_exit_gross_profit,
        exit_only_if_net_profitable=settings.exit_only_if_net_profitable,
        max_hold_seconds=settings.max_hold_seconds,
        stop_loss_net=settings.stop_loss_net,
        fee_sensitivity_fee_per_contract=settings.fee_sensitivity_fee_per_contract,
    )
    if args.json:
        print(json.dumps(metrics, indent=2, sort_keys=True))
    else:
        print(format_metrics(metrics))


def format_metrics(metrics: dict) -> str:
    return (
        "CLOSED COMPLETED MARKETS ONLY\n"
        f"Number of trades: {metrics['number_of_trades']}\n"
        f"Gross win rate: {metrics['gross_win_rate']:.2%}\n"
        f"Net win rate: {metrics['net_win_rate']:.2%}\n"
        f"Average profit: {metrics['average_profit']:.4f}\n"
        f"Total profit/loss: {metrics['total_profit_loss']:.4f}\n"
        f"Profit before fees: {metrics['profit_before_fees']:.4f}\n"
        f"Profit after fees: {metrics['profit_after_fees']:.4f}\n"
        f"Estimated fees: {metrics['estimated_fees']:.4f}\n"
        f"Max drawdown: {metrics['max_drawdown']:.4f}\n"
        f"Biggest losing streak: {metrics['biggest_losing_streak']}\n"
        "\nOPEN / MARK-TO-MARKET\n"
        f"{_format_detailed_trades(metrics['open_mark_to_market_trades'])}\n"
        "\nSKIPPED / EXCLUDED COUNTS\n"
        f"Trades skipped due to wide spread: {metrics['trades_skipped_due_to_wide_spread']}\n"
        f"Trades skipped due to missing data: {metrics['trades_skipped_due_to_missing_data']}\n"
        f"  missing BTC price: {metrics['trades_skipped_due_to_missing_btc_price']}\n"
        f"  missing bid/ask: {metrics['trades_skipped_due_to_missing_bid_ask']}\n"
        f"  missing target: {metrics['trades_skipped_due_to_missing_target']}\n"
        f"  missing expiration: {metrics['trades_skipped_due_to_missing_expiration']}\n"
        f"  too few snapshots: {metrics['trades_skipped_due_to_too_few_snapshots']}\n"
        f"  sample data disabled: {metrics['trades_skipped_due_to_sample_data']}\n"
        f"Trades skipped because already in position: {metrics['trades_skipped_due_to_already_in_position']}\n"
        f"Trades skipped because cooldown active: {metrics['trades_skipped_due_to_cooldown_active']}\n"
        f"Trades skipped because max trades per market reached: {metrics['trades_skipped_due_to_max_trades_per_market']}\n"
        f"Trades skipped because market unfinished: {metrics['trades_skipped_due_to_unfinished_market']}\n"
        f"Trades skipped because settlement unavailable: {metrics['trades_skipped_due_to_settlement_unavailable']}\n"
        f"Trades rejected because expected net edge was too small: {metrics['trades_rejected_expected_net_edge_too_small']}\n"
        f"Trades rejected because expected fees killed the edge: {metrics['trades_rejected_expected_fees_killed_edge']}\n"
        f"Trades rejected because too close to expiration: {metrics['trades_rejected_min_seconds_to_expiration']}\n"
        f"Trades rejected because too far from expiration: {metrics['trades_rejected_max_seconds_to_expiration']}\n"
        f"Trades rejected because inside excluded market-open window: {metrics['trades_rejected_exclude_first_seconds_of_market']}\n"
        f"Trades exited net profitable: {metrics['trades_exited_net_profitable']}\n"
        f"Trades exited by stop-loss: {metrics['trades_exited_by_stop_loss']}\n"
        f"Trades exited by max hold: {metrics['trades_exited_by_max_hold']}\n"
        "\nFEE SENSITIVITY\n"
        f"{_format_fee_sensitivity(metrics['fee_sensitivity'])}\n"
        "\nANALYSIS FOR CLOSED COMPLETED MARKETS\n"
        f"Average entry edge: {metrics['average_entry_edge']:.4f}\n"
        f"Average gross move captured: {metrics['average_gross_move_captured']:.4f}\n"
        f"Average fees as percent of gross profit: {metrics['average_fees_as_percent_of_gross_profit']:.2f}%\n"
        "Best performing entry reasons:\n"
        f"{_format_entry_reasons(metrics['best_performing_entry_reasons'])}\n"
        "Worst performing entry reasons:\n"
        f"{_format_entry_reasons(metrics['worst_performing_entry_reasons'])}\n"
        "Performance by NY hour:\n"
        f"{_format_performance(metrics['performance_by_hour_ny'])}\n"
        "Performance by UTC hour:\n"
        f"{_format_performance(metrics['performance_by_hour_utc'])}\n"
        "Performance by time bucket:\n"
        f"{_format_performance(metrics['performance_by_time_bucket'])}\n"
        "Performance by weekday vs weekend:\n"
        f"{_format_performance(metrics['performance_by_weekday_vs_weekend'])}\n"
        "Performance by day of week:\n"
        f"{_format_performance(metrics['performance_by_day_of_week'])}\n"
        "Performance by seconds-to-expiration bucket:\n"
        f"{_format_performance(metrics['performance_by_seconds_to_expiration_bucket'])}\n"
        "\nENTRY-TIME DIAGNOSTICS\n"
        "By seconds after market open:\n"
        f"{_format_trade_summary_mapping(metrics['entry_time_diagnostics']['by_seconds_after_market_open'])}\n"
        "By seconds-to-expiration bucket:\n"
        f"{_format_trade_summary_mapping(metrics['entry_time_diagnostics']['by_seconds_to_expiration'])}\n"
        "\nHOLD-TO-SETTLEMENT COMPARISON\n"
        f"Assessment: {metrics['hold_to_settlement_comparison']['assessment']}\n"
        f"Settlement sources: {_format_simple_counts(metrics['hold_to_settlement_comparison']['settlement_sources'])}\n"
        f"{_format_alternative_scenarios(metrics['hold_to_settlement_comparison']['scenarios'])}\n"
        "\nSTOP-LOSS DIAGNOSTICS\n"
        f"{_format_stop_loss_diagnostics(metrics['stop_loss_diagnostics'])}\n"
        "\nDETAILED TRADES\n"
        f"{_format_detailed_trades(metrics['detailed_trades'])}"
    )


def format_sweep_results(report: dict) -> str:
    return (
        "PARAMETER SWEEP RESULTS\n"
        f"Mode: {report['sweep_mode']}\n"
        f"Parameter sets tested: {report['parameter_sets_tested']} / {report['total_parameter_sets_requested']} requested "
        f"({report['total_possible_parameter_sets']} possible in this mode)\n"
        f"CSV saved to: {report['csv_path']}\n"
        f"Showing top {report['top_n']} ranked by net P/L, then max drawdown, then trade count.\n"
        f"{_format_sweep_rows(report['ranking'])}\n"
        "\nBest zero-fee result:\n"
        f"{_format_sweep_rows([report['best_zero_fee_result']] if report['best_zero_fee_result'] else [])}"
    )


def _format_performance(performance: dict[str, dict[str, float]]) -> str:
    if not performance:
        return "  none: trades=0 win_rate=0.00% avg=0.0000 pnl=0.0000"
    return "\n".join(
        "  "
        f"{key}: trades={values['trades']} "
        f"win_rate={values['win_rate']:.2%} "
        f"avg={values['average_profit']:.4f} "
        f"pnl={values['total_profit_loss']:.4f}"
        for key, values in performance.items()
    )


def _format_sweep_rows(rows: list[dict]) -> str:
    if not rows:
        return "  none"
    header = (
        "  net_pnl | zero_fee | gross_pnl | trades | gross_win | net_win | avg_trade | max_dd | "
        "loss_streak | avg_sec_exp | avg_hold | min_gross | min_net | min_exit | stop | max_hold | "
        "exclude_open | max_sec_exp | rejects(edge/fees/min_exp/max_exp/open)"
    )
    lines = [header]
    for row in rows:
        label = " fee-sensitive/unusable" if row.get("fee_sensitive_unusable") else ""
        lines.append(
            "  "
            f"{row['net_pnl']:.4f} | {row['zero_fee_pnl']:.4f} | {row['gross_pnl']:.4f} | "
            f"{row['number_of_trades']} | {row['gross_win_rate']:.2%} | {row['net_win_rate']:.2%} | "
            f"{row['average_trade']:.4f} | {row['max_drawdown']:.4f} | {row['biggest_losing_streak']} | "
            f"{row['average_seconds_to_expiration_at_entry']:.1f} | {row['average_hold_time_seconds']:.1f} | "
            f"{row['min_gross_edge']:.2f} | {row['min_net_edge_after_fees']:.2f} | "
            f"{row['min_exit_gross_profit']:.2f} | {row['stop_loss_net']:.2f} | "
            f"{row['max_hold_seconds']:.0f} | {row['exclude_first_seconds_of_market']:.0f} | "
            f"{row['max_seconds_to_expiration']:.0f} | "
            f"{row['rejected_expected_net_edge_too_small']}/"
            f"{row['rejected_expected_fees_killed_edge']}/"
            f"{row['rejected_min_seconds_to_expiration']}/"
            f"{row['rejected_max_seconds_to_expiration']}/"
            f"{row['rejected_exclude_first_seconds_of_market']}"
            f"{label}"
        )
    return "\n".join(lines)


def _format_trade_summary_mapping(mapping: dict[str, dict[str, float]]) -> str:
    if not mapping:
        return "  none"
    lines = []
    for bucket, values in mapping.items():
        lines.append(
            "  "
            f"{bucket}: trades={values['trades']} gross_pnl={values['gross_pnl']:.4f} "
            f"net_pnl={values['net_pnl']:.4f} gross_win={values['gross_win_rate']:.2%} "
            f"net_win={values['net_win_rate']:.2%} avg_trade={values['average_trade']:.4f} "
            f"avg_sec_exp={values['average_seconds_to_expiration_at_entry']:.1f} "
            f"avg_hold={values['average_hold_time_seconds']:.1f}"
        )
    return "\n".join(lines)


def _format_alternative_scenarios(rows: list[dict[str, float | str]]) -> str:
    if not rows:
        return "  none"
    lines = ["  scenario | trades | gross_pnl | net_pnl | gross_win | net_win | average_trade"]
    for row in rows:
        lines.append(
            "  "
            f"{row['scenario']} | {row['trades']} | {row['gross_pnl']:.4f} | {row['net_pnl']:.4f} | "
            f"{row['gross_win_rate']:.2%} | {row['net_win_rate']:.2%} | {row['average_trade']:.4f}"
        )
    return "\n".join(lines)


def _format_simple_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{key}={value}" for key, value in counts.items())


def _format_stop_loss_diagnostics(values: dict) -> str:
    return (
        f"Stop-loss trades: {values['stop_loss_trades']}\n"
        f"Average time until stop-loss: {values['average_time_until_stop_loss']:.1f}s\n"
        f"Quick stop-loss trades: {values['quick_stop_loss_trades']}\n"
        f"Triggering too quickly: {values['triggering_too_quickly']}\n"
        f"Gross P/L before stop-loss: {values['gross_pnl_before_stop_loss']:.4f}\n"
        f"Net P/L after stop-loss: {values['net_pnl_after_stop_loss']:.4f}\n"
        "Stop-loss trades by seconds-to-expiration bucket:\n"
        f"{_format_trade_summary_mapping(values['by_seconds_to_expiration'])}"
    )


def _format_entry_reasons(rows: list[dict[str, float | str]]) -> str:
    if not rows:
        return "  none: trades=0 avg_net_pnl=0.0000 total_net_pnl=0.0000"
    return "\n".join(
        "  "
        f"{row['reason_for_entry']}: trades={row['trades']} "
        f"avg_net_pnl={row['average_net_pnl']:.4f} "
        f"total_net_pnl={row['total_net_pnl']:.4f}"
        for row in rows[:10]
    )


def _format_fee_sensitivity(rows: list[dict[str, float | str]]) -> str:
    if not rows:
        return "  none"
    lines = [
        "  scenario | gross_pnl | net_pnl | gross_win_rate | net_win_rate | average_trade | break_even_fee_per_trade"
    ]
    for row in rows:
        lines.append(
            "  "
            f"{row['scenario']} | "
            f"{row['gross_pnl']:.4f} | {row['net_pnl']:.4f} | "
            f"{row['gross_win_rate']:.2%} | {row['net_win_rate']:.2%} | "
            f"{row['average_trade']:.4f} | {row['break_even_fee_per_trade']:.4f}"
        )
    return "\n".join(lines)


def _format_detailed_trades(rows: list[dict]) -> str:
    if not rows:
        return "  none"
    lines = [
        "  market_ticker | side | entry_time | exit_time | sec_exp_entry | sec_exp_exit | entry_price | exit_price | gross_pnl | entry_fee | exit_fee | total_fees | net_pnl | status | reason_for_entry | reason_for_exit"
    ]
    for row in rows:
        lines.append(
            "  "
            f"{row['market_ticker']} | {row['side']} | "
            f"{row['entry_time']} | {row['exit_time']} | "
            f"{_fmt_optional(row['seconds_to_expiration_at_entry'])} | "
            f"{_fmt_optional(row['seconds_to_expiration_at_exit'])} | "
            f"{row['entry_price']:.4f} | {row['exit_price']:.4f} | "
            f"{row['gross_pnl']:.4f} | {row['entry_fee']:.4f} | {row['exit_fee']:.4f} | "
            f"{row['total_fees']:.4f} | {row['net_pnl']:.4f} | "
            f"{row['status']} | {row['reason_for_entry']} | {row['reason_for_exit']}"
        )
    return "\n".join(lines)


def _fmt_optional(value) -> str:
    if value is None:
        return "n/a"
    return f"{value:.1f}" if isinstance(value, float) else str(value)


if __name__ == "__main__":
    main()
