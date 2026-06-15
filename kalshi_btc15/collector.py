from __future__ import annotations

import datetime as dt
import logging
import re
import time
from dataclasses import replace
from typing import Any

from .btc_price import BtcPriceClient, BtcPriceQuote, sample_btc_price
from .config import Settings, load_settings
from .database import MarketSnapshot, SnapshotDatabase
from .kalshi_client import KalshiClientError, KalshiRestClient
from .model import FairValueModel
from .sample_data import sample_markets, sample_orderbook
from .time_features import build_time_features, parse_datetime


TARGET_RE = re.compile(r"\$?([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)")
LOGGER = logging.getLogger(__name__)


class KalshiBtc15Collector:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = KalshiRestClient(settings)
        self.btc_price_client = BtcPriceClient()
        self.database = SnapshotDatabase(settings.database_path)
        self.model = FairValueModel()

    def collect_once(self) -> list[int]:
        self.database.initialize()
        row_ids: list[int] = []
        try:
            markets = self._get_markets()
        except KalshiClientError as exc:
            LOGGER.error("failed to fetch markets: %s", exc)
            return row_ids

        LOGGER.info("markets found: %s", len(markets))
        for market in markets:
            if not self._is_btc_15_target_market(market):
                LOGGER.info(
                    "skipped market ticker=%s reason=%s",
                    market.get("ticker"),
                    self._skip_reason(market),
                )
                continue
            try:
                orderbook = self._get_orderbook(market["ticker"])
            except KalshiClientError as exc:
                LOGGER.warning("skipped market ticker=%s reason=orderbook_error error=%s", market.get("ticker"), exc)
                continue
            btc_quote = self._get_btc_price(market)
            self._log_btc_quote(btc_quote)
            snapshot = self._snapshot_from_market(market, orderbook, btc_quote=btc_quote)
            missing_fields = _missing_snapshot_fields(snapshot)
            if missing_fields:
                snapshot = replace(
                    snapshot,
                    snapshot_valid=False,
                    invalid_reason="missing_" + ",".join(missing_fields),
                )
                LOGGER.warning(
                    "market incomplete ticker=%s missing=%s",
                    snapshot.market_ticker,
                    ",".join(missing_fields),
                )
            derived_fields = _derived_quote_fields(snapshot)
            if derived_fields:
                LOGGER.warning(
                    "market quote values derived ticker=%s fields=%s",
                    snapshot.market_ticker,
                    ",".join(derived_fields),
                )
            self._log_snapshot(snapshot)
            signal = self.model.update(snapshot)
            snapshot = replace(
                snapshot,
                fair_value_yes=signal.fair_value_yes,
                fair_value_no=signal.fair_value_no,
                model_metadata={
                    "method": signal.method,
                    "distance_from_target": signal.distance_from_target,
                    "recent_volatility": signal.recent_volatility,
                    "momentum": signal.momentum,
                },
            )
            row_ids.append(self.database.insert_snapshot(snapshot))
            LOGGER.info("snapshots saved: 1 ticker=%s", snapshot.market_ticker)
        return row_ids

    def run(self, duration_seconds: float | None = None) -> None:
        start = time.monotonic()
        while True:
            loop_start = time.monotonic()
            ids = self.collect_once()
            LOGGER.info("snapshot batch complete saved=%s at=%s", len(ids), dt.datetime.now(dt.timezone.utc).isoformat())
            if duration_seconds is not None and time.monotonic() - start >= duration_seconds:
                return
            elapsed = time.monotonic() - loop_start
            time.sleep(max(0.0, self.settings.snapshot_interval_seconds - elapsed))

    def _get_markets(self) -> list[dict[str, Any]]:
        if self._using_sample_data:
            LOGGER.warning("using sample market data")
            return sample_markets()
        return list(self.client.iter_markets(series_ticker=self.settings.series_ticker, status="open"))

    def _get_orderbook(self, ticker: str) -> dict[str, Any]:
        if self._using_sample_data:
            return sample_orderbook(ticker)
        return self.client.get_orderbook(ticker, depth=self.settings.orderbook_depth_levels)

    @property
    def _using_sample_data(self) -> bool:
        return self.settings.use_sample_data

    def _get_btc_price(self, market: dict[str, Any]) -> BtcPriceQuote:
        if self._using_sample_data:
            return sample_btc_price(_float_or_none(market.get("sample_underlying_price")))
        return self.btc_price_client.get_price()

    def _snapshot_from_market(
        self,
        market: dict[str, Any],
        orderbook_payload: dict[str, Any],
        *,
        btc_quote: BtcPriceQuote,
    ) -> MarketSnapshot:
        now = dt.datetime.now(dt.timezone.utc)
        time_features = build_time_features(now)
        market_start_time = market.get("open_time")
        market_expiration_time = market.get("close_time") or market.get("expected_expiration_time") or market.get("expiration_time")
        expiration_dt = parse_datetime(market_expiration_time)
        seconds_to_expiration = (expiration_dt - now).total_seconds() if expiration_dt else None

        orderbook = orderbook_payload.get("orderbook_fp") or orderbook_payload.get("orderbook") or {}
        yes_levels = _levels(orderbook.get("yes_dollars") or orderbook.get("yes_dollars_fp") or orderbook.get("yes") or [])
        no_levels = _levels(orderbook.get("no_dollars") or orderbook.get("no_dollars_fp") or orderbook.get("no") or [])
        quotes = _quote_estimates(market, yes_levels, no_levels)

        depth = {
            "yes": _depth_summary(yes_levels, self.settings.orderbook_depth_levels),
            "no": _depth_summary(no_levels, self.settings.orderbook_depth_levels),
            "source": "kalshi_rest_orderbook",
        }

        return MarketSnapshot(
            timestamp_utc=time_features.timestamp_utc,
            timestamp_ny=time_features.timestamp_ny,
            hour_utc=time_features.hour_utc,
            hour_ny=time_features.hour_ny,
            day_of_week=time_features.day_of_week,
            is_weekend=time_features.is_weekend,
            market_ticker=market.get("ticker"),
            target_price=_target_price(market),
            market_start_time=market_start_time,
            market_expiration_time=market_expiration_time,
            seconds_to_expiration=seconds_to_expiration,
            time_bucket=time_features.time_bucket,
            yes_bid=quotes["yes_bid"],
            yes_ask=quotes["yes_ask"],
            no_bid=quotes["no_bid"],
            no_ask=quotes["no_ask"],
            yes_bid_source=quotes["yes_bid_source"],
            yes_ask_source=quotes["yes_ask_source"],
            no_bid_source=quotes["no_bid_source"],
            no_ask_source=quotes["no_ask_source"],
            last_traded_price=_float_or_none(market.get("last_price_dollars") or market.get("last_price")),
            volume=_float_or_none(market.get("volume_fp") or market.get("volume")),
            order_book_depth=depth,
            underlying_price=btc_quote.price,
            btc_price_source=btc_quote.source,
            btc_price_provider_timestamp=btc_quote.provider_timestamp,
            raw_market_json=market,
            snapshot_valid=True,
            invalid_reason=None,
            is_sample_data=self._using_sample_data or str(market.get("ticker", "")).startswith(f"{self.settings.series_ticker}-SAMPLE"),
            timestamp=time_features.timestamp_utc,
            expiration_time=market_expiration_time,
        )

    def _is_btc_15_target_market(self, market: dict[str, Any]) -> bool:
        ticker = str(market.get("ticker", ""))
        return ticker.startswith(f"{self.settings.series_ticker}-") and _target_price(market) is not None

    def _skip_reason(self, market: dict[str, Any]) -> str:
        ticker = str(market.get("ticker", ""))
        if not ticker.startswith(f"{self.settings.series_ticker}-"):
            return "not_btc_15m_series"
        if _target_price(market) is None:
            return "missing_target_price"
        return "unknown"

    def _log_snapshot(self, snapshot: MarketSnapshot) -> None:
        LOGGER.info(
            "snapshot ticker=%s btc_price=%s btc_price_source=%s btc_price_provider_timestamp=%s yes_bid=%s yes_ask=%s no_bid=%s no_ask=%s target=%s seconds_to_expiration=%s",
            snapshot.market_ticker,
            _format_optional(snapshot.underlying_price),
            snapshot.btc_price_source or "n/a",
            snapshot.btc_price_provider_timestamp or "n/a",
            _format_optional(snapshot.yes_bid),
            _format_optional(snapshot.yes_ask),
            _format_optional(snapshot.no_bid),
            _format_optional(snapshot.no_ask),
            _format_optional(snapshot.target_price),
            _format_optional(snapshot.seconds_to_expiration),
        )

    def _log_btc_quote(self, quote: BtcPriceQuote) -> None:
        LOGGER.info(
            "btc_price=%s btc_price_source=%s provider_timestamp=%s local_timestamp=%s latency_ms=%s note=%s",
            _format_optional(quote.price),
            quote.source,
            quote.provider_timestamp or "n/a",
            quote.local_timestamp,
            _format_optional(quote.latency_ms),
            "external reference price, not official Kalshi CF Benchmarks settlement price"
            if quote.source.startswith("external_btc_price")
            else "sample price",
        )


