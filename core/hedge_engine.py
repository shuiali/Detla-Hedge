"""
core/hedge_engine.py - Delta-grid hedge engine.

Per-level trailing lock-in model:

- downside entries use each grid level's full allocated size;
- no global target-exposure trimming or ceiling liquidation runs after entry;
- a level becomes bounce-protected after price reaches the next lower level;
- if price bounces back to the level entry, the whole level closes at breakeven
  as a maker-style regular stop;
- if price gaps above the entry line, the remaining short closes as a taker
  emergency stop;
- fully closed levels re-arm only after price resets above their entry band.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
from core.order_book import Fill, OrderBook
from core.pnl_ledger import PnLLedger


class LevelState(Enum):
    WATCHING = "WATCHING"
    ACTIVE = "ACTIVE"


@dataclass
class HedgeLevel:
    """Per-level state container. Position size lives in PnLLedger."""

    idx: int
    entry_price: float
    state: LevelState = LevelState.WATCHING
    entry_order_id: Optional[int] = None
    tp_order_id: Optional[int] = None
    entry_fill_price: float = 0.0
    entry_bar: int = -100

    def reset(self) -> None:
        self.state = LevelState.WATCHING
        self.entry_order_id = None
        self.tp_order_id = None
        self.entry_fill_price = 0.0
        self.entry_bar = -100

    @property
    def label(self) -> str:
        if self.idx < 0:
            return "MIRROR"
        return f"P_{self.idx + 1}"


class HedgeEngine:
    """Delta-grid hedge engine with mirror hedge ratchet."""

    def __init__(self, payoff_curve, order_book: OrderBook, ledger: PnLLedger):
        self.curve = payoff_curve
        self.ob = order_book
        self.ledger = ledger
        self.T = payoff_curve.T
        self.levels: List[HedgeLevel] = self._build_levels()
        self.event_history: List[Dict[str, Any]] = []
        self._bar_idx: int = 0
        self.prev_price: Optional[float] = None
        self._size_tolerance: float = 1e-6

        # Ratchet State variables
        self.HWM: float = float('inf')
        self.last_lock_H: float = 0.0
        self.locked_this_cycle: float = 0.0
        self.mirror_stop_order_id: Optional[int] = None
        self.hedge_credit: List[float] = [0.0 for _ in self.levels]
        self.option_loss_budget: List[float] = self._build_option_loss_budgets()

    def _build_levels(self) -> List[HedgeLevel]:
        levels: List[HedgeLevel] = []
        for i, lvl_dict in enumerate(self.curve.grid_level_dicts):
            p_i = lvl_dict["price"]
            levels.append(HedgeLevel(i, p_i))
        return levels

    def _build_option_loss_budgets(self) -> List[float]:
        budgets: List[float] = []
        previous_price = self.curve.S_peak
        for lvl_dict in self.curve.grid_level_dicts:
            price_delta = max(previous_price - lvl_dict["price"], 1e-8)
            budgets.append(max(lvl_dict["allocated_size"] * price_delta, 1e-8))
            previous_price = lvl_dict["price"]
        return budgets

    def _level_entry_size(self, idx: int) -> float:
        allocated = self.curve.grid_level_dicts[idx]["allocated_size"]
        budget = self.option_loss_budget[idx]
        credit_ratio = min(max(self.hedge_credit[idx] / budget, 0.0), 1.0)
        return max(0.0, allocated * (1.0 - credit_ratio))

    def _post_entry_order(self, lvl: HedgeLevel) -> None:
        exec_size = self._level_entry_size(lvl.idx)
        if exec_size <= self._size_tolerance:
            lvl.entry_order_id = None
            return
        lvl.entry_order_id = self.ob.place_limit_sell(
            lvl.entry_price, exec_size, lvl.idx, tag="entry"
        )

    def _initialize_grid(self, current_price: float):
        """Pre-place entry limit sell orders for all levels below current price."""
        for lvl in self.levels:
            lvl.reset()
            if current_price > lvl.entry_price:
                lvl.state = LevelState.WATCHING
                self._post_entry_order(lvl)

    def step(self, current_price: float, bar_idx: int) -> List[Dict[str, Any]]:
        """Process one price tick through all levels."""
        self._bar_idx = bar_idx
        if self.prev_price is None:
            self.prev_price = current_price
            self._initialize_grid(current_price)

        events_this_tick: List[Dict[str, Any]] = []

        # Process fills
        for fill in self.ob.process_tick(current_price):
            ev = self._handle_fill(fill, current_price)
            if ev:
                events_this_tick.append(ev)

        # Update the dynamic mirror hedge
        mirror_events = self._update_mirror_long(current_price)
        events_this_tick.extend(mirror_events)

        self.event_history.extend(events_this_tick)
        self.prev_price = current_price
        return events_this_tick

    def _handle_fill(self, fill: Fill, current_price: float) -> Optional[Dict]:
        if fill.tag == "mirror_emergency_sl":
            return self._on_mirror_emergency_sl(fill, current_price)

        lvl = self._get_level(fill.level_idx)
        if lvl is None:
            return None
        if fill.tag == "entry":
            return self._on_entry_fill(lvl, fill)
        if fill.tag == "tp":
            return self._on_tp_fill(lvl, fill)
        if fill.tag == "stop_close":
            return self._on_stop_close_fill(lvl, fill)
        return None

    def _on_entry_fill(self, lvl: HedgeLevel, fill: Fill) -> Dict:
        lvl.state = LevelState.ACTIVE
        lvl.entry_fill_price = fill.fill_price
        lvl.entry_bar = self._bar_idx
        lvl.entry_order_id = None

        exec_size = fill.size
        self.ledger.on_entry(
            lvl.idx,
            fill.fill_price,
            exec_size,
            self._bar_idx,
            is_taker=not fill.is_maker,
            current_price=fill.price_at_fill,
        )
        
        # Reversal-only TP at the next lower level. It arms only after price
        # trades below the TP level, then closes on the bounce.
        if lvl.idx + 1 < len(self.levels):
            tp_price = self.levels[lvl.idx + 1].entry_price
        else:
            tp_price = fill.fill_price
        lvl.tp_order_id = self.ob.place_bounce_buy(tp_price, exec_size, lvl.idx, tag="tp")
        
        return self._event("ENTRY_FILL", lvl, fill.fill_price,
                           f"size={exec_size:.4f} @{fill.fill_price:.3f}")

    def _on_tp_fill(self, lvl: HedgeLevel, fill: Fill) -> Dict:
        profit = max(0.0, fill.size * (lvl.entry_fill_price - fill.fill_price))
        self.hedge_credit[lvl.idx] += profit
        self.ledger.on_tp(lvl.idx, fill.fill_price, fill.size, 1, self._bar_idx, current_price=fill.price_at_fill)

        lvl.state = LevelState.WATCHING
        lvl.entry_fill_price = 0.0
        lvl.tp_order_id = None
        self._post_entry_order(lvl)

        return self._event(
            "TP_FILL",
            lvl,
            fill.fill_price,
            f"closed short size={fill.size:.4f} credit={self.hedge_credit[lvl.idx]:.4f}",
        )

    def _on_stop_close_fill(self, lvl: HedgeLevel, fill: Fill) -> Dict:
        self.ledger.on_stop_close(
            lvl.idx,
            fill.fill_price,
            fill.size,
            self._bar_idx,
            is_taker=not fill.is_maker,
            current_price=fill.price_at_fill,
        )
        
        lvl.state = LevelState.WATCHING
        lvl.entry_fill_price = 0.0
        lvl.tp_order_id = None
        
        # Re-post entry limit sell
        self._post_entry_order(lvl)
        
        return self._event("STOP_CLOSE", lvl, fill.fill_price,
                           f"closed short size={fill.size:.4f} @{fill.fill_price:.3f}")

    def _on_mirror_emergency_sl(self, fill: Fill, current_price: float) -> Dict:
        if self.ledger.M > 0.0:
            delta = -min(fill.size, self.ledger.M)
            self.ledger.on_mirror_resize(delta, fill.fill_price, fill.fee, self._bar_idx)

        for pos in list(self.ledger.open_positions.values()):
            close_size = pos.remaining_size
            self.ob.cancel_orders_for_level(pos.level_idx)
            self.ledger.on_stop_close(
                pos.level_idx,
                pos.entry_price,
                close_size,
                self._bar_idx,
                is_taker=False,
                current_price=current_price,
            )
            lvl = self._get_level(pos.level_idx)
            if lvl is not None:
                lvl.reset()
                if current_price > lvl.entry_price:
                    self._post_entry_order(lvl)

        self.mirror_stop_order_id = None
        self.HWM = float('inf')
        self.last_lock_H = 0.0
        self.locked_this_cycle = 0.0
        return self._event("MIRROR_EMERGENCY_SL", HedgeLevel(-1, fill.fill_price), fill.fill_price, "closed mirror and all shorts")

    def _update_mirror_long(self, current_price: float) -> List[Dict[str, Any]]:
        events = []

        if self.prev_price is not None and current_price > self.prev_price:
            events.extend(self._close_crossed_short_entries(current_price))
        
        # 1. Compute H(P)
        open_shorts = self.ledger.open_positions
        if not open_shorts:
            H = 0.0
            E_top = 0.0
        else:
            H = sum(pos.remaining_size * (pos.entry_price - current_price) for pos in open_shorts.values())
            E_top = max(pos.entry_price for pos in open_shorts.values())
            
        # 2. Upward grid exit: if price returns to the highest open short
        # entry, the entire perp hedge must be flat. The mirror is not enough;
        # any remaining shorts must be closed too so the engine is not short
        # while spot is pumping back above the grid zone.
        if H <= 0.0 or E_top <= current_price:
            events.extend(self._close_all_hedges(current_price, "GRID_EXIT"))
            return events

        # 3. Update HWM
        is_new_low = current_price < self.HWM
        if is_new_low:
            self.HWM = current_price

        # 4. Check ratchet lock-in
        if is_new_low and H > self.last_lock_H * (1.0 + config.RATCHET_STEP):
            incremental_H = max(0.0, H - self.last_lock_H)
            lock_amount = incremental_H * config.RATCHET_FRAC
            self.ledger.lock_profit(lock_amount)
            self.locked_this_cycle += lock_amount
            self.last_lock_H = H
            dummy_level = HedgeLevel(-1, E_top)
            events.append(self._event("RATCHET_LOCK", dummy_level, current_price, f"locked={lock_amount:.4f} L={self.ledger.locked_pnl:.4f}"))

        # 5. Compute required mirror long
        denominator = E_top - current_price
        if denominator > 1e-8:
            M_required = max(0.0, H - self.locked_this_cycle) / denominator
        else:
            M_required = 0.0

        # 6. Check resize within band
        delta = M_required - self.ledger.M
        
        # Only resize if absolute notional change exceeds threshold OR on price spike
        resize_threshold = max(config.MIN_RESIZE, abs(H) * config.BAND_PCT)
        
        is_spike = False
        if self.prev_price is not None:
            price_change = (current_price - self.prev_price) / self.prev_price
            if price_change >= config.SPIKE_PCT:
                is_spike = True

        if abs(delta) > 0.0 and (abs(delta) * current_price > resize_threshold or is_spike):
            fee = abs(delta) * current_price * config.TAKER_FEE
            if delta > 0:
                self.ob.place_market_buy(delta, -1, current_price, tag="mirror_buy")
                self.ledger.on_mirror_resize(delta, current_price, fee, self._bar_idx)
                dummy_level = HedgeLevel(-1, E_top)
                events.append(self._event("MIRROR_BUY", dummy_level, current_price, f"buy size={delta:.4f} M={self.ledger.M:.4f} ref={self.ledger.M_ref:.3f}"))
            else:
                self.ob.place_market_sell(abs(delta), -1, current_price, tag="mirror_sell")
                self.ledger.on_mirror_resize(delta, current_price, fee, self._bar_idx)
                dummy_level = HedgeLevel(-1, E_top)
                events.append(self._event("MIRROR_SELL", dummy_level, current_price, f"sell size={abs(delta):.4f} M={self.ledger.M:.4f}"))

        self._update_mirror_sl(E_top)
        return events

    def _close_crossed_short_entries(self, current_price: float) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        crossed = [
            pos for pos in self.ledger.open_positions.values()
            if current_price >= pos.entry_price
        ]

        for pos in crossed:
            close_size = pos.remaining_size
            self.ob.cancel_orders_for_level(pos.level_idx)
            # Normal upward traversal closes the short at its own entry line.
            # The current tick may be above that line, but the path crossed
            # the resting breakeven close before reaching current_price.
            self.ledger.on_stop_close(
                pos.level_idx,
                pos.entry_price,
                close_size,
                self._bar_idx,
                is_taker=False,
                current_price=current_price,
            )

            lvl = self._get_level(pos.level_idx)
            if lvl is None:
                continue
            lvl.reset()
            if current_price > lvl.entry_price:
                self._post_entry_order(lvl)
            events.append(
                self._event(
                    "ENTRY_CROSS_CLOSE",
                    lvl,
                    pos.entry_price,
                    f"upward cross closed short size={close_size:.4f} at entry",
                )
            )

        return events

    def _update_mirror_sl(self, E_top: float) -> None:
        if self.mirror_stop_order_id is not None:
            self.ob.cancel_order(self.mirror_stop_order_id)
            self.mirror_stop_order_id = None

        if self.ledger.M <= self._size_tolerance or E_top <= 0.0:
            return

        stop_price = E_top + config.SL_BUFFER
        self.mirror_stop_order_id = self.ob.place_stop_sell(
            stop_price, self.ledger.M, -1, tag="mirror_emergency_sl"
        )

    def _close_all_hedges(self, current_price: float, reason: str) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []

        if self.mirror_stop_order_id is not None:
            self.ob.cancel_order(self.mirror_stop_order_id)
            self.mirror_stop_order_id = None

        if self.ledger.M > 0.0:
            delta = -self.ledger.M
            fee = abs(delta) * current_price * config.TAKER_FEE
            self.ob.place_market_sell(abs(delta), -1, current_price, tag="mirror_close")
            self.ledger.on_mirror_resize(delta, current_price, fee, self._bar_idx)
            events.append(
                self._event(
                    "MIRROR_CLOSE",
                    HedgeLevel(-1, current_price),
                    current_price,
                    f"{reason} size={abs(delta):.4f}",
                )
            )

        for pos in list(self.ledger.open_positions.values()):
            close_size = pos.remaining_size
            self.ob.cancel_orders_for_level(pos.level_idx)
            # On a normal grid-zone exit, shorts close flat at their entry
            # levels. Only the emergency gap path should use current_price.
            self.ledger.on_stop_close(
                pos.level_idx,
                pos.entry_price,
                close_size,
                self._bar_idx,
                is_taker=False,
                current_price=current_price,
            )

            lvl = self._get_level(pos.level_idx)
            if lvl is None:
                continue
            lvl.reset()
            if current_price > lvl.entry_price:
                self._post_entry_order(lvl)
            events.append(
                self._event(
                    "GRID_EXIT_CLOSE",
                    lvl,
                    pos.entry_price,
                    f"{reason} closed short size={close_size:.4f} at entry",
                )
            )

        self.HWM = float('inf')
        self.last_lock_H = 0.0
        self.locked_this_cycle = 0.0
        self._update_mirror_sl(0.0)
        return events

    def _get_level(self, idx: int) -> Optional[HedgeLevel]:
        if 0 <= idx < len(self.levels):
            return self.levels[idx]
        return None

    def _event(self, event_type: str, lvl: HedgeLevel, price: float, detail: str = "") -> Dict:
        return {
            "bar": self._bar_idx,
            "event_type": event_type,
            "level": lvl.label,
            "level_idx": lvl.idx,
            "price": round(price, 4),
            "state": lvl.state.value,
            "detail": detail,
        }

    def get_state_snapshot(self) -> List[Dict]:
        return [
            {
                "level": lvl.label,
                "idx": lvl.idx,
                "entry_price": round(lvl.entry_price, 4),
                "state": lvl.state.value,
                "remaining_size": round(self.ledger.get_open_position_size(lvl.idx), 4),
                "allocated_size": round(self.curve.grid_level_dicts[lvl.idx]["allocated_size"], 6),
            }
            for lvl in self.levels
        ]

    def reset(self) -> None:
        for lvl in self.levels:
            lvl.reset()
        self.event_history.clear()
        self._bar_idx = 0
        self.prev_price = None
        self.HWM = float('inf')
        self.last_lock_H = 0.0
        self.locked_this_cycle = 0.0
        self.mirror_stop_order_id = None
        self.hedge_credit = [0.0 for _ in self.levels]
