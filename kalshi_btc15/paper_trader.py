from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from .database import MarketSnapshot
from .model import ModelSignal
from .time_features import parse_datetime


Side = Literal["YES", "NO"]
Action = Literal["BUY", "SELL", "SETTLE"]


@dataclass
class Position:
    quantity: float = 0.0
    average_cost: float = 0.0
    lots: list["OpenTradeLot"] = field(default_factory=list)


@dataclass
class OpenTradeLot:
    market_ticker: str
    side: Side
    entry_timestamp: str
    entry_price: float
    entry_price_source: str | None
    quantity: float
    fair_value_estimate_at_entry: float | None
    estimated_edge_at_entry: float | None
    spread_at_entry: float | None
    btc_price: float | None
    distance_from_target: float | None
    seconds_to_expiration: float | None
    volatility_estimate: float | None
    momentum_estimate: float | None
    reason_for_entry: str
    entry_fee: float
    timestamp_utc: str
    timestamp_ny: str
    hour_utc: int
    hour_ny: int
    day_of_week: str
    is_weekend: bool
    market_start_time: str | None
    market_expiration_time: str | None
    time_bucket: str


@dataclass(frozen=True)
class CompletedTrade:
    side: Side
    market_ticker: str
    entry_timestamp: str
    exit_timestamp: str
    entry_price: float
    exit_price: float
    entry_price_source: str | None
    exit_price_source: str | None
    quantity: float
    fair_value_estimate_at_entry: float | None
    fair_value_estimate_at_exit: float | None
    estimated_edge_at_entry: float | None
    estimated_edge_at_exit: float | None
    spread_at_entry: float | None
    spread_at_exit: float | None
    btc_price: float | None
    distance_from_target: float | None
    seconds_to_expiration: float | None
    seconds_to_expiration_at_entry: float | None
    seconds_to_expiration_at_exit: float | None
    volatility_estimate: float | None
    momentum_estimate: float | None
    reason_for_entry: str
    reason_for_exit: str
    held_to_settlement: bool
    final_settlement_result: str | None
    gross_pnl: float
    entry_fee: float
    exit_fee: float
    estimated_fees: float
    net_pnl: float
    status: str
    timestamp_utc: str
    timestamp_ny: str
    hour_utc: int
    hour_ny: int
    day_of_week: str
    is_weekend: bool
    market_start_time: str | None
    market_expiration_time: str | None
    time_bucket: str


@dataclass(frozen=True)
class PaperTrade:
    timestamp_utc: str
    timestamp_ny: str
    hour_utc: int
    hour_ny: int
    day_of_week: str
    is_weekend: bool
    market_start_time: str | None
    market_expiration_time: str | None
    seconds_to_expiration: float | None
    time_bucket: str
    market_ticker: str
    side: Side
    action: Action
    quantity: float
    price: float
    cash_after: float
    realized_pnl: float
    reason: str
    timestamp: str | None = None


