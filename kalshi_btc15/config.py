from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

try:
    from dotenv import load_dotenv
except ModuleNotFoundError:
    def load_dotenv(*_args, **_kwargs):
        return False


Environment = Literal["prod", "demo"]


@dataclass(frozen=True)
class Settings:
    safety_mode: bool
    paper_trading_only: bool
    use_sample_data: bool
    test_mode: bool
    use_sample_data_if_no_keys: bool
    log_level: str
    env: Environment
    api_key_id: str | None
    private_key_path: Path | None
    series_ticker: str
    cf_index_id: str
    database_path: Path
    snapshot_interval_seconds: float
    orderbook_depth_levels: int
    paper_starting_cash: float
    paper_trade_quantity: float
    paper_entry_edge: float
    paper_exit_edge: float
    paper_max_position_per_market: float
    paper_max_spread: float
    paper_taker_fee_rate: float
    backtest_min_snapshots_per_market: int
    backtest_cooldown_seconds: float
    backtest_max_trades_per_market: int
    min_gross_edge: float
    min_net_edge_after_fees: float
    min_expected_profit_after_fees: float
    min_hold_seconds: float
    min_exit_gross_profit: float
    exit_only_if_net_profitable: bool
    max_hold_seconds: float
    stop_loss_net: float
    fee_sensitivity_fee_per_contract: float

    @property
    def rest_base_url(self) -> str:
        if self.env == "demo":
            return "https://external-api.demo.kalshi.co/trade-api/v2"
        return "https://external-api.kalshi.com/trade-api/v2"

    @property
    def websocket_url(self) -> str:
        if self.env == "demo":
            return "wss://external-api-ws.demo.kalshi.co/trade-api/ws/v2"
        return "wss://external-api-ws.kalshi.com/trade-api/ws/v2"

    @property
    def has_api_credentials(self) -> bool:
        return bool(self.api_key_id and self.private_key_path)


def _optional_path(value: str | None) -> Path | None:
    if not value:
        return None
    return Path(value).expanduser()


def load_settings(env_file: str | os.PathLike[str] | None = None) -> Settings:
    load_dotenv(env_file)

    env_value = os.getenv("KALSHI_ENV", "prod").lower()
    if env_value not in {"prod", "demo"}:
        raise ValueError("KALSHI_ENV must be 'prod' or 'demo'")

    settings = Settings(
        safety_mode=_bool_env("SAFETY_MODE", True),
        paper_trading_only=_bool_env("PAPER_TRADING_ONLY", True),
        use_sample_data=_bool_env("USE_SAMPLE_DATA", False),
        test_mode=_bool_env("TEST_MODE", False),
        use_sample_data_if_no_keys=_bool_env("USE_SAMPLE_DATA_IF_NO_KEYS", False),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        env=env_value,  # type: ignore[arg-type]
        api_key_id=os.getenv("KALSHI_API_KEY_ID") or None,
        private_key_path=_optional_path(os.getenv("KALSHI_PRIVATE_KEY_PATH")),
        series_ticker=os.getenv("KALSHI_SERIES_TICKER", "KXBTC15M"),
        cf_index_id=os.getenv("KALSHI_CF_INDEX_ID", "BRTI"),
        database_path=Path(os.getenv("DATABASE_PATH", "data/kalshi_btc15.sqlite3")),
        snapshot_interval_seconds=float(os.getenv("SNAPSHOT_INTERVAL_SECONDS", "1.0")),
        orderbook_depth_levels=int(os.getenv("ORDERBOOK_DEPTH_LEVELS", "10")),
        paper_starting_cash=float(os.getenv("PAPER_STARTING_CASH", "1000")),
        paper_trade_quantity=float(os.getenv("PAPER_TRADE_QUANTITY", "1")),
        paper_entry_edge=float(os.getenv("PAPER_ENTRY_EDGE", "0.03")),
        paper_exit_edge=float(os.getenv("PAPER_EXIT_EDGE", "0.005")),
        paper_max_position_per_market=float(os.getenv("PAPER_MAX_POSITION_PER_MARKET", "5")),
        paper_max_spread=float(os.getenv("PAPER_MAX_SPREAD", "0.08")),
        paper_taker_fee_rate=float(os.getenv("PAPER_TAKER_FEE_RATE", "0.07")),
        backtest_min_snapshots_per_market=int(os.getenv("BACKTEST_MIN_SNAPSHOTS_PER_MARKET", "2")),
        backtest_cooldown_seconds=float(os.getenv("BACKTEST_COOLDOWN_SECONDS", "30")),
        backtest_max_trades_per_market=int(os.getenv("BACKTEST_MAX_TRADES_PER_MARKET", "2")),
        min_gross_edge=float(os.getenv("MIN_GROSS_EDGE", "0.03")),
        min_net_edge_after_fees=float(os.getenv("MIN_NET_EDGE_AFTER_FEES", "0.02")),
        min_expected_profit_after_fees=float(os.getenv("MIN_EXPECTED_PROFIT_AFTER_FEES", "0.01")),
        min_hold_seconds=float(os.getenv("MIN_HOLD_SECONDS", "10")),
        min_exit_gross_profit=float(os.getenv("MIN_EXIT_GROSS_PROFIT", "0.03")),
        exit_only_if_net_profitable=_bool_env("EXIT_ONLY_IF_NET_PROFITABLE", True),
        max_hold_seconds=float(os.getenv("MAX_HOLD_SECONDS", "180")),
        stop_loss_net=float(os.getenv("STOP_LOSS_NET", "-0.05")),
        fee_sensitivity_fee_per_contract=float(os.getenv("FEE_SENSITIVITY_FEE_PER_CONTRACT", "0.01")),
    )
    if not settings.safety_mode:
        raise ValueError("SAFETY_MODE=false is not supported; this project is paper-trading only")
    if not settings.paper_trading_only:
        raise ValueError("PAPER_TRADING_ONLY=false is not supported; real order placement is intentionally unavailable")
    return settings


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}
