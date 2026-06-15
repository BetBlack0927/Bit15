from __future__ import annotations

import datetime as dt
from typing import Any


def sample_markets(now: dt.datetime | None = None) -> list[dict[str, Any]]:
    now = now or dt.datetime.now(dt.timezone.utc)
    window_minute = (now.minute // 15) * 15
    start = now.replace(minute=window_minute, second=0, microsecond=0)
    close = start + dt.timedelta(minutes=15)
    target = 66500.0
    return [
        {
            "ticker": f"KXBTC15M-SAMPLE-{start:%Y%m%d%H%M}-UP",
            "event_ticker": f"KXBTC15M-SAMPLE-{start:%Y%m%d%H%M}",
            "title": "BTC price up in next 15 mins?",
            "yes_sub_title": f"Target Price: ${target:,.2f}",
            "no_sub_title": f"Target Price: ${target:,.2f}",
            "floor_strike": target,
            "open_time": start.isoformat().replace("+00:00", "Z"),
            "close_time": close.isoformat().replace("+00:00", "Z"),
            "expected_expiration_time": close.isoformat().replace("+00:00", "Z"),
            "expiration_time": close.isoformat().replace("+00:00", "Z"),
            "yes_bid_dollars": "0.4800",
            "yes_ask_dollars": "0.5100",
            "no_bid_dollars": "0.4900",
            "no_ask_dollars": "0.5200",
            "last_price_dollars": "0.5000",
            "volume_fp": "1250.00",
            "status": "active",
            "sample_underlying_price": 66525.0,
        }
    ]


def sample_orderbook(_ticker: str) -> dict[str, Any]:
    return {
        "orderbook_fp": {
            "yes_dollars": [["0.4500", "10.00"], ["0.4700", "25.00"], ["0.4800", "40.00"]],
            "no_dollars": [["0.4600", "20.00"], ["0.4800", "15.00"], ["0.4900", "35.00"]],
        }
    }
