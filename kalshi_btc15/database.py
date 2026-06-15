from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from .time_features import build_time_features, parse_datetime


@dataclass(frozen=True)
class MarketSnapshot:
    timestamp_utc: str
    timestamp_ny: str
    hour_utc: int
    hour_ny: int
    day_of_week: str
    is_weekend: bool
    market_ticker: str
    target_price: float | None
    market_start_time: str | None
    market_expiration_time: str | None
    seconds_to_expiration: float | None
    time_bucket: str
    yes_bid: float | None
    yes_ask: float | None
    no_bid: float | None
    no_ask: float | None
    last_traded_price: float | None
    volume: float | None
    order_book_depth: dict[str, Any] | None
    yes_bid_source: str | None = None
    yes_ask_source: str | None = None
    no_bid_source: str | None = None
    no_ask_source: str | None = None
    underlying_price: float | None = None
    btc_price_source: str | None = None
    btc_price_provider_timestamp: str | None = None
    fair_value_yes: float | None = None
    fair_value_no: float | None = None
    model_metadata: dict[str, Any] | None = None
    raw_market_json: dict[str, Any] | None = None
    snapshot_valid: bool = True
    invalid_reason: str | None = None
    is_sample_data: bool = False
    timestamp: str | None = None
    expiration_time: str | None = None

    @property
    def mid_yes(self) -> float | None:
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return (self.yes_bid + self.yes_ask) / 2