@dataclass
class PaperTrader:
    starting_cash: float
    trade_quantity: float = 1.0
    entry_edge: float = 0.03
    exit_edge: float = 0.005
    max_position_per_market: float = 5.0
    max_spread: float = 0.08
    taker_fee_rate: float = 0.07
    cooldown_seconds: float = 30.0
    max_trades_per_market: int = 2
    min_gross_edge: float = 0.03
    min_net_edge_after_fees: float = 0.02
    min_expected_profit_after_fees: float = 0.01
    min_hold_seconds: float = 10.0
    min_exit_gross_profit: float = 0.03
    exit_only_if_net_profitable: bool = True
    max_hold_seconds: float = 180.0
    stop_loss_net: float = -0.05
    min_seconds_to_expiration: float | None = None
    max_seconds_to_expiration: float | None = None
    exclude_first_seconds_of_market: float = 0.0
    cash: float = field(init=False)
    positions: dict[tuple[str, Side], Position] = field(default_factory=dict)
    trades_per_market: dict[str, int] = field(default_factory=dict)
    last_exit_time_by_market: dict[str, str] = field(default_factory=dict)
    trades: list[PaperTrade] = field(default_factory=list)
    completed_trades: list[CompletedTrade] = field(default_factory=list)
    skipped_missing_data: int = 0
    skipped_wide_spread: int = 0
    skipped_already_in_position: int = 0
    skipped_cooldown_active: int = 0
    skipped_max_trades_per_market: int = 0
    skipped_expected_net_edge_too_small: int = 0
    skipped_expected_fees_killed_edge: int = 0
    skipped_min_seconds_to_expiration: int = 0
    skipped_max_seconds_to_expiration: int = 0
    skipped_exclude_first_seconds_of_market: int = 0
    exited_net_profitable: int = 0
    exited_stop_loss: int = 0
    exited_max_hold: int = 0

    def __post_init__(self) -> None:
        self.cash = self.starting_cash

    def step(self, snapshot: MarketSnapshot, signal: ModelSignal) -> list[PaperTrade]:
        trades: list[PaperTrade] = []
        settlement = _settlement_from_snapshot(snapshot)
        if snapshot.seconds_to_expiration is not None and snapshot.seconds_to_expiration <= 0 and settlement:
            final_result, yes_settlement_price = settlement
            for side in ("YES", "NO"):
                position = self.positions.get((snapshot.market_ticker, side), Position())
                if position.quantity <= 0:
                    continue
                settlement_price = yes_settlement_price if side == "YES" else 1.0 - yes_settlement_price
                trade = self.settle(
                    snapshot,
                    side,
                    settlement_price,
                    reason="market_settlement",
                    final_settlement_result=final_result,
                    signal=signal,
                )
                if trade:
                    trades.append(trade)
            return trades

        yes_quote = self._quote_context(snapshot, "YES")
        no_quote = self._quote_context(snapshot, "NO")

        yes_position = self.positions.get((snapshot.market_ticker, "YES"), Position())
        if yes_position.quantity > 0 and yes_quote:
            exit_reason = self._exit_reason(snapshot, "YES", yes_position, signal, yes_quote)
            if exit_reason:
                trade = self.sell(snapshot, "YES", yes_position.quantity, signal, reason=exit_reason)
                if trade:
                    trades.append(trade)

        no_position = self.positions.get((snapshot.market_ticker, "NO"), Position())
        if no_position.quantity > 0 and no_quote:
            exit_reason = self._exit_reason(snapshot, "NO", no_position, signal, no_quote)
            if exit_reason:
                trade = self.sell(snapshot, "NO", no_position.quantity, signal, reason=exit_reason)
                if trade:
                    trades.append(trade)

        yes_edge = (signal.fair_value_yes - yes_quote["ask"]) if yes_quote else None
        no_edge = (signal.fair_value_no - no_quote["ask"]) if no_quote else None

        if yes_edge is not None and yes_edge >= self.min_gross_edge:
            trade = self.buy(snapshot, "YES", self.trade_quantity, signal, reason="edge_threshold_met")
            if trade:
                trades.append(trade)
        elif no_edge is not None and no_edge >= self.min_gross_edge:
            trade = self.buy(snapshot, "NO", self.trade_quantity, signal, reason="edge_threshold_met")
            if trade:
                trades.append(trade)

        return trades

    def buy(
        self,
        snapshot: MarketSnapshot,
        side: Side,
        quantity: float,
        signal: ModelSignal | None = None,
        reason: str = "manual",
    ) -> PaperTrade | None:
        quote = self._quote_context(snapshot, side)
        if quote is None:
            return None
        entry_time_reason = self._entry_time_filter_reason(snapshot)
        if entry_time_reason == "min_seconds_to_expiration":
            self.skipped_min_seconds_to_expiration += 1
            return None
        if entry_time_reason == "max_seconds_to_expiration":
            self.skipped_max_seconds_to_expiration += 1
            return None
        if entry_time_reason == "exclude_first_seconds_of_market":
            self.skipped_exclude_first_seconds_of_market += 1
            return None
        if not self._can_enter_market(snapshot):
            return None
        entry_filter_reason = self._entry_filter_reason(side, quantity, signal, quote)
        if entry_filter_reason == "expected_net_edge_too_small":
            self.skipped_expected_net_edge_too_small += 1
            return None
        if entry_filter_reason == "expected_fees_killed_edge":
            self.skipped_expected_fees_killed_edge += 1
            return None
        price = quote["ask"]
        key = (snapshot.market_ticker, side)
        position = self.positions.setdefault(key, Position())
        if position.quantity + quantity > self.max_position_per_market:
            return None
        fee = self._estimate_fee(quantity, price)
        cost = price * quantity + fee
        if cost > self.cash:
            return None
        new_quantity = position.quantity + quantity
        position.average_cost = ((position.average_cost * position.quantity) + (price * quantity)) / new_quantity
        position.quantity = new_quantity
        position.lots.append(
            OpenTradeLot(
                market_ticker=snapshot.market_ticker,
                side=side,
                entry_timestamp=snapshot.timestamp_utc,
                entry_price=price,
                entry_price_source=quote["ask_source"],
                quantity=quantity,
                fair_value_estimate_at_entry=_fair_value_for_side(signal, side),
                estimated_edge_at_entry=_edge_for_side(signal, side, price),
                spread_at_entry=quote["spread"],
                btc_price=snapshot.underlying_price,
                distance_from_target=_distance_from_target(snapshot),
                seconds_to_expiration=snapshot.seconds_to_expiration,
                volatility_estimate=_metadata_float(signal, "recent_volatility"),
                momentum_estimate=_metadata_float(signal, "momentum"),
                reason_for_entry=reason,
                entry_fee=fee,
                timestamp_utc=snapshot.timestamp_utc,
                timestamp_ny=snapshot.timestamp_ny,
                hour_utc=snapshot.hour_utc,
                hour_ny=snapshot.hour_ny,
                day_of_week=snapshot.day_of_week,
                is_weekend=snapshot.is_weekend,
                market_start_time=snapshot.market_start_time,
                market_expiration_time=snapshot.market_expiration_time,
                time_bucket=snapshot.time_bucket,
            )
        )
        self.cash -= cost
        self.trades_per_market[snapshot.market_ticker] = self.trades_per_market.get(snapshot.market_ticker, 0) + 1
        return self._record(snapshot, side, "BUY", quantity, price, 0.0, reason)

    def sell(
        self,
        snapshot: MarketSnapshot,
        side: Side,
        quantity: float,
        signal: ModelSignal | None = None,
        reason: str = "manual",
    ) -> PaperTrade | None:
        quote = self._quote_context(snapshot, side)
        if quote is None:
            return None
        return self._exit(snapshot, side, quantity, quote["bid"], "SELL", reason, signal, quote)

    def settle(
        self,
        snapshot: MarketSnapshot,
        side: Side,
        settlement_price: float,
        reason: str = "settlement",
        final_settlement_result: str | None = None,
        signal: ModelSignal | None = None,
    ) -> PaperTrade | None:
        position = self.positions.get((snapshot.market_ticker, side))
        if not position or position.quantity <= 0:
            return None
        return self._exit(
            snapshot,
            side,
            position.quantity,
            settlement_price,
            "SETTLE",
            reason,
            signal,
            quote=None,
            final_settlement_result=final_settlement_result,
        )

    def mark_to_market_equity(self, snapshot: MarketSnapshot) -> float:
        equity = self.cash
        for (ticker, side), position in self.positions.items():
            if ticker != snapshot.market_ticker or position.quantity <= 0:
                continue
            bid = snapshot.yes_bid if side == "YES" else snapshot.no_bid
            equity += position.quantity * (bid if bid is not None else position.average_cost)
        return equity

    def _exit(
        self,
        snapshot: MarketSnapshot,
        side: Side,
        quantity: float,
        price: float,
        action: Action,
        reason: str,
        signal: ModelSignal | None,
        quote: dict[str, float] | None,
        final_settlement_result: str | None = None,
    ) -> PaperTrade | None:
        key = (snapshot.market_ticker, side)
        position = self.positions.get(key)
        if not position or position.quantity <= 0:
            return None
        quantity = min(quantity, position.quantity)
        realized = (price - position.average_cost) * quantity
        fee = 0.0 if action == "SETTLE" else self._estimate_fee(quantity, price)
        position.quantity -= quantity
        self.cash += price * quantity - fee
        self._complete_lots(
            position,
            snapshot,
            side,
            quantity,
            price,
            action,
            reason,
            signal,
            quote,
            fee,
            final_settlement_result,
        )
        if position.quantity <= 1e-9:
            position.quantity = 0.0
            position.average_cost = 0.0
            position.lots.clear()
        if not self._has_open_position_for_market(snapshot.market_ticker):
            self.last_exit_time_by_market[snapshot.market_ticker] = snapshot.timestamp_utc
        return self._record(snapshot, side, action, quantity, price, realized, reason)

    def _complete_lots(
        self,
        position: Position,
        snapshot: MarketSnapshot,
        side: Side,
        quantity: float,
        exit_price: float,
        action: Action,
        reason: str,
        signal: ModelSignal | None,
        quote: dict[str, float] | None,
        exit_fee: float,
        final_settlement_result: str | None,
    ) -> None:
        remaining = quantity
        while remaining > 1e-9 and position.lots:
            lot = position.lots[0]
            close_quantity = min(remaining, lot.quantity)
            fee_share = exit_fee * (close_quantity / quantity) if quantity else 0.0
            entry_fee_share = lot.entry_fee * (close_quantity / lot.quantity) if lot.quantity else 0.0
            gross_pnl = (exit_price - lot.entry_price) * close_quantity
            total_fees = entry_fee_share + fee_share
            self.completed_trades.append(
                CompletedTrade(
                    side=side,
                    market_ticker=snapshot.market_ticker,
                    entry_timestamp=lot.entry_timestamp,
                    exit_timestamp=snapshot.timestamp_utc,
                    entry_price=lot.entry_price,
                    exit_price=exit_price,
                    entry_price_source=lot.entry_price_source,
                    exit_price_source="settlement" if action == "SETTLE" else (quote["bid_source"] if quote else None),
                    quantity=close_quantity,
                    fair_value_estimate_at_entry=lot.fair_value_estimate_at_entry,
                    fair_value_estimate_at_exit=_fair_value_for_side(signal, side),
                    estimated_edge_at_entry=lot.estimated_edge_at_entry,
                    estimated_edge_at_exit=_edge_for_side(signal, side, exit_price),
                    spread_at_entry=lot.spread_at_entry,
                    spread_at_exit=quote["spread"] if quote else None,
                    btc_price=snapshot.underlying_price if snapshot.underlying_price is not None else lot.btc_price,
                    distance_from_target=_distance_from_target(snapshot),
                    seconds_to_expiration=lot.seconds_to_expiration,
                    seconds_to_expiration_at_entry=lot.seconds_to_expiration,
                    seconds_to_expiration_at_exit=snapshot.seconds_to_expiration,
                    volatility_estimate=_metadata_float(signal, "recent_volatility") or lot.volatility_estimate,
                    momentum_estimate=_metadata_float(signal, "momentum") or lot.momentum_estimate,
                    reason_for_entry=lot.reason_for_entry,
                    reason_for_exit=reason,
                    held_to_settlement=action == "SETTLE",
                    final_settlement_result=final_settlement_result,
                    gross_pnl=gross_pnl,
                    entry_fee=entry_fee_share,
                    exit_fee=fee_share,
                    estimated_fees=total_fees,
                    net_pnl=gross_pnl - total_fees,
                    status="closed_settled" if action == "SETTLE" else "closed_exited",
                    timestamp_utc=snapshot.timestamp_utc,
                    timestamp_ny=snapshot.timestamp_ny,
                    hour_utc=snapshot.hour_utc,
                    hour_ny=snapshot.hour_ny,
                    day_of_week=snapshot.day_of_week,
                    is_weekend=snapshot.is_weekend,
                    market_start_time=snapshot.market_start_time,
                    market_expiration_time=snapshot.market_expiration_time,
                    time_bucket=snapshot.time_bucket,
                )
            )
            lot.quantity -= close_quantity
            remaining -= close_quantity
            if lot.quantity <= 1e-9:
                position.lots.pop(0)

    def _record(
        self,
        snapshot: MarketSnapshot,
        side: Side,
        action: Action,
        quantity: float,
        price: float,
        realized_pnl: float,
        reason: str,
    ) -> PaperTrade:
        trade = PaperTrade(
            timestamp_utc=snapshot.timestamp_utc,
            timestamp_ny=snapshot.timestamp_ny,
            hour_utc=snapshot.hour_utc,
            hour_ny=snapshot.hour_ny,
            day_of_week=snapshot.day_of_week,
            is_weekend=snapshot.is_weekend,
            market_start_time=snapshot.market_start_time,
            market_expiration_time=snapshot.market_expiration_time,
            seconds_to_expiration=snapshot.seconds_to_expiration,
            time_bucket=snapshot.time_bucket,
            market_ticker=snapshot.market_ticker,
            side=side,
            action=action,
            quantity=quantity,
            price=price,
            cash_after=self.cash,
            realized_pnl=realized_pnl,
            reason=reason,
            timestamp=snapshot.timestamp_utc,
        )
        self.trades.append(trade)
        return trade

    def _quote_context(self, snapshot: MarketSnapshot, side: Side) -> dict[str, Any] | None:
        bid = snapshot.yes_bid if side == "YES" else snapshot.no_bid
        ask = snapshot.yes_ask if side == "YES" else snapshot.no_ask
        bid_source = snapshot.yes_bid_source if side == "YES" else snapshot.no_bid_source
        ask_source = snapshot.yes_ask_source if side == "YES" else snapshot.no_ask_source
        if bid is None or ask is None:
            self.skipped_missing_data += 1
            return None
        spread = ask - bid
        if spread < 0 or spread > self.max_spread:
            self.skipped_wide_spread += 1
            return None
        return {
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "bid_source": bid_source or "unknown",
            "ask_source": ask_source or "unknown",
        }

    def _can_enter_market(self, snapshot: MarketSnapshot) -> bool:
        if self._has_open_position_for_market(snapshot.market_ticker):
            self.skipped_already_in_position += 1
            return False
        if self.trades_per_market.get(snapshot.market_ticker, 0) >= self.max_trades_per_market:
            self.skipped_max_trades_per_market += 1
            return False
        last_exit = parse_datetime(self.last_exit_time_by_market.get(snapshot.market_ticker))
        current_time = parse_datetime(snapshot.timestamp_utc)
        if last_exit and current_time:
            elapsed = (current_time - last_exit).total_seconds()
            if elapsed < self.cooldown_seconds:
                self.skipped_cooldown_active += 1
                return False
        return True

    def _has_open_position_for_market(self, market_ticker: str) -> bool:
        return any(
            ticker == market_ticker and position.quantity > 1e-9
            for (ticker, _side), position in self.positions.items()
        )

    def _entry_filter_reason(
        self,
        side: Side,
        quantity: float,
        signal: ModelSignal | None,
        quote: dict[str, Any],
    ) -> str | None:
        fair_value = _fair_value_for_side(signal, side)
        if fair_value is None:
            return "expected_net_edge_too_small"
        gross_edge = fair_value - quote["ask"]
        if gross_edge < self.min_gross_edge:
            return "expected_net_edge_too_small"
        entry_fee = self._estimate_fee(quantity, quote["ask"])
        expected_exit_fee = self._estimate_fee(quantity, fair_value)
        expected_profit_after_fees = (gross_edge * quantity) - entry_fee - expected_exit_fee
        expected_net_edge = expected_profit_after_fees / quantity if quantity else 0.0
        if (
            expected_net_edge < self.min_net_edge_after_fees
            or expected_profit_after_fees < self.min_expected_profit_after_fees
        ):
            return "expected_fees_killed_edge"
        return None

    def _entry_time_filter_reason(self, snapshot: MarketSnapshot) -> str | None:
        seconds_to_expiration = snapshot.seconds_to_expiration
        if self.min_seconds_to_expiration is not None:
            if seconds_to_expiration is None or seconds_to_expiration < self.min_seconds_to_expiration:
                return "min_seconds_to_expiration"
        if self.max_seconds_to_expiration is not None:
            if seconds_to_expiration is None or seconds_to_expiration > self.max_seconds_to_expiration:
                return "max_seconds_to_expiration"
        if self.exclude_first_seconds_of_market > 0:
            seconds_since_open = _seconds_since_market_open(snapshot)
            if seconds_since_open is None or seconds_since_open < self.exclude_first_seconds_of_market:
                return "exclude_first_seconds_of_market"
        return None

    def _exit_reason(
        self,
        snapshot: MarketSnapshot,
        side: Side,
        position: Position,
        signal: ModelSignal,
        quote: dict[str, Any],
    ) -> str | None:
        hold_seconds = _position_hold_seconds(position, snapshot)
        exit_estimate = self._exit_pnl_estimate(position, quote["bid"])
        fair_value = _fair_value_for_side(signal, side)
        edge_closed = fair_value is not None and fair_value - quote["bid"] <= self.exit_edge

        if exit_estimate["net_pnl"] <= self.stop_loss_net:
            self.exited_stop_loss += 1
            return "stop_loss"
        if hold_seconds is not None and hold_seconds >= self.max_hold_seconds:
            self.exited_max_hold += 1
            return "max_hold"
        if not edge_closed:
            return None
        if hold_seconds is not None and hold_seconds < self.min_hold_seconds:
            return None
        if exit_estimate["gross_pnl"] < self.min_exit_gross_profit:
            return None
        if self.exit_only_if_net_profitable and exit_estimate["net_pnl"] <= 0:
            return None
        self.exited_net_profitable += 1
        return f"{side.lower()}_edge_closed_net_profitable"

    def _exit_pnl_estimate(self, position: Position, exit_price: float) -> dict[str, float]:
        quantity = sum(lot.quantity for lot in position.lots)
        gross_pnl = sum((exit_price - lot.entry_price) * lot.quantity for lot in position.lots)
        entry_fees = sum(lot.entry_fee for lot in position.lots)
        exit_fee = self._estimate_fee(quantity, exit_price)
        return {
            "gross_pnl": gross_pnl,
            "entry_fees": entry_fees,
            "exit_fee": exit_fee,
            "net_pnl": gross_pnl - entry_fees - exit_fee,
        }

    def _estimate_fee(self, quantity: float, price: float) -> float:
        raw_fee = self.taker_fee_rate * quantity * price * (1.0 - price)
        if raw_fee <= 0:
            return 0.0
        return math.ceil(raw_fee * 100.0) / 100.0