def _missing_snapshot_fields(snapshot: MarketSnapshot) -> list[str]:
    missing = []
    if snapshot.underlying_price is None:
        missing.append("btc_price")
    if snapshot.yes_bid is None:
        missing.append("yes_bid")
    if snapshot.yes_ask is None:
        missing.append("yes_ask")
    if snapshot.no_bid is None:
        missing.append("no_bid")
    if snapshot.no_ask is None:
        missing.append("no_ask")
    if snapshot.target_price is None:
        missing.append("target_price")
    if not snapshot.market_expiration_time:
        missing.append("expiration_time")
    return missing


def _derived_quote_fields(snapshot: MarketSnapshot) -> list[str]:
    fields = []
    for field in ("yes_bid", "yes_ask", "no_bid", "no_ask"):
        if getattr(snapshot, f"{field}_source", None) == "derived":
            fields.append(field)
    return fields


def _levels(raw_levels: list[Any]) -> list[tuple[float, float]]:
    levels: list[tuple[float, float]] = []
    for level in raw_levels:
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            continue
        price = _float_or_none(level[0])
        quantity = _float_or_none(level[1])
        if price is not None and quantity is not None:
            levels.append((price, quantity))
    return sorted(levels, key=lambda item: item[0])


def _quote_estimates(
    market: dict[str, Any],
    yes_levels: list[tuple[float, float]],
    no_levels: list[tuple[float, float]],
) -> dict[str, float | None]:
    best_yes_bid = max((price for price, _ in yes_levels), default=None)
    best_no_bid = max((price for price, _ in no_levels), default=None)
    yes_bid, yes_bid_source = _observed_quote(_float_or_none(market.get("yes_bid_dollars")), best_yes_bid)
    no_bid, no_bid_source = _observed_quote(_float_or_none(market.get("no_bid_dollars")), best_no_bid)
    yes_ask, yes_ask_source = _observed_quote(_float_or_none(market.get("yes_ask_dollars")), None)
    no_ask, no_ask_source = _observed_quote(_float_or_none(market.get("no_ask_dollars")), None)

    if no_bid is None and yes_bid is not None and yes_ask is not None:
        no_bid = round(1.0 - yes_ask, 4)
        no_bid_source = "derived"
    if no_ask is None and yes_bid is not None and yes_ask is not None:
        no_ask = round(1.0 - yes_bid, 4)
        no_ask_source = "derived"
    if yes_bid is None and no_bid is not None and no_ask is not None:
        yes_bid = round(1.0 - no_ask, 4)
        yes_bid_source = "derived"
    if yes_ask is None and no_bid is not None and no_ask is not None:
        yes_ask = round(1.0 - no_bid, 4)
        yes_ask_source = "derived"

    return {
        "yes_bid": yes_bid,
        "yes_ask": yes_ask,
        "no_bid": no_bid,
        "no_ask": no_ask,
        "yes_bid_source": yes_bid_source,
        "yes_ask_source": yes_ask_source,
        "no_bid_source": no_bid_source,
        "no_ask_source": no_ask_source,
    }


def _observed_quote(primary: float | None, fallback: float | None) -> tuple[float | None, str | None]:
    if primary is not None:
        return primary, "observed"
    if fallback is not None:
        return fallback, "observed"
    return None, None


def _depth_summary(levels: list[tuple[float, float]], depth: int) -> dict[str, Any]:
    best_first = sorted(levels, key=lambda item: item[0], reverse=True)[:depth]
    return {
        "levels": [{"price": price, "quantity": quantity} for price, quantity in best_first],
        "total_quantity": sum(quantity for _, quantity in best_first),
        "best_bid": best_first[0][0] if best_first else None,
    }


def _target_price(market: dict[str, Any]) -> float | None:
    if market.get("floor_strike") is not None:
        return _float_or_none(market["floor_strike"])
    for field in ("yes_sub_title", "no_sub_title", "subtitle", "rules_primary"):
        text = market.get(field)
        if not text:
            continue
        match = TARGET_RE.search(str(text))
        if match:
            return _float_or_none(match.group(1).replace(",", ""))
    return None


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _format_optional(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.4f}"


def main() -> None:
    settings = load_settings()
    collector = KalshiBtc15Collector(settings)
    collector.run()


if __name__ == "__main__":
    main()
