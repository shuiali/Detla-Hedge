"""
core/order_book.py — Delta-Grid Dynamic Hedge System

Simulates resting order book fills in a discrete-event backtester.
No actual exchange calls. Models maker vs taker fill logic.

Fill model:
  - LIMIT SELL (entry):  fills when current_price <= order.price  (maker)
  - LIMIT BUY (TP/SL):  fills when current_price <= order.price  (maker)
  - BOUNCE BUY (TP):    REVERSAL-ONLY fill — two-phase:
                          Phase 1: price falls BELOW order.price  → arm the order
                          Phase 2: price rises BACK TO order.price → fill (bounce)
                        This ensures TPs only fire on a price bounce, not on the
                        initial downward pass through the level.
  - MARKET order:        fills immediately at current price       (taker)
  - IOC (gap fallback):  fills immediately at current price       (taker, same as MARKET in sim)
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Optional
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config


# ─────────────────────────────────────────────────────────────
# Data structures
# ─────────────────────────────────────────────────────────────

@dataclass
class Order:
    """A resting or immediate order."""
    order_id: int
    side: str           # 'buy' or 'sell'
    order_type: str     # 'limit', 'market', 'ioc', 'bounce'
    price: float        # limit/bounce price (ignored for market/ioc)
    size: float         # SOL quantity
    level_idx: int      # which HedgeLevel this belongs to
    tag: str = ""       # 'entry', 'tp1'..'tp5', 'sl_emergency', 'ceiling'
    # bounce-order state: True once price has crossed below the TP level
    bounce_armed: bool = False

    @property
    def is_maker(self) -> bool:
        return self.order_type in ("limit", "bounce")

    @property
    def fee_rate(self) -> float:
        return config.MAKER_FEE if self.is_maker else config.TAKER_FEE


@dataclass
class Fill:
    """Record of an executed order."""
    order_id: int
    side: str
    order_type: str
    fill_price: float
    size: float
    fee: float          # USDC fee paid
    level_idx: int
    tag: str = ""
    bar_idx: int = 0    # which simulation bar this occurred on
    price_at_fill: float = 0.0  # price that triggered fill

    @property
    def is_maker(self) -> bool:
        return self.order_type in ("limit", "bounce")

    @property
    def notional(self) -> float:
        return self.size * self.fill_price


# ─────────────────────────────────────────────────────────────
# OrderBook
# ─────────────────────────────────────────────────────────────

class OrderBook:
    """
    Manages all resting orders and processes fills on each price tick.

    Fill rules:
      LIMIT SELL fills when current_price <= order.price
        (entry fills as price falls to the level)
      LIMIT BUY  fills when current_price <= order.price
        (TP and SL fills as price falls to/below the buy price)
      MARKET / IOC fills immediately at current_price (taker fee)
    """

    def __init__(self):
        self._orders: List[Order] = []
        self._fills: List[Fill] = []
        self._order_counter: int = 0
        self._bar_idx: int = 0

    # ─── order management ────────────────────────────────────

    def _new_id(self) -> int:
        self._order_counter += 1
        return self._order_counter

    def place_limit_sell(
        self, price: float, size: float, level_idx: int, tag: str = "entry"
    ) -> int:
        """Post a resting maker limit sell order."""
        oid = self._new_id()
        self._orders.append(Order(oid, "sell", "limit", price, size, level_idx, tag))
        return oid

    def place_limit_buy(
        self, price: float, size: float, level_idx: int, tag: str = "tp"
    ) -> int:
        """Post a resting maker limit buy order (TP or ceiling close).
        Fills immediately when current_price <= price (normal downward-pass fill).
        """
        oid = self._new_id()
        self._orders.append(Order(oid, "buy", "limit", price, size, level_idx, tag))
        return oid


    def place_stop_buy(
        self, price: float, size: float, level_idx: int, tag: str = "sl_regular"
    ) -> int:
        """Post a resting STOP buy order (regular SL).
        Fills when current_price >= price.
        """
        oid = self._new_id()
        self._orders.append(Order(oid, "buy", "stop", price, size, level_idx, tag))
        return oid

    def place_stop_sell(
        self, price: float, size: float, level_idx: int, tag: str = "sl_regular"
    ) -> int:
        """Post a resting STOP sell order. Fills when current_price >= price."""
        oid = self._new_id()
        self._orders.append(Order(oid, "sell", "stop", price, size, level_idx, tag))
        return oid

    def place_bounce_buy(
        self, price: float, size: float, level_idx: int, tag: str = "tp"
    ) -> int:
        """Post a reversal-only buy.

        It arms after price trades below `price`, then fills when price bounces
        back to or above `price`.
        """
        oid = self._new_id()
        self._orders.append(Order(oid, "buy", "bounce", price, size, level_idx, tag))
        return oid

    def place_market_buy(
        self, size: float, level_idx: int, current_price: float, tag: str = "sl_emergency"
    ) -> Fill:
        """Execute an immediate taker market buy (emergency SL or gap fallback)."""
        oid = self._new_id()
        fee = size * current_price * config.TAKER_FEE
        fill = Fill(
            order_id=oid,
            side="buy",
            order_type="market",
            fill_price=current_price,
            size=size,
            fee=fee,
            level_idx=level_idx,
            tag=tag,
            bar_idx=self._bar_idx,
            price_at_fill=current_price,
        )
        self._fills.append(fill)
        return fill

    def place_market_sell(
        self, size: float, level_idx: int, current_price: float, tag: str = "entry_taker"
    ) -> Fill:
        """Execute an immediate taker market sell (gap fallback entry)."""
        oid = self._new_id()
        fee = size * current_price * config.TAKER_FEE
        fill = Fill(
            order_id=oid,
            side="sell",
            order_type="market",
            fill_price=current_price,
            size=size,
            fee=fee,
            level_idx=level_idx,
            tag=tag,
            bar_idx=self._bar_idx,
            price_at_fill=current_price,
        )
        self._fills.append(fill)
        return fill

    def cancel_order(self, order_id: int) -> bool:
        """Cancel a resting order by ID. Returns True if found and cancelled."""
        before = len(self._orders)
        self._orders = [o for o in self._orders if o.order_id != order_id]
        return len(self._orders) < before

    def cancel_orders_for_level(self, level_idx: int, tags: Optional[List[str]] = None) -> List[int]:
        """Cancel all orders for a given level (optionally filtered by tags)."""
        cancelled_ids = []
        remaining = []
        for o in self._orders:
            if o.level_idx == level_idx and (tags is None or o.tag in tags):
                cancelled_ids.append(o.order_id)
            else:
                remaining.append(o)
        self._orders = remaining
        return cancelled_ids

    def get_order(self, order_id: int) -> Optional[Order]:
        for o in self._orders:
            if o.order_id == order_id:
                return o
        return None

    def get_orders_for_level(self, level_idx: int) -> List[Order]:
        return [o for o in self._orders if o.level_idx == level_idx]

    # ─── tick processing ─────────────────────────────────────

    def process_tick(self, current_price: float) -> List[Fill]:
        """
        Check all resting orders against current_price.
        Returns list of fills that occurred this tick.

        Fill rules:
          LIMIT SELL:  fills when current_price <= order.price  (maker entry)
          LIMIT BUY:   fills when current_price <= order.price  (immediate TP, ceiling)
          BOUNCE BUY:  2-phase reversal fill:
                         1. arm when current_price < order.price
                         2. fill when bounce_armed AND current_price >= order.price
        """
        self._bar_idx += 1
        fills_this_tick: List[Fill] = []
        remaining_orders: List[Order] = []

        for order in self._orders:
            filled = False

            if order.order_type == "limit":
                if order.side == "sell" and current_price <= order.price:
                    # Entry filled at the pre-posted grid line.
                    fee = order.size * order.price * config.MAKER_FEE
                    fill = Fill(
                        order_id=order.order_id,
                        side="sell",
                        order_type="limit",
                        fill_price=order.price,
                        size=order.size,
                        fee=fee,
                        level_idx=order.level_idx,
                        tag=order.tag,
                        bar_idx=self._bar_idx,
                        price_at_fill=current_price,
                    )
                    fills_this_tick.append(fill)
                    self._fills.append(fill)
                    filled = True

                elif order.side == "buy" and current_price <= order.price:
                    # Limit TP or ceiling close filled — maker (immediate downward pass)
                    fee = order.size * order.price * config.MAKER_FEE
                    fill = Fill(
                        order_id=order.order_id,
                        side="buy",
                        order_type="limit",
                        fill_price=order.price,
                        size=order.size,
                        fee=fee,
                        level_idx=order.level_idx,
                        tag=order.tag,
                        bar_idx=self._bar_idx,
                        price_at_fill=current_price,
                    )
                    fills_this_tick.append(fill)
                    self._fills.append(fill)
                    filled = True

            elif order.order_type == "stop":
                if order.side == "buy" and current_price >= order.price:
                    fee = order.size * current_price * config.TAKER_FEE
                    fill = Fill(
                        order_id=order.order_id,
                        side="buy",
                        order_type="stop",
                        fill_price=current_price,
                        size=order.size,
                        fee=fee,
                        level_idx=order.level_idx,
                        tag=order.tag,
                        bar_idx=self._bar_idx,
                        price_at_fill=current_price,
                    )
                    fills_this_tick.append(fill)
                    self._fills.append(fill)
                    filled = True

                elif order.side == "sell" and current_price >= order.price:
                    fee = order.size * current_price * config.TAKER_FEE
                    fill = Fill(
                        order_id=order.order_id,
                        side="sell",
                        order_type="stop",
                        fill_price=current_price,
                        size=order.size,
                        fee=fee,
                        level_idx=order.level_idx,
                        tag=order.tag,
                        bar_idx=self._bar_idx,
                        price_at_fill=current_price,
                    )
                    fills_this_tick.append(fill)
                    self._fills.append(fill)
                    filled = True

            elif order.order_type == "bounce" and order.side == "buy":
                if not order.bounce_armed and current_price < order.price:
                    order.bounce_armed = True
                if order.bounce_armed and current_price >= order.price:
                    fee = order.size * order.price * config.MAKER_FEE
                    fill = Fill(
                        order_id=order.order_id,
                        side="buy",
                        order_type="bounce",
                        fill_price=order.price,
                        size=order.size,
                        fee=fee,
                        level_idx=order.level_idx,
                        tag=order.tag,
                        bar_idx=self._bar_idx,
                        price_at_fill=current_price,
                    )
                    fills_this_tick.append(fill)
                    self._fills.append(fill)
                    filled = True

            if not filled:
                remaining_orders.append(order)

        self._orders = remaining_orders
        return fills_this_tick

    # ─── accessors ───────────────────────────────────────────

    @property
    def open_orders(self) -> List[Order]:
        return list(self._orders)

    @property
    def all_fills(self) -> List[Fill]:
        return list(self._fills)

    @property
    def bar_idx(self) -> int:
        return self._bar_idx

    def reset(self) -> None:
        self._orders.clear()
        self._fills.clear()
        self._order_counter = 0
        self._bar_idx = 0
