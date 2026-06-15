from __future__ import annotations

import logging
import time
import datetime as dt
from dataclasses import dataclass
from typing import Any

import requests


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class BtcPriceQuote:
    price: float | None
    source: str
    provider_timestamp: str | None
    local_timestamp: str
    latency_ms: float | None


class BtcPriceClient:
    def __init__(self, timeout_seconds: float = 5.0):
        self.timeout_seconds = timeout_seconds
        self.session = requests.Session()

    def get_price(self) -> BtcPriceQuote:
        local_timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
        start = time.perf_counter()
        try:
            response = self.session.get(
                "https://api.coinbase.com/v2/prices/BTC-USD/spot",
                timeout=self.timeout_seconds,
            )
            latency_ms = (time.perf_counter() - start) * 1000
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
            return BtcPriceQuote(
                price=float(payload["data"]["amount"]),
                source="external_btc_price:coinbase_spot_btc_usd",
                provider_timestamp=None,
                local_timestamp=local_timestamp,
                latency_ms=latency_ms,
            )
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            latency_ms = (time.perf_counter() - start) * 1000
            LOGGER.warning("failed to fetch BTC price: %s", exc)
            return BtcPriceQuote(
                price=None,
                source="external_btc_price:coinbase_spot_btc_usd",
                provider_timestamp=None,
                local_timestamp=local_timestamp,
                latency_ms=latency_ms,
            )


def sample_btc_price(price: float | None) -> BtcPriceQuote:
    return BtcPriceQuote(
        price=price,
        source="sample_btc_price",
        provider_timestamp=None,
        local_timestamp=dt.datetime.now(dt.timezone.utc).isoformat(),
        latency_ms=0.0,
    )
