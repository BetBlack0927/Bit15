from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import websockets

from .config import Settings, load_settings
from .kalshi_client import KalshiRestClient


LOGGER = logging.getLogger(__name__)


class KalshiWebSocketFeed:
    """Authenticated Kalshi WebSocket feed helper.

    Public market-data channels still require an authenticated WebSocket
    handshake. This class signs the documented `GET /trade-api/ws/v2` request
    and exposes raw messages for collectors that want streaming updates.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.rest_client = KalshiRestClient(settings)
        self._message_id = 1

    async def messages(
        self,
        *,
        market_tickers: list[str] | None = None,
        include_orderbook: bool = True,
        include_ticker: bool = True,
        include_cf_benchmark: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        while True:
            headers = self.rest_client.auth_headers("GET", "/trade-api/ws/v2")
            try:
                try:
                    websocket_context = websockets.connect(self.settings.websocket_url, additional_headers=headers)
                except TypeError:
                    websocket_context = websockets.connect(self.settings.websocket_url, extra_headers=headers)
                async with websocket_context as websocket:
                    await self._subscribe(
                        websocket,
                        market_tickers=market_tickers,
                        include_orderbook=include_orderbook,
                        include_ticker=include_ticker,
                        include_cf_benchmark=include_cf_benchmark,
                    )
                    async for raw_message in websocket:
                        yield json.loads(raw_message)
            except (OSError, websockets.ConnectionClosed, asyncio.TimeoutError) as exc:
                LOGGER.warning("Kalshi WebSocket disconnected: %s; reconnecting in 5 seconds", exc)
                await asyncio.sleep(5)

    async def _subscribe(
        self,
        websocket,
        *,
        market_tickers: list[str] | None,
        include_orderbook: bool,
        include_ticker: bool,
        include_cf_benchmark: bool,
    ) -> None:
        channels: list[str] = []
        if include_ticker:
            channels.append("ticker")
        if include_orderbook:
            channels.append("orderbook_delta")
        if channels:
            params: dict[str, Any] = {"channels": channels}
            if market_tickers:
                params["market_tickers"] = market_tickers
            await self._send(websocket, "subscribe", params)
        if include_cf_benchmark:
            await self._send(
                websocket,
                "subscribe",
                {"channels": ["cfbenchmarks_value"], "index_ids": [self.settings.cf_index_id]},
            )

    async def _send(self, websocket, command: str, params: dict[str, Any]) -> None:
        payload = {"id": self._message_id, "cmd": command, "params": params}
        self._message_id += 1
        await websocket.send(json.dumps(payload))


async def print_messages() -> None:
    settings = load_settings()
    feed = KalshiWebSocketFeed(settings)
    async for message in feed.messages(include_cf_benchmark=True):
        print(json.dumps(message, sort_keys=True))


def main() -> None:
    asyncio.run(print_messages())


if __name__ == "__main__":
    main()
