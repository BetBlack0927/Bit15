from __future__ import annotations

import base64
import datetime as dt
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .config import Settings


class KalshiClientError(RuntimeError):
    pass


class KalshiRestClient:
    """Small wrapper around Kalshi's Trade API v2 market-data endpoints."""

    def __init__(self, settings: Settings, timeout_seconds: float = 10.0):
        self.settings = settings
        self.base_url = settings.rest_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.session = requests.Session()
        self._private_key: rsa.RSAPrivateKey | None = None

    def get_markets(
        self,
        *,
        series_ticker: str | None = None,
        status: str | None = "open",
        limit: int = 100,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "limit": limit,
            "mve_filter": "exclude",
        }
        if series_ticker:
            params["series_ticker"] = series_ticker
        if status:
            params["status"] = status
        if cursor:
            params["cursor"] = cursor
        return self._get("/markets", params=params)

    def iter_markets(self, *, series_ticker: str, status: str | None = "open"):
        cursor: str | None = None
        while True:
            payload = self.get_markets(series_ticker=series_ticker, status=status, cursor=cursor, limit=1000)
            yield from payload.get("markets", [])
            cursor = payload.get("cursor") or None
            if not cursor:
                break

    def get_market(self, ticker: str) -> dict[str, Any]:
        return self._get(f"/markets/{ticker}").get("market", {})

    def get_orderbook(self, ticker: str, depth: int = 0) -> dict[str, Any]:
        params = {"depth": depth} if depth > 0 else None
        return self._get(f"/markets/{ticker}/orderbook", params=params)

    def auth_headers(self, method: str, path: str) -> dict[str, str]:
        if not self.settings.api_key_id or not self.settings.private_key_path:
            raise KalshiClientError("KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH are required for auth")
        private_key = self._load_private_key(self.settings.private_key_path)
        timestamp = str(int(dt.datetime.now(tz=dt.timezone.utc).timestamp() * 1000))
        if path.startswith("/trade-api/"):
            sign_path = path.split("?")[0]
        else:
            sign_path = urlparse(self.base_url + path).path
        signature = self._sign(private_key, timestamp, method.upper(), sign_path)
        return {
            "KALSHI-ACCESS-KEY": self.settings.api_key_id,
            "KALSHI-ACCESS-SIGNATURE": signature,
            "KALSHI-ACCESS-TIMESTAMP": timestamp,
        }

    def _get(self, path: str, params: dict[str, Any] | None = None, authenticated: bool = False) -> dict[str, Any]:
        headers = self.auth_headers("GET", path) if authenticated else None
        try:
            response = self.session.get(
                self.base_url + path,
                params=params,
                headers=headers,
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise KalshiClientError(f"Kalshi GET {path} disconnected or failed: {exc}") from exc
        if response.status_code >= 400:
            raise KalshiClientError(f"Kalshi GET {path} failed: {response.status_code} {response.text[:500]}")
        return response.json()

    def _load_private_key(self, path: Path) -> rsa.RSAPrivateKey:
        if self._private_key is None:
            with path.open("rb") as key_file:
                key = serialization.load_pem_private_key(
                    key_file.read(),
                    password=None,
                    backend=default_backend(),
                )
            if not isinstance(key, rsa.RSAPrivateKey):
                raise KalshiClientError("Kalshi private key must be an RSA private key")
            self._private_key = key
        return self._private_key

    @staticmethod
    def _sign(private_key: rsa.RSAPrivateKey, timestamp: str, method: str, path: str) -> str:
        message = f"{timestamp}{method}{path.split('?')[0]}".encode("utf-8")
        signature = private_key.sign(
            message,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
        return base64.b64encode(signature).decode("utf-8")
