"""
core/pnl_ledger.py — Delta-Grid Dynamic Hedge System

PnLLedger: tracks all profit/loss components and computes the full KPI report.

Components tracked:
  - OptionPnL(S)     : from locked PayoffCurve (depends on current price)
  - LockedHedgePnL   : permanent profits from TP fires and closed positions
  - OpenHedgePnL     : floating profit from still-open short positions
  - Fees             : cumulative taker fees paid
  - CombinedPnL(t)   : OptionPnL + LockedHedgePnL + OpenHedgePnL

KPIs tracked and reported at end of every path:
  final_combined_pnl, target_T, deviation, deviation_pct, path_minimum,
  peak_to_trough_drawdown, n_entries, n_emergency_sl, emergency_sl_rate,
  n_tp1_fired, tp1_fire_rate, n_tp_total, total_taker_fees,
  total_maker_fills, maker_ratio, criterion_a_pass, criterion_c_pass,
  v_reversal_detected, v_reversal_violation
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config


# ─────────────────────────────────────────────────────────────
# Open position tracker
# ─────────────────────────────────────────────────────────────

@dataclass
class OpenPosition:
    """Tracks one active short perp position for a hedge level."""
    level_idx: int
    entry_price: float
    remaining_size: float       # SOL still short (reduces as TPs fire)
    entry_bar: int = 0

    def open_pnl(self, current_price: float) -> float:
        """Floating P&L: short profits as price falls."""
        return self.remaining_size * (self.entry_price - current_price)


class PnLLedger:
    """
    Master P&L and KPI tracker for one backtest path.

    Usage:
        ledger = PnLLedger(payoff_curve)
        # on entry fill:
        ledger.on_entry(level_idx, fill_price, size, bar_idx)
        # on TP fill:
        ledger.on_tp(level_idx, fill_price, size, tp_num, bar_idx)
        # on emergency SL:
        ledger.on_emergency_sl(level_idx, fill_price, size, fee, bar_idx)
        # each bar:
        snapshot = ledger.snapshot(current_price)
        # at end:
        kpis = ledger.compute_kpis()
    """

    def __init__(self, payoff_curve):
        self.payoff_curve = payoff_curve
        self.T = payoff_curve.T

        # Open positions keyed by level_idx
        self._open_positions: Dict[int, OpenPosition] = {}

        # Locked P&L (permanent profit floor L)
        self._locked_pnl: float = 0.0
        self._realized_hedge_pnl: float = 0.0

        # Mirror long position size and average entry price
        self.M: float = 0.0
        self.M_ref: float = 0.0

        # Fee tracking
        self._total_taker_fees: float = 0.0
        self._total_maker_fills: int = 0
        self._total_taker_fills: int = 0

        # Event counters
        self._n_entries: int = 0
        self._n_ratchet_locks: int = 0
        self._n_tp_total: int = 0
        self._n_tp1_fired: int = 0
        self._tp1_fired_levels: set[int] = set()

        # Time series for path analysis
        self._combined_pnl_series: List[float] = []
        self._price_series: List[float] = []
        self._bar_series: List[int] = []

        # Event log for dashboard Panel 5
        self.event_log: List[Dict[str, Any]] = []

    # ─── event handlers ──────────────────────────────────────

    def on_entry(
        self,
        level_idx: int,
        fill_price: float,
        size: float,
        bar_idx: int,
        is_taker: bool = False,
        current_price: float = None,
    ) -> None:
        """Record a new short perp entry."""
        self._n_entries += 1
        pos = OpenPosition(level_idx, fill_price, size, bar_idx)
        self._open_positions[level_idx] = pos

        fee = size * fill_price * (config.TAKER_FEE if is_taker else config.MAKER_FEE)
        if is_taker:
            self._total_taker_fees += fee
            self._total_taker_fills += 1
        else:
            self._total_maker_fills += 1

        trigger_price = current_price if current_price is not None else fill_price
        self._log_event(bar_idx, fill_price, "ENTRY", level_idx, size, -fee,
                        self._combined_pnl_approx(trigger_price),
                        trigger_price=trigger_price)

    def on_tp(
        self,
        level_idx: int,
        tp_price: float,
        size: float,
        tp_num: int,
        bar_idx: int,
        current_price: float = None,
    ) -> None:
        """Record a TP fill (maker). Locks profit and reduces open size."""
        pos = self._open_positions.get(level_idx)
        if pos is None:
            return

        # Locked profit from this TP
        locked = size * (pos.entry_price - tp_price)
        self._realized_hedge_pnl += locked
        if locked > 0.0:
            self._locked_pnl += locked

        # Reduce open size
        pos.remaining_size = max(0.0, pos.remaining_size - size)
        if pos.remaining_size < 1e-8:
            del self._open_positions[level_idx]

        self._total_maker_fills += 1
        self._n_tp_total += 1

        if tp_num == 1 and level_idx not in self._tp1_fired_levels:
            self._n_tp1_fired += 1
            self._tp1_fired_levels.add(level_idx)

        cp = current_price if current_price is not None else tp_price
        self._log_event(bar_idx, tp_price, f"TP{tp_num}", level_idx, size, locked,
                        self._combined_pnl_approx(cp),
                        trigger_price=cp)

    def on_stop_close(
        self,
        level_idx: int,
        fill_price: float,
        size: float,
        bar_idx: int,
        is_taker: bool = False,
        current_price: float = None,
    ) -> None:
        """Record a stop close of a short level at entry price."""
        pos = self._open_positions.get(level_idx)
        if pos is None:
            return

        # P&L from closing: entry - exit
        hedge_pnl = size * (pos.entry_price - fill_price)
        self._realized_hedge_pnl += hedge_pnl
        if hedge_pnl > 0.0:
            self._locked_pnl += hedge_pnl

        fee = size * fill_price * (config.TAKER_FEE if is_taker else config.MAKER_FEE)
        if is_taker:
            self._total_taker_fees += fee
            self._total_taker_fills += 1
        else:
            self._total_maker_fills += 1

        pos.remaining_size = max(0.0, pos.remaining_size - size)
        if pos.remaining_size < 1e-8:
            del self._open_positions[level_idx]

        trigger_price = current_price if current_price is not None else fill_price
        self._log_event(bar_idx, fill_price, "STOP_CLOSE", level_idx, size,
                        hedge_pnl - fee, self._combined_pnl_approx(trigger_price),
                        trigger_price=trigger_price)

    def lock_profit(self, amount: float) -> None:
        """Lock in profit from the ratchet floor.

        The locked floor is monotonic. Non-positive lock requests are ignored
        rather than being allowed to lower the floor.
        """
        if amount <= 0.0:
            return
        self._locked_pnl += amount
        self._realized_hedge_pnl += amount
        self._n_ratchet_locks += 1

    def on_mirror_resize(
        self,
        delta: float,
        price: float,
        fee: float,
        bar_idx: int,
    ) -> None:
        """Record mirror long position changes."""
        self._total_taker_fees += fee
        self._total_taker_fills += 1

        if delta > 0:
            # Buying mirror long
            old_M = self.M
            self.M += delta
            self.M_ref = (old_M * self.M_ref + delta * price) / self.M if self.M > 0.0 else 0.0
            self._log_event(bar_idx, price, "MIRROR_BUY", -2, delta, -fee, self._combined_pnl_approx(price))
        else:
            # Selling mirror long
            sz_sold = -delta
            realized_pnl = sz_sold * (price - self.M_ref)
            self._realized_hedge_pnl += realized_pnl
            if realized_pnl > 0.0:
                self._locked_pnl += realized_pnl
            self.M = max(0.0, self.M - sz_sold)
            if self.M < 1e-8:
                self.M = 0.0
                self.M_ref = 0.0
            self._log_event(bar_idx, price, "MIRROR_SELL", -2, sz_sold, realized_pnl - fee, self._combined_pnl_approx(price))

    # ─── snapshot ────────────────────────────────────────────

    def peek(self, current_price: float) -> Dict[str, float]:
        """
        Non-recording snapshot: compute current P&L state WITHOUT appending
        to the time series.
        """
        option_pnl = self.payoff_curve.pnl(current_price)
        open_pnl = sum(pos.open_pnl(current_price)
                       for pos in self._open_positions.values())
        open_mirror_pnl = self.M * (current_price - self.M_ref) if self.M > 0 else 0.0
        total_fees = self._total_taker_fees
        combined = option_pnl + self._realized_hedge_pnl + open_pnl + open_mirror_pnl - total_fees
        return {
            "option_pnl": option_pnl,
            "locked_hedge_pnl": self._locked_pnl,
            "realized_hedge_pnl": self._realized_hedge_pnl,
            "open_hedge_pnl": open_pnl + open_mirror_pnl,
            "total_fees": total_fees,
            "combined_pnl": combined,
            "n_open_positions": len(self._open_positions),
        }

    def snapshot(self, current_price: float, bar_idx: int = 0) -> Dict[str, float]:
        """
        Real-time combined P&L snapshot — records to time series.
        """
        result = self.peek(current_price)

        self._combined_pnl_series.append(result["combined_pnl"])
        self._price_series.append(current_price)
        self._bar_series.append(bar_idx)

        return result

    def _combined_pnl_approx(self, price: float) -> float:
        """Quick combined PnL without recording to series (for event logging)."""
        return self.peek(price)["combined_pnl"]

    # ─── KPI report ──────────────────────────────────────────

    def compute_kpis(self) -> Dict[str, Any]:
        """
        Compute the full KPI report dict.
        """
        series = np.array(self._combined_pnl_series) if self._combined_pnl_series else np.array([0.0])
        T = self.T

        final_combined = float(series[-1]) if len(series) > 0 else 0.0
        deviation = final_combined - T
        deviation_pct = (deviation / T * 100) if T != 0 else 0.0

        path_minimum = float(np.min(series))
        peak_series = np.maximum.accumulate(series)
        drawdown_series = peak_series - series
        peak_to_trough_drawdown = float(np.max(drawdown_series))

        total_fills = self._total_maker_fills + self._total_taker_fills
        maker_ratio = self._total_maker_fills / total_fills if total_fills > 0 else 1.0

        criterion_a_pass = abs(deviation) <= config.CRITERION_A_TOL * T
        criterion_c_pass = path_minimum >= config.CRITERION_C_FLOOR * T

        v_reversal_detected = self._detect_v_reversal()
        v_reversal_violation = v_reversal_detected and not criterion_a_pass

        return {
            "final_combined_pnl": final_combined,
            "target_T": T,
            "deviation": deviation,
            "deviation_pct": deviation_pct,
            "path_minimum": path_minimum,
            "peak_to_trough_drawdown": peak_to_trough_drawdown,
            "n_entries": self._n_entries,
            "n_tp_total": self._n_tp_total,
            "n_tp1_fired": self._n_tp1_fired,
            "n_ratchet_locks": self._n_ratchet_locks,
            "locked_profit": self._locked_pnl,
            "realized_hedge_pnl": self._realized_hedge_pnl,
            "total_taker_fees": self._total_taker_fees,
            "total_maker_fills": self._total_maker_fills,
            "maker_ratio": maker_ratio,
            "criterion_a_pass": criterion_a_pass,
            "criterion_c_pass": criterion_c_pass,
            "v_reversal_detected": v_reversal_detected,
            "v_reversal_violation": v_reversal_violation,
        }

    def _detect_v_reversal(self, threshold: float = 2.0, window: int = 10) -> bool:
        """
        Detect a sharp downward move followed by upward reversal within `window` bars.
        """
        prices = np.array(self._price_series)
        if len(prices) < window:
            return False
        for i in range(len(prices) - window):
            segment = prices[i:i + window]
            drop = segment[0] - np.min(segment)
            recovery = np.max(segment[np.argmin(segment):]) - np.min(segment)
            if drop >= threshold and recovery >= threshold:
                return True
        return False

    # ─── event log ───────────────────────────────────────────

    def _log_event(
        self,
        bar: int,
        price: float,
        event_type: str,
        level: int,
        size: float,
        profit_loss: float,
        combined_pnl: float,
        trigger_price: float = None,
    ) -> None:
        level_str = "M" if level < 0 else str(level + 1)
        trigger = price if trigger_price is None else trigger_price
        price = float(price)
        trigger = float(trigger)
        size = float(size)
        profit_loss = float(profit_loss)
        combined_pnl = float(combined_pnl)
        self.event_log.append({
            "bar": int(bar),
            "price": round(price, 4),
            "exec_price": round(price, 4),
            "trigger_price": round(trigger, 4),
            "plot_price": round(trigger, 4),
            "event_type": event_type,
            "level": level_str,
            "size": round(size, 4),
            "profit_loss": round(profit_loss, 4),
            "combined_pnl": round(combined_pnl, 4),
        })

    # ─── accessors ───────────────────────────────────────────

    def get_open_position_size(self, level_idx: int) -> float:
        """single source of truth for remaining short size at a level."""
        pos = self._open_positions.get(level_idx)
        return float(pos.remaining_size) if pos is not None else 0.0

    @property
    def combined_pnl_series(self) -> List[float]:
        return list(self._combined_pnl_series)

    @property
    def price_series(self) -> List[float]:
        return list(self._price_series)

    @property
    def locked_pnl(self) -> float:
        return self._locked_pnl

    @property
    def open_pnl_at(self) -> callable:
        return lambda price: sum(
            pos.open_pnl(price) for pos in self._open_positions.values()
        )

    @property
    def open_positions(self) -> Dict[int, OpenPosition]:
        return dict(self._open_positions)

    def reset(self) -> None:
        self._open_positions.clear()
        self._locked_pnl = 0.0
        self._realized_hedge_pnl = 0.0
        self.M = 0.0
        self.M_ref = 0.0
        self._total_taker_fees = 0.0
        self._total_maker_fills = 0
        self._total_taker_fills = 0
        self._n_entries = 0
        self._n_ratchet_locks = 0
        self._n_tp_total = 0
        self._n_tp1_fired = 0
        self._tp1_fired_levels.clear()
        self._combined_pnl_series.clear()
        self._price_series.clear()
        self._bar_series.clear()
        self.event_log.clear()