def _fair_value_for_side(signal: ModelSignal | None, side: Side) -> float | None:
    if signal is None:
        return None
    return signal.fair_value_yes if side == "YES" else signal.fair_value_no


def _edge_for_side(signal: ModelSignal | None, side: Side, execution_price: float) -> float | None:
    fair_value = _fair_value_for_side(signal, side)
    if fair_value is None:
        return None
    return fair_value - execution_price


def _metadata_float(signal: ModelSignal | None, name: str) -> float | None:
    if signal is None:
        return None
    return getattr(signal, name, None)


def _distance_from_target(snapshot: MarketSnapshot) -> float | None:
    if snapshot.underlying_price is None or snapshot.target_price is None:
        return None
    return snapshot.underlying_price - snapshot.target_price


def _position_hold_seconds(position: Position, snapshot: MarketSnapshot) -> float | None:
    if not position.lots:
        return None
    entry_time = parse_datetime(position.lots[0].entry_timestamp)
    current_time = parse_datetime(snapshot.timestamp_utc)
    if not entry_time or not current_time:
        return None
    return (current_time - entry_time).total_seconds()


def _seconds_since_market_open(snapshot: MarketSnapshot) -> float | None:
    start_time = parse_datetime(snapshot.market_start_time)
    current_time = parse_datetime(snapshot.timestamp_utc)
    if not start_time or not current_time:
        return None
    return (current_time - start_time).total_seconds()


def _settlement_from_snapshot(snapshot: MarketSnapshot) -> tuple[str, float] | None:
    raw = snapshot.raw_market_json or {}
    settlement_value = raw.get("settlement_value_dollars")
    if settlement_value not in (None, ""):
        try:
            yes_price = float(settlement_value)
        except (TypeError, ValueError):
            yes_price = None
        if yes_price is not None:
            result = "YES" if yes_price >= 0.5 else "NO"
            return result, max(0.0, min(1.0, yes_price))

    result = str(raw.get("result") or raw.get("expiration_value") or "").strip().lower()
    if result in {"yes", "y", "true", "1"}:
        return "YES", 1.0
    if result in {"no", "n", "false", "0"}:
        return "NO", 0.0
    return None