class SnapshotDatabase:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS market_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    timestamp_utc TEXT,
                    timestamp_ny TEXT,
                    hour_utc INTEGER,
                    hour_ny INTEGER,
                    day_of_week TEXT,
                    is_weekend INTEGER,
                    market_ticker TEXT NOT NULL,
                    target_price REAL,
                    expiration_time TEXT,
                    market_start_time TEXT,
                    market_expiration_time TEXT,
                    yes_bid REAL,
                    yes_ask REAL,
                    no_bid REAL,
                    no_ask REAL,
                    yes_bid_source TEXT,
                    yes_ask_source TEXT,
                    no_bid_source TEXT,
                    no_ask_source TEXT,
                    last_traded_price REAL,
                    volume REAL,
                    order_book_depth TEXT,
                    seconds_to_expiration REAL,
                    time_bucket TEXT,
                    underlying_price REAL,
                    btc_price_source TEXT,
                    btc_price_provider_timestamp TEXT,
                    fair_value_yes REAL,
                    fair_value_no REAL,
                    model_metadata TEXT,
                    raw_market_json TEXT,
                    snapshot_valid INTEGER NOT NULL DEFAULT 1,
                    invalid_reason TEXT,
                    is_sample_data INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_ticker_time
                    ON market_snapshots (market_ticker, timestamp);

                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    timestamp_utc TEXT,
                    timestamp_ny TEXT,
                    hour_utc INTEGER,
                    hour_ny INTEGER,
                    day_of_week TEXT,
                    is_weekend INTEGER,
                    market_start_time TEXT,
                    market_expiration_time TEXT,
                    seconds_to_expiration REAL,
                    time_bucket TEXT,
                    market_ticker TEXT NOT NULL,
                    side TEXT NOT NULL CHECK (side IN ('YES', 'NO')),
                    action TEXT NOT NULL CHECK (action IN ('BUY', 'SELL', 'SETTLE')),
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    cash_after REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0,
                    reason TEXT,
                    snapshot_id INTEGER,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                    FOREIGN KEY(snapshot_id) REFERENCES market_snapshots(id)
                );

                CREATE TABLE IF NOT EXISTS paper_trade_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    side TEXT NOT NULL CHECK (side IN ('YES', 'NO')),
                    market_ticker TEXT NOT NULL,
                    entry_timestamp TEXT NOT NULL,
                    exit_timestamp TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    quantity REAL NOT NULL,
                    fair_value_estimate_at_entry REAL,
                    fair_value_estimate_at_exit REAL,
                    estimated_edge_at_entry REAL,
                    estimated_edge_at_exit REAL,
                    spread_at_entry REAL,
                    spread_at_exit REAL,
                    entry_price_source TEXT,
                    exit_price_source TEXT,
                    btc_price REAL,
                    distance_from_target REAL,
                    seconds_to_expiration REAL,
                    volatility_estimate REAL,
                    momentum_estimate REAL,
                    reason_for_entry TEXT,
                    reason_for_exit TEXT,
                    held_to_settlement INTEGER NOT NULL,
                    final_settlement_result TEXT,
                    gross_pnl REAL NOT NULL,
                    estimated_fees REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    timestamp_utc TEXT,
                    timestamp_ny TEXT,
                    hour_utc INTEGER,
                    hour_ny INTEGER,
                    day_of_week TEXT,
                    is_weekend INTEGER,
                    market_start_time TEXT,
                    market_expiration_time TEXT,
                    time_bucket TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                );
                """
            )
            self._migrate_columns(conn)

    def _migrate_columns(self, conn: sqlite3.Connection) -> None:
        snapshot_columns = {
            "timestamp_utc": "TEXT",
            "timestamp_ny": "TEXT",
            "hour_utc": "INTEGER",
            "hour_ny": "INTEGER",
            "day_of_week": "TEXT",
            "is_weekend": "INTEGER",
            "market_start_time": "TEXT",
            "market_expiration_time": "TEXT",
            "time_bucket": "TEXT",
            "snapshot_valid": "INTEGER NOT NULL DEFAULT 1",
            "invalid_reason": "TEXT",
            "is_sample_data": "INTEGER NOT NULL DEFAULT 0",
            "btc_price_source": "TEXT",
            "btc_price_provider_timestamp": "TEXT",
            "yes_bid_source": "TEXT",
            "yes_ask_source": "TEXT",
            "no_bid_source": "TEXT",
            "no_ask_source": "TEXT",
        }
        trade_columns = {
            "timestamp_utc": "TEXT",
            "timestamp_ny": "TEXT",
            "hour_utc": "INTEGER",
            "hour_ny": "INTEGER",
            "day_of_week": "TEXT",
            "is_weekend": "INTEGER",
            "market_start_time": "TEXT",
            "market_expiration_time": "TEXT",
            "seconds_to_expiration": "REAL",
            "time_bucket": "TEXT",
        }
        trade_log_columns = {
            "entry_price_source": "TEXT",
            "exit_price_source": "TEXT",
        }
        self._add_missing_columns(conn, "market_snapshots", snapshot_columns)
        self._add_missing_columns(conn, "paper_trades", trade_columns)
        self._add_missing_columns(conn, "paper_trade_logs", trade_log_columns)
        self._backfill_snapshot_time_features(conn)
        self._backfill_btc_price_source(conn)
        self._backfill_quote_sources_and_normalize(conn)

    def reset(self) -> None:
        suffixes = ("", "-wal", "-shm")
        for suffix in suffixes:
            path = Path(str(self.path) + suffix)
            if path.exists():
                path.unlink()
        self.initialize()

    def clear_paper_trade_logs(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM paper_trade_logs")

    def insert_paper_trade_log(self, trade) -> int:
        payload = {
            "side": trade.side,
            "market_ticker": trade.market_ticker,
            "entry_timestamp": trade.entry_timestamp,
            "exit_timestamp": trade.exit_timestamp,
            "entry_price": trade.entry_price,
            "exit_price": trade.exit_price,
            "quantity": trade.quantity,
            "fair_value_estimate_at_entry": trade.fair_value_estimate_at_entry,
            "fair_value_estimate_at_exit": trade.fair_value_estimate_at_exit,
            "estimated_edge_at_entry": trade.estimated_edge_at_entry,
            "estimated_edge_at_exit": trade.estimated_edge_at_exit,
            "spread_at_entry": trade.spread_at_entry,
            "spread_at_exit": trade.spread_at_exit,
            "entry_price_source": trade.entry_price_source,
            "exit_price_source": trade.exit_price_source,
            "btc_price": trade.btc_price,
            "distance_from_target": trade.distance_from_target,
            "seconds_to_expiration": trade.seconds_to_expiration,
            "volatility_estimate": trade.volatility_estimate,
            "momentum_estimate": trade.momentum_estimate,
            "reason_for_entry": trade.reason_for_entry,
            "reason_for_exit": trade.reason_for_exit,
            "held_to_settlement": int(trade.held_to_settlement),
            "final_settlement_result": trade.final_settlement_result,
            "gross_pnl": trade.gross_pnl,
            "estimated_fees": trade.estimated_fees,
            "net_pnl": trade.net_pnl,
            "timestamp_utc": trade.timestamp_utc,
            "timestamp_ny": trade.timestamp_ny,
            "hour_utc": trade.hour_utc,
            "hour_ny": trade.hour_ny,
            "day_of_week": trade.day_of_week,
            "is_weekend": int(trade.is_weekend),
            "market_start_time": trade.market_start_time,
            "market_expiration_time": trade.market_expiration_time,
            "time_bucket": trade.time_bucket,
        }
        columns = ", ".join(payload.keys())
        placeholders = ", ".join(f":{name}" for name in payload)
        with self.connect() as conn:
            cursor = conn.execute(
                f"INSERT INTO paper_trade_logs ({columns}) VALUES ({placeholders})",
                payload,
            )
            return int(cursor.lastrowid)

    @staticmethod
    def _add_missing_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, column_type in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {column_type}")

    @staticmethod
    def _backfill_snapshot_time_features(conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            """
            SELECT id, timestamp, expiration_time, raw_market_json
            FROM market_snapshots
            WHERE timestamp_utc IS NULL
               OR timestamp_ny IS NULL
               OR time_bucket IS NULL
               OR market_expiration_time IS NULL
            """
        ).fetchall()
        for row in rows:
            parsed_timestamp = parse_datetime(row["timestamp"])
            if not parsed_timestamp:
                continue
            features = build_time_features(parsed_timestamp)
            raw_market = json.loads(row["raw_market_json"]) if row["raw_market_json"] else {}
            market_start_time = raw_market.get("open_time")
            market_expiration_time = (
                raw_market.get("close_time")
                or raw_market.get("expected_expiration_time")
                or row["expiration_time"]
                or raw_market.get("expiration_time")
            )
            conn.execute(
                """
                UPDATE market_snapshots
                   SET timestamp_utc = COALESCE(timestamp_utc, ?),
                       timestamp_ny = COALESCE(timestamp_ny, ?),
                       hour_utc = COALESCE(hour_utc, ?),
                       hour_ny = COALESCE(hour_ny, ?),
                       day_of_week = COALESCE(day_of_week, ?),
                       is_weekend = COALESCE(is_weekend, ?),
                       market_start_time = COALESCE(market_start_time, ?),
                       market_expiration_time = COALESCE(market_expiration_time, ?),
                       time_bucket = COALESCE(time_bucket, ?)
                 WHERE id = ?
                """,
                (
                    features.timestamp_utc,
                    features.timestamp_ny,
                    features.hour_utc,
                    features.hour_ny,
                    features.day_of_week,
                    int(features.is_weekend),
                    market_start_time,
                    market_expiration_time,
                    features.time_bucket,
                    row["id"],
                ),
            )

    @staticmethod
    def _backfill_btc_price_source(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            UPDATE market_snapshots
               SET btc_price_source = 'external_btc_price:coinbase_spot_btc_usd'
             WHERE btc_price_source IS NULL
               AND underlying_price IS NOT NULL
               AND COALESCE(is_sample_data, 0) = 0
            """
        )

    @staticmethod
    def _backfill_quote_sources_and_normalize(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            UPDATE market_snapshots
               SET yes_bid_source = COALESCE(yes_bid_source, CASE WHEN yes_bid IS NOT NULL THEN 'observed' END),
                   yes_ask_source = COALESCE(yes_ask_source, CASE WHEN yes_ask IS NOT NULL THEN 'observed' END),
                   no_bid_source = COALESCE(no_bid_source, CASE WHEN no_bid IS NOT NULL THEN 'observed' END),
                   no_ask_source = COALESCE(no_ask_source, CASE WHEN no_ask IS NOT NULL THEN 'observed' END)
            """
        )
        conn.execute(
            """
            UPDATE market_snapshots
               SET no_bid = ROUND(1.0 - yes_ask, 4),
                   no_bid_source = 'derived'
             WHERE no_bid IS NULL
               AND yes_bid IS NOT NULL
               AND yes_ask IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE market_snapshots
               SET no_ask = ROUND(1.0 - yes_bid, 4),
                   no_ask_source = 'derived'
             WHERE no_ask IS NULL
               AND yes_bid IS NOT NULL
               AND yes_ask IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE market_snapshots
               SET yes_bid = ROUND(1.0 - no_ask, 4),
                   yes_bid_source = 'derived'
             WHERE yes_bid IS NULL
               AND no_bid IS NOT NULL
               AND no_ask IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE market_snapshots
               SET yes_ask = ROUND(1.0 - no_bid, 4),
                   yes_ask_source = 'derived'
             WHERE yes_ask IS NULL
               AND no_bid IS NOT NULL
               AND no_ask IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE market_snapshots
               SET snapshot_valid = 1,
                   invalid_reason = NULL
             WHERE underlying_price IS NOT NULL
               AND target_price IS NOT NULL
               AND COALESCE(market_expiration_time, expiration_time) IS NOT NULL
               AND yes_bid IS NOT NULL
               AND yes_ask IS NOT NULL
               AND no_bid IS NOT NULL
               AND no_ask IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE market_snapshots
               SET btc_price_source = 'sample_btc_price'
             WHERE btc_price_source IS NULL
               AND underlying_price IS NOT NULL
               AND COALESCE(is_sample_data, 0) = 1
            """
        )

    def insert_snapshot(self, snapshot: MarketSnapshot) -> int:
        payload = asdict(snapshot)
        payload["timestamp"] = payload["timestamp"] or payload["timestamp_utc"]
        payload["expiration_time"] = payload["expiration_time"] or payload["market_expiration_time"]
        payload["snapshot_valid"] = int(payload["snapshot_valid"])
        payload["is_sample_data"] = int(payload["is_sample_data"])
        for key in ("order_book_depth", "model_metadata", "raw_market_json"):
            payload[key] = json.dumps(payload[key], sort_keys=True) if payload[key] is not None else None
        columns = ", ".join(payload.keys())
        placeholders = ", ".join(f":{name}" for name in payload)
        with self.connect() as conn:
            cursor = conn.execute(
                f"INSERT INTO market_snapshots ({columns}) VALUES ({placeholders})",
                payload,
            )
            return int(cursor.lastrowid)

    def iter_snapshots(self, ticker: str | None = None) -> Iterable[sqlite3.Row]:
        sql = "SELECT * FROM market_snapshots"
        params: tuple[Any, ...] = ()
        if ticker:
            sql += " WHERE market_ticker = ?"
            params = (ticker,)
        sql += " ORDER BY timestamp, id"
        with self.connect() as conn:
            yield from conn.execute(sql, params)

    @staticmethod
    def row_to_snapshot(row: sqlite3.Row) -> MarketSnapshot:
        def decode(name: str):
            value = _row_value(row, name)
            return json.loads(value) if value else None

        timestamp_utc = _row_value(row, "timestamp_utc") or _row_value(row, "timestamp")
        fallback_features = None
        parsed_timestamp = parse_datetime(timestamp_utc)
        if parsed_timestamp:
            fallback_features = build_time_features(parsed_timestamp)
        market_expiration_time = _row_value(row, "market_expiration_time") or _row_value(row, "expiration_time")
        return MarketSnapshot(
            timestamp_utc=timestamp_utc,
            timestamp_ny=_row_value(row, "timestamp_ny") or (fallback_features.timestamp_ny if fallback_features else timestamp_utc),
            hour_utc=_row_value(row, "hour_utc") if _row_value(row, "hour_utc") is not None else (fallback_features.hour_utc if fallback_features else 0),
            hour_ny=_row_value(row, "hour_ny") if _row_value(row, "hour_ny") is not None else (fallback_features.hour_ny if fallback_features else 0),
            day_of_week=_row_value(row, "day_of_week") or (fallback_features.day_of_week if fallback_features else "unknown"),
            is_weekend=bool(_row_value(row, "is_weekend")) if _row_value(row, "is_weekend") is not None else (fallback_features.is_weekend if fallback_features else False),
            market_ticker=row["market_ticker"],
            target_price=row["target_price"],
            market_start_time=_row_value(row, "market_start_time"),
            market_expiration_time=market_expiration_time,
            seconds_to_expiration=row["seconds_to_expiration"],
            time_bucket=_row_value(row, "time_bucket") or (fallback_features.time_bucket if fallback_features else "unknown"),
            yes_bid=row["yes_bid"],
            yes_ask=row["yes_ask"],
            no_bid=row["no_bid"],
            no_ask=row["no_ask"],
            last_traded_price=row["last_traded_price"],
            volume=row["volume"],
            order_book_depth=decode("order_book_depth"),
            yes_bid_source=_row_value(row, "yes_bid_source"),
            yes_ask_source=_row_value(row, "yes_ask_source"),
            no_bid_source=_row_value(row, "no_bid_source"),
            no_ask_source=_row_value(row, "no_ask_source"),
            underlying_price=row["underlying_price"],
            btc_price_source=_row_value(row, "btc_price_source"),
            btc_price_provider_timestamp=_row_value(row, "btc_price_provider_timestamp"),
            fair_value_yes=row["fair_value_yes"],
            fair_value_no=row["fair_value_no"],
            model_metadata=decode("model_metadata"),
            raw_market_json=decode("raw_market_json"),
            snapshot_valid=bool(_row_value(row, "snapshot_valid")) if _row_value(row, "snapshot_valid") is not None else True,
            invalid_reason=_row_value(row, "invalid_reason"),
            is_sample_data=bool(_row_value(row, "is_sample_data")) if _row_value(row, "is_sample_data") is not None else str(row["market_ticker"]).startswith("KXBTC15M-SAMPLE"),
            timestamp=_row_value(row, "timestamp"),
            expiration_time=_row_value(row, "expiration_time"),
        )


def _row_value(row: sqlite3.Row, name: str) -> Any:
    if name not in row.keys():
        return None
    return row[name]
