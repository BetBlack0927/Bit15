from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
from collections import defaultdict
from pathlib import Path
from statistics import mean

from .config import load_settings
from .time_features import parse_datetime


PRICE_COLUMNS = ("yes_bid", "yes_ask", "no_bid", "no_ask")
ASK_SUM_TOLERANCE = 0.08
BTC_STALE_SECONDS = 10.0
MAX_REASONABLE_MARKET_SECONDS = 16 * 60
SESSION_BREAK_SECONDS = 5.0


def run_data_quality_report(database_path: Path) -> dict:
    if not database_path.exists():
        return {
            "database_path": str(database_path),
            "error": "database file does not exist",
            "summary": "BAD: data is not usable yet",
            "issues": ["database file does not exist"],
        }

    with sqlite3.connect(database_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM market_snapshots ORDER BY timestamp_utc, timestamp, id").fetchall()

    if not rows:
        return {
            "database_path": str(database_path),
            "total_snapshots": 0,
            "unique_markets_tracked": 0,
            "summary": "BAD: data is not usable yet",
            "issues": ["no snapshots saved"],
        }

    by_market: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        by_market[row["market_ticker"]].append(row)

    gap_stats = _session_gap_stats(by_market)
    gaps = gap_stats["gaps_larger_than_5_seconds"]
    avg_spread, max_spread = _spread_stats(by_market)
    suspicious_prices = _suspicious_prices(rows)
    wrong_expirations = _wrong_expirations(by_market)
    target_never_loaded = sorted(
        ticker for ticker, market_rows in by_market.items() if all(_missing(row["target_price"]) for row in market_rows)
    )
    btc_stopped = _btc_stopped_updating(by_market)
    issues = _issues(rows, gaps, suspicious_prices, wrong_expirations, target_never_loaded)

    return {
        "database_path": str(database_path),
        "total_snapshots_saved": len(rows),
        "unique_markets_tracked": len(by_market),
        "sample_snapshot_count": sum(1 for row in rows if _is_sample_row(row)),
        "invalid_snapshot_count": sum(1 for row in rows if not _is_valid_row(row)),
        "invalid_snapshot_reasons": _invalid_reasons(rows),
        "btc_price_source_counts": _source_counts(rows),
        "quote_source_counts": _quote_source_counts(rows),
        "snapshot_count_per_market": {ticker: len(market_rows) for ticker, market_rows in sorted(by_market.items())},
        "missing_btc_price_count": _missing_count(rows, "underlying_price"),
        "missing_yes_bid_ask_count": _missing_pair_count(rows, "yes_bid", "yes_ask"),
        "missing_no_bid_ask_count": _missing_pair_count(rows, "no_bid", "no_ask"),
        "missing_target_price_count": _missing_count(rows, "target_price"),
        "missing_expiration_time_count": _missing_count(rows, "market_expiration_time", fallback="expiration_time"),
        "average_seconds_between_snapshots": gap_stats["overall_average_in_session_gap"],
        "average_gap_per_market": gap_stats["average_gap_per_market"],
        "average_gap_per_collection_session": gap_stats["average_gap_per_collection_session"],
        "gaps_larger_than_5_seconds": gaps,
        "average_spread_per_market": avg_spread,
        "maximum_spread_per_market": max_spread,
        "markets_with_suspicious_prices": suspicious_prices,
        "markets_where_expiration_time_looks_wrong": wrong_expirations,
        "markets_where_target_price_never_loaded": target_never_loaded,
        "markets_where_btc_price_stopped_updating": btc_stopped,
        "first_timestamp": _timestamp(rows[0]),
        "last_timestamp": _timestamp(rows[-1]),
        "summary": _summary(issues),
        "issues": issues,
    }


def format_data_quality_report(report: dict) -> str:
    if "error" in report:
        return f"Database: {report['database_path']}\nSummary: {report['summary']}\nIssue: {report['error']}"

    return "\n".join(
        [
            f"Database: {report['database_path']}",
            f"Total snapshots saved: {report['total_snapshots_saved']}",
            f"Unique markets tracked: {report['unique_markets_tracked']}",
            f"Sample snapshot count: {report['sample_snapshot_count']}",
            f"Invalid snapshot count: {report['invalid_snapshot_count']}",
            "Invalid snapshot reasons:",
            _format_mapping(report["invalid_snapshot_reasons"], value_format="{value}"),
            "BTC price source counts:",
            _format_mapping(report["btc_price_source_counts"], value_format="{value}"),
            "Quote source counts:",
            _format_nested_mapping(report["quote_source_counts"]),
            "Snapshot count per market:",
            _format_mapping(report["snapshot_count_per_market"], value_format="{value}"),
            f"Missing BTC price count: {report['missing_btc_price_count']}",
            f"Missing YES bid/ask count: {report['missing_yes_bid_ask_count']}",
            f"Missing NO bid/ask count: {report['missing_no_bid_ask_count']}",
            f"Missing target price count: {report['missing_target_price_count']}",
            f"Missing expiration time count: {report['missing_expiration_time_count']}",
            f"Average seconds between snapshots: {_format_float(report['average_seconds_between_snapshots'])}",
            "Average gap per market:",
            _format_mapping(report["average_gap_per_market"]),
            "Average gap per collection session:",
            _format_sessions(report["average_gap_per_collection_session"]),
            "Gaps larger than 5 seconds:",
            _format_gaps(report["gaps_larger_than_5_seconds"]),
            "Average spread per market:",
            _format_mapping(report["average_spread_per_market"]),
            "Maximum spread per market:",
            _format_mapping(report["maximum_spread_per_market"]),
            "Markets with suspicious prices:",
            _format_suspicious(report["markets_with_suspicious_prices"]),
            "Markets where expiration time looks wrong:",
            _format_list(report["markets_where_expiration_time_looks_wrong"]),
            "Markets where target price never loaded:",
            _format_list(report["markets_where_target_price_never_loaded"]),
            "Markets where BTC price stopped updating:",
            _format_list(report["markets_where_btc_price_stopped_updating"]),
            f"First timestamp: {report['first_timestamp']}",
            f"Last timestamp: {report['last_timestamp']}",
            "Issues:",
            _format_list(report["issues"]),
            f"Summary: {report['summary']}",
        ]
    )


def _missing(value) -> bool:
    return value is None or value == ""


def _is_sample_row(row: sqlite3.Row) -> bool:
    if "is_sample_data" in row.keys() and row["is_sample_data"] is not None:
        return bool(row["is_sample_data"])
    return str(row["market_ticker"]).startswith("KXBTC15M-SAMPLE")


def _is_valid_row(row: sqlite3.Row) -> bool:
    if "snapshot_valid" not in row.keys() or row["snapshot_valid"] is None:
        return True
    return bool(row["snapshot_valid"])


def _invalid_reasons(rows: list[sqlite3.Row]) -> dict[str, int]:
    reasons: dict[str, int] = defaultdict(int)
    for row in rows:
        if _is_valid_row(row):
            continue
        reason = row["invalid_reason"] or "unknown"
        reasons[reason] += 1
    return dict(sorted(reasons.items()))


def _source_counts(rows: list[sqlite3.Row]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        source = row["btc_price_source"] if "btc_price_source" in row.keys() and row["btc_price_source"] else "unknown"
        counts[source] += 1
    return dict(sorted(counts.items()))


def _quote_source_counts(rows: list[sqlite3.Row]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for field in ("yes_bid", "yes_ask", "no_bid", "no_ask"):
        source_column = f"{field}_source"
        field_counts: dict[str, int] = defaultdict(int)
        for row in rows:
            if source_column in row.keys() and row[source_column]:
                field_counts[row[source_column]] += 1
            elif not _missing(row[field]):
                field_counts["unknown"] += 1
        counts[field] = dict(sorted(field_counts.items()))
    return counts


def _missing_count(rows: list[sqlite3.Row], column: str, fallback: str | None = None) -> int:
    count = 0
    for row in rows:
        if _missing(row[column]) and (fallback is None or _missing(row[fallback])):
            count += 1
    return count


def _missing_pair_count(rows: list[sqlite3.Row], bid_column: str, ask_column: str) -> int:
    return sum(1 for row in rows if _missing(row[bid_column]) or _missing(row[ask_column]))


def _timestamp(row: sqlite3.Row) -> str | None:
    return row["timestamp_utc"] or row["timestamp"]


def _parsed_timestamp(row: sqlite3.Row) -> dt.datetime | None:
    return parse_datetime(_timestamp(row))


def _average_snapshot_spacing(rows: list[sqlite3.Row]) -> float | None:
    timestamps = [_parsed_timestamp(row) for row in rows]
    timestamps = [timestamp for timestamp in timestamps if timestamp is not None]
    if len(timestamps) < 2:
        return None
    deltas = [(b - a).total_seconds() for a, b in zip(timestamps, timestamps[1:]) if b >= a]
    return mean(deltas) if deltas else None


def _session_gap_stats(by_market: dict[str, list[sqlite3.Row]]) -> dict:
    all_in_session_deltas: list[float] = []
    average_gap_per_market: dict[str, float] = {}
    sessions: list[dict] = []
    gaps: list[dict] = []

    for ticker, rows in sorted(by_market.items()):
        timestamp_rows = [(row, _parsed_timestamp(row)) for row in rows]
        timestamp_rows = [(row, timestamp) for row, timestamp in timestamp_rows if timestamp is not None]
        if len(timestamp_rows) < 2:
            continue

        market_deltas: list[float] = []
        session_deltas: list[float] = []
        session_start = timestamp_rows[0][1]
        session_start_id = timestamp_rows[0][0]["id"]
        session_number = 1
        previous_row, previous_time = timestamp_rows[0]

        for row, current_time in timestamp_rows[1:]:
            delta = (current_time - previous_time).total_seconds()
            if delta > SESSION_BREAK_SECONDS:
                gaps.append(
                    {
                        "market_ticker": ticker,
                        "from": previous_time.isoformat(),
                        "to": current_time.isoformat(),
                        "gap_seconds": delta,
                        "ending_snapshot_id": row["id"],
                    }
                )
                _append_session(
                    sessions,
                    ticker,
                    session_number,
                    session_start,
                    previous_time,
                    session_start_id,
                    previous_row["id"],
                    session_deltas,
                )
                session_number += 1
                session_start = current_time
                session_start_id = row["id"]
                session_deltas = []
            else:
                session_deltas.append(delta)
                market_deltas.append(delta)
                all_in_session_deltas.append(delta)
            previous_row, previous_time = row, current_time

        _append_session(
            sessions,
            ticker,
            session_number,
            session_start,
            previous_time,
            session_start_id,
            previous_row["id"],
            session_deltas,
        )
        if market_deltas:
            average_gap_per_market[ticker] = mean(market_deltas)

    return {
        "overall_average_in_session_gap": mean(all_in_session_deltas) if all_in_session_deltas else None,
        "average_gap_per_market": average_gap_per_market,
        "average_gap_per_collection_session": sessions,
        "gaps_larger_than_5_seconds": gaps,
    }


def _append_session(
    sessions: list[dict],
    ticker: str,
    session_number: int,
    started_at: dt.datetime,
    ended_at: dt.datetime,
    start_id: int,
    end_id: int,
    deltas: list[float],
) -> None:
    sessions.append(
        {
            "market_ticker": ticker,
            "session": session_number,
            "from": started_at.isoformat(),
            "to": ended_at.isoformat(),
            "start_snapshot_id": start_id,
            "end_snapshot_id": end_id,
            "average_gap_seconds": mean(deltas) if deltas else None,
            "snapshot_count": len(deltas) + 1,
        }
    )


def _snapshot_gaps(by_market: dict[str, list[sqlite3.Row]]) -> list[dict]:
    gaps = []
    for ticker, rows in sorted(by_market.items()):
        timestamps = [(row, _parsed_timestamp(row)) for row in rows]
        timestamps = [(row, timestamp) for row, timestamp in timestamps if timestamp is not None]
        for (_, previous), (row, current) in zip(timestamps, timestamps[1:]):
            delta = (current - previous).total_seconds()
            if delta > 5:
                gaps.append(
                    {
                        "market_ticker": ticker,
                        "from": previous.isoformat(),
                        "to": current.isoformat(),
                        "gap_seconds": delta,
                        "ending_snapshot_id": row["id"],
                    }
                )
    return gaps


def _spread_stats(by_market: dict[str, list[sqlite3.Row]]) -> tuple[dict[str, float], dict[str, float]]:
    averages: dict[str, float] = {}
    maximums: dict[str, float] = {}
    for ticker, rows in sorted(by_market.items()):
        spreads = []
        for row in rows:
            yes_spread = _spread(row["yes_bid"], row["yes_ask"])
            no_spread = _spread(row["no_bid"], row["no_ask"])
            spreads.extend(spread for spread in (yes_spread, no_spread) if spread is not None)
        if spreads:
            averages[ticker] = mean(spreads)
            maximums[ticker] = max(spreads)
    return averages, maximums


def _spread(bid, ask) -> float | None:
    if _missing(bid) or _missing(ask):
        return None
    return float(ask) - float(bid)


def _suspicious_prices(rows: list[sqlite3.Row]) -> dict[str, list[str]]:
    suspicious: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        ticker = row["market_ticker"]
        for column in PRICE_COLUMNS:
            value = row[column]
            if not _missing(value) and not 0 <= float(value) <= 1:
                suspicious[ticker].add(f"{column} outside 0-100 equivalent: {value}")
        if not _missing(row["yes_ask"]) and not _missing(row["no_ask"]):
            ask_sum = float(row["yes_ask"]) + float(row["no_ask"])
            if abs(ask_sum - 1.0) > ASK_SUM_TOLERANCE:
                suspicious[ticker].add(f"YES ask + NO ask far from 100 equivalent: {ask_sum:.4f}")
        for side in ("yes", "no"):
            bid = row[f"{side}_bid"]
            ask = row[f"{side}_ask"]
            if not _missing(bid) and not _missing(ask) and float(bid) > float(ask):
                suspicious[ticker].add(f"{side.upper()} bid greater than ask")
    return {ticker: sorted(values) for ticker, values in sorted(suspicious.items())}


def _wrong_expirations(by_market: dict[str, list[sqlite3.Row]]) -> list[str]:
    wrong = []
    for ticker, rows in sorted(by_market.items()):
        expirations = {row["market_expiration_time"] or row["expiration_time"] for row in rows}
        expirations.discard(None)
        if not expirations:
            wrong.append(f"{ticker}: missing expiration")
            continue
        if len(expirations) > 1:
            wrong.append(f"{ticker}: multiple expiration times")
            continue
        expiration = parse_datetime(next(iter(expirations)))
        starts = {row["market_start_time"] for row in rows if row["market_start_time"]}
        start = parse_datetime(next(iter(starts))) if len(starts) == 1 else None
        if start and expiration:
            duration = (expiration - start).total_seconds()
            if duration <= 0 or duration > MAX_REASONABLE_MARKET_SECONDS:
                wrong.append(f"{ticker}: start-to-expiration duration {duration:.1f}s")
        snapshot_times = [_parsed_timestamp(row) for row in rows]
        snapshot_times = [timestamp for timestamp in snapshot_times if timestamp is not None]
        if expiration and snapshot_times:
            earliest = min(snapshot_times)
            latest = max(snapshot_times)
            if expiration < earliest - dt.timedelta(minutes=1):
                wrong.append(f"{ticker}: expiration before snapshots")
            if expiration > latest + dt.timedelta(days=2):
                wrong.append(f"{ticker}: expiration more than two days after latest snapshot")
    return sorted(set(wrong))


def _btc_stopped_updating(by_market: dict[str, list[sqlite3.Row]]) -> list[str]:
    stopped = []
    for ticker, rows in sorted(by_market.items()):
        btc_rows = [row for row in rows if not _missing(row["underlying_price"])]
        if len(btc_rows) < 2:
            continue
        values = [float(row["underlying_price"]) for row in btc_rows]
        timestamps = [_parsed_timestamp(row) for row in btc_rows]
        timestamps = [timestamp for timestamp in timestamps if timestamp is not None]
        if len(set(values)) == 1 and len(timestamps) >= 2:
            elapsed = (max(timestamps) - min(timestamps)).total_seconds()
            if elapsed > BTC_STALE_SECONDS:
                stopped.append(ticker)
    return stopped


def _issues(
    rows: list[sqlite3.Row],
    gaps: list[dict],
    suspicious_prices: dict[str, list[str]],
    wrong_expirations: list[str],
    target_never_loaded: list[str],
) -> list[str]:
    issues = []
    if _missing_pair_count(rows, "yes_bid", "yes_ask"):
        issues.append("missing YES bid/ask values")
    if _missing_pair_count(rows, "no_bid", "no_ask"):
        issues.append("missing NO bid/ask values")
    if _missing_count(rows, "target_price"):
        issues.append("missing target prices")
    if _missing_count(rows, "market_expiration_time", fallback="expiration_time"):
        issues.append("missing expiration times")
    if gaps:
        issues.append("snapshot gaps larger than 5 seconds")
    if suspicious_prices:
        issues.append("suspicious bid/ask prices")
    if wrong_expirations:
        issues.append("expiration time issues")
    if target_never_loaded:
        issues.append("markets where target price never loaded")
    if _missing_count(rows, "underlying_price"):
        issues.append("BTC price missing in some snapshots")
    if any(_is_sample_row(row) for row in rows):
        issues.append("sample snapshots present")
    if any(not _is_valid_row(row) for row in rows):
        issues.append("invalid snapshots present")
    if _has_derived_quotes(rows):
        issues.append("derived quote values present")
    return issues


def _has_derived_quotes(rows: list[sqlite3.Row]) -> bool:
    for row in rows:
        for field in ("yes_bid_source", "yes_ask_source", "no_bid_source", "no_ask_source"):
            if field in row.keys() and row[field] == "derived":
                return True
    return False


def _summary(issues: list[str]) -> str:
    bad_markers = {
        "missing YES bid/ask values",
        "missing NO bid/ask values",
        "missing target prices",
        "missing expiration times",
        "suspicious bid/ask prices",
        "expiration time issues",
        "markets where target price never loaded",
    }
    if any(issue in bad_markers for issue in issues):
        return "BAD: data is not usable yet"
    if issues:
        return "WARNING: some data issues"
    return "GOOD: data looks usable"


def _format_float(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def _format_mapping(mapping: dict, value_format: str = "{value:.4f}") -> str:
    if not mapping:
        return "  none"
    lines = []
    for key, value in mapping.items():
        lines.append(f"  {key}: {value_format.format(value=value)}")
    return "\n".join(lines)


def _format_nested_mapping(mapping: dict[str, dict[str, int]]) -> str:
    if not mapping:
        return "  none"
    lines = []
    for key, values in mapping.items():
        if not values:
            lines.append(f"  {key}: none")
            continue
        rendered = ", ".join(f"{source}={count}" for source, count in values.items())
        lines.append(f"  {key}: {rendered}")
    return "\n".join(lines)


def _format_list(values: list[str]) -> str:
    if not values:
        return "  none"
    return "\n".join(f"  {value}" for value in values)


def _format_gaps(gaps: list[dict]) -> str:
    if not gaps:
        return "  none"
    return "\n".join(
        f"  {gap['market_ticker']}: {gap['gap_seconds']:.2f}s from {gap['from']} to {gap['to']}"
        for gap in gaps
    )


def _format_sessions(sessions: list[dict]) -> str:
    if not sessions:
        return "  none"
    return "\n".join(
        "  "
        f"{session['market_ticker']} session {session['session']}: "
        f"avg={_format_float(session['average_gap_seconds'])}s "
        f"snapshots={session['snapshot_count']} "
        f"from {session['from']} to {session['to']}"
        for session in sessions
    )


def _format_suspicious(suspicious: dict[str, list[str]]) -> str:
    if not suspicious:
        return "  none"
    lines = []
    for ticker, reasons in suspicious.items():
        lines.append(f"  {ticker}: {'; '.join(reasons)}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit Kalshi BTC 15-minute snapshot data quality.")
    parser.add_argument("--db", type=Path, default=None, help="SQLite database path")
    args = parser.parse_args()

    settings = load_settings()
    report = run_data_quality_report(args.db or settings.database_path)
    print(format_data_quality_report(report))


if __name__ == "__main__":
    main()
