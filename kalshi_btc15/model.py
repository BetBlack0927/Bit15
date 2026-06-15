from __future__ import annotations

import math
import statistics
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Deque

from .database import MarketSnapshot


@dataclass(frozen=True)
class ModelSignal:
    fair_value_yes: float
    fair_value_no: float
    distance_from_target: float | None
    recent_volatility: float
    momentum: float
    method: str


class FairValueModel:
    """Simple BTC 15-minute fair-value model.

    If the collector has a CF Benchmarks/BTC reference price, the model prices
    YES as the probability that BTC finishes above the target under a short-run
    normal approximation. Without an underlying price, it falls back to market
    mid-price momentum, which is useful for backtests on quote-only snapshots.
    """

    def __init__(self, history_size: int = 180, momentum_lookback: int = 15):
        self.history_size = history_size
        self.momentum_lookback = momentum_lookback
        self._underlying_history: dict[str, Deque[float]] = defaultdict(lambda: deque(maxlen=history_size))
        self._mid_history: dict[str, Deque[float]] = defaultdict(lambda: deque(maxlen=history_size))

    def update(self, snapshot: MarketSnapshot) -> ModelSignal:
        ticker = snapshot.market_ticker
        mid = snapshot.mid_yes
        if mid is not None:
            self._mid_history[ticker].append(mid)
        if snapshot.underlying_price is not None:
            self._underlying_history[ticker].append(snapshot.underlying_price)

        if snapshot.underlying_price is not None and snapshot.target_price is not None:
            return self._underlying_signal(snapshot)
        return self._quote_signal(snapshot)

    def _underlying_signal(self, snapshot: MarketSnapshot) -> ModelSignal:
        ticker = snapshot.market_ticker
        prices = list(self._underlying_history[ticker])
        diffs = [b - a for a, b in zip(prices, prices[1:])]
        volatility = statistics.pstdev(diffs) if len(diffs) >= 2 else max(snapshot.target_price or 1, 1) * 0.00005
        volatility = max(volatility, max(snapshot.target_price or 1, 1) * 0.00002)
        momentum = self._momentum(prices)
        seconds = max(snapshot.seconds_to_expiration or 1.0, 1.0)
        distance = (snapshot.underlying_price or 0.0) - (snapshot.target_price or 0.0)

        expected_move = volatility * math.sqrt(seconds)
        z_score = (distance + 0.25 * momentum) / expected_move if expected_move > 0 else 0.0
        fair_yes = self._normal_cdf(z_score)
        fair_yes = self._clip(fair_yes)
        return ModelSignal(
            fair_value_yes=fair_yes,
            fair_value_no=1.0 - fair_yes,
            distance_from_target=distance,
            recent_volatility=volatility,
            momentum=momentum,
            method="underlying_normal",
        )

    def _quote_signal(self, snapshot: MarketSnapshot) -> ModelSignal:
        ticker = snapshot.market_ticker
        mids = list(self._mid_history[ticker])
        mid = snapshot.mid_yes
        if mid is None:
            mid = 0.5
        volatility = statistics.pstdev([b - a for a, b in zip(mids, mids[1:])]) if len(mids) >= 3 else 0.01
        momentum = self._momentum(mids)
        seconds = max(snapshot.seconds_to_expiration or 1.0, 1.0)
        time_weight = min(1.0, 120.0 / seconds)
        fair_yes = self._clip(mid + 0.5 * momentum * time_weight)
        return ModelSignal(
            fair_value_yes=fair_yes,
            fair_value_no=1.0 - fair_yes,
            distance_from_target=None,
            recent_volatility=volatility,
            momentum=momentum,
            method="quote_mid_momentum",
        )

    def _momentum(self, values: list[float]) -> float:
        if len(values) <= self.momentum_lookback:
            return 0.0
        return values[-1] - values[-1 - self.momentum_lookback]

    @staticmethod
    def _normal_cdf(value: float) -> float:
        return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))

    @staticmethod
    def _clip(value: float) -> float:
        return min(0.99, max(0.01, value))
