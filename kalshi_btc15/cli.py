from __future__ import annotations

import argparse
import logging
import json
from pathlib import Path
from dataclasses import replace

from .backtest import format_metrics, format_sweep_results, run_backtest, run_parameter_sweep
from .config import load_settings
from .database import SnapshotDatabase


def main() -> None:
    parser = argparse.ArgumentParser(prog="kalshi-btc15")
    parser.add_argument("--env-file", default=None, help="Path to .env file")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Create or migrate the SQLite schema")
    subparsers.add_parser("reset-db", help="Delete and recreate the SQLite database")

    collect_parser = subparsers.add_parser("collect", help="Collect one-second BTC 15-minute market snapshots")
    collect_parser.add_argument("--once", action="store_true", help="Collect one snapshot batch and exit")
    collect_parser.add_argument("--duration", type=float, default=None, help="Run duration in seconds")
    collect_parser.add_argument("--duration-minutes", type=float, default=None, help="Run duration in minutes")
    collect_parser.add_argument("--sample-data", action="store_true", help="Use built-in fake sample data")

    backtest_parser = subparsers.add_parser("backtest", help="Run the paper strategy over recorded snapshots")
    backtest_parser.add_argument("--db", type=Path, default=None, help="SQLite database path")
    backtest_parser.add_argument("--ticker", default=None, help="Optional market ticker filter")
    backtest_parser.add_argument("--json", action="store_true", help="Print JSON metrics")
    backtest_parser.add_argument("--fee-per-contract", type=float, default=None, help="User-defined fee per contract for fee sensitivity")
    backtest_parser.add_argument("--min-gross-edge", type=float, default=None)
    backtest_parser.add_argument("--min-net-edge-after-fees", type=float, default=None)
    backtest_parser.add_argument("--min-expected-profit-after-fees", type=float, default=None)
    backtest_parser.add_argument("--min-hold-seconds", type=float, default=None)
    backtest_parser.add_argument("--min-exit-gross-profit", type=float, default=None)
    backtest_parser.add_argument("--max-hold-seconds", type=float, default=None)
    backtest_parser.add_argument("--stop-loss-net", type=float, default=None)
    backtest_parser.add_argument("--max-trades-per-market", type=int, default=None)
    backtest_parser.add_argument("--cooldown-seconds", type=float, default=None)
    backtest_parser.add_argument("--min-seconds-to-expiration", type=float, default=None)
    backtest_parser.add_argument("--max-seconds-to-expiration", type=float, default=None)
    backtest_parser.add_argument("--exclude-first-seconds-of-market", type=float, default=0.0)

    sweep_parser = subparsers.add_parser("sweep", help="Run a parameter sweep over saved snapshots")
    sweep_parser.add_argument("--db", type=Path, default=None, help="SQLite database path")
    sweep_parser.add_argument("--ticker", default=None, help="Optional market ticker filter")
    sweep_parser.add_argument("--json", action="store_true", help="Print JSON sweep output")
    sweep_parser.add_argument("--top", type=int, default=25, help="Number of ranked parameter sets to print")
    sweep_mode_group = sweep_parser.add_mutually_exclusive_group()
    sweep_mode_group.add_argument("--quick", action="store_true", help="Run the smaller quick sweep grid (default)")
    sweep_mode_group.add_argument("--full", action="store_true", help="Run the large full sweep grid")
    sweep_parser.add_argument(
        "--max-combos",
        "--max-combinations",
        dest="max_combinations",
        type=int,
        default=None,
        help="Optional cap on tested parameter combinations",
    )
    sweep_parser.add_argument("--fee-per-contract", type=float, default=None, help="User-defined fee per contract for fee sensitivity")
    sweep_parser.add_argument("--min-seconds-to-expiration", type=float, default=None)

    quality_parser = subparsers.add_parser("data-quality", help="Audit saved snapshot data quality")
    quality_parser.add_argument("--db", type=Path, default=None, help="SQLite database path")

    args = parser.parse_args()
    settings = load_settings(args.env_file)
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )

    if args.command == "init-db":
        SnapshotDatabase(settings.database_path).initialize()
        print(f"initialized {settings.database_path}")
        return

    if args.command == "reset-db":
        SnapshotDatabase(settings.database_path).reset()
        print(f"reset {settings.database_path}")
        return

    if args.command == "collect":
        from .collector import KalshiBtc15Collector

        if args.sample_data:
            settings = replace(settings, use_sample_data=True)
        collector = KalshiBtc15Collector(settings)
        if args.once:
            ids = collector.collect_once()
            print(f"saved {len(ids)} snapshot(s)")
        else:
            duration_seconds = args.duration
            if args.duration_minutes is not None:
                duration_seconds = args.duration_minutes * 60
            collector.run(duration_seconds=duration_seconds)
        return

    if args.command == "backtest":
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
            cooldown_seconds=_value_or(args.cooldown_seconds, settings.backtest_cooldown_seconds),
            max_trades_per_market=_value_or(args.max_trades_per_market, settings.backtest_max_trades_per_market),
            min_gross_edge=_value_or(args.min_gross_edge, settings.min_gross_edge),
            min_net_edge_after_fees=_value_or(args.min_net_edge_after_fees, settings.min_net_edge_after_fees),
            min_expected_profit_after_fees=_value_or(
                args.min_expected_profit_after_fees,
                settings.min_expected_profit_after_fees,
            ),
            min_hold_seconds=_value_or(args.min_hold_seconds, settings.min_hold_seconds),
            min_exit_gross_profit=_value_or(args.min_exit_gross_profit, settings.min_exit_gross_profit),
            exit_only_if_net_profitable=settings.exit_only_if_net_profitable,
            max_hold_seconds=_value_or(args.max_hold_seconds, settings.max_hold_seconds),
            stop_loss_net=_value_or(args.stop_loss_net, settings.stop_loss_net),
            fee_sensitivity_fee_per_contract=_value_or(
                args.fee_per_contract,
                settings.fee_sensitivity_fee_per_contract,
            ),
            min_seconds_to_expiration=args.min_seconds_to_expiration,
            max_seconds_to_expiration=args.max_seconds_to_expiration,
            exclude_first_seconds_of_market=args.exclude_first_seconds_of_market,
        )
        print(json.dumps(metrics, indent=2, sort_keys=True) if args.json else format_metrics(metrics))
        return

    if args.command == "sweep":
        report = run_parameter_sweep(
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
            min_expected_profit_after_fees=settings.min_expected_profit_after_fees,
            min_hold_seconds=settings.min_hold_seconds,
            exit_only_if_net_profitable=settings.exit_only_if_net_profitable,
            min_seconds_to_expiration=args.min_seconds_to_expiration,
            fee_sensitivity_fee_per_contract=_value_or(
                args.fee_per_contract,
                settings.fee_sensitivity_fee_per_contract,
            ),
            top_n=args.top,
            max_combinations=args.max_combinations,
            full=args.full,
        )
        print(json.dumps(report, indent=2, sort_keys=True) if args.json else format_sweep_results(report))
        return

    if args.command == "data-quality":
        from .data_quality_report import format_data_quality_report, run_data_quality_report

        report = run_data_quality_report(args.db or settings.database_path)
        print(format_data_quality_report(report))
        return

    parser.error("unknown command")


def _value_or(value, default):
    return default if value is None else value


if __name__ == "__main__":
    main()
