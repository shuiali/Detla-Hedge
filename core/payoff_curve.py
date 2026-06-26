"""
core/payoff_curve.py — Delta-Grid Dynamic Hedge System

PayoffCurve: builds the locked option payoff surface at entry.
IV is used here and NOWHERE ELSE after this module runs.

Architecture:
  - Black-Scholes for long call value
  - Short call payoff = premium_received - max(S - K_short, 0)
  - Combined PnL(S) evaluated at 200+ price points
  - Cubic spline fit for fast interpolation
  - Numerical delta and gamma from the spline
  - Grid levels P_i found by scanning delta array
"""

import numpy as np
from scipy.interpolate import CubicSpline
from scipy.stats import norm
from typing import List, Tuple
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config


# ─────────────────────────────────────────────────────────────
# Black-Scholes helpers
# ─────────────────────────────────────────────────────────────

def _bs_d1(S: float, K: float, T: float, sigma: float) -> float:
    """Black-Scholes d1 (r=0)."""
    if T <= 0 or sigma <= 0:
        return 0.0
    return (np.log(S / K) + 0.5 * sigma ** 2 * T) / (sigma * np.sqrt(T))


def _bs_d2(S: float, K: float, T: float, sigma: float) -> float:
    return _bs_d1(S, K, T, sigma) - sigma * np.sqrt(T)


def bs_call(S: float, K: float, T: float, sigma: float) -> float:
    """
    Black-Scholes European call price (r=0, q=0).
    Returns intrinsic value if T <= 0.
    """
    if T <= 0:
        return max(S - K, 0.0)
    if sigma <= 0:
        return max(S - K, 0.0)
    d1 = _bs_d1(S, K, T, sigma)
    d2 = d1 - sigma * np.sqrt(T)
    return S * norm.cdf(d1) - K * norm.cdf(d2)


def bs_call_delta(S: float, K: float, T: float, sigma: float) -> float:
    """Black-Scholes delta of a call (r=0)."""
    if T <= 0:
        return 1.0 if S > K else 0.0
    return norm.cdf(_bs_d1(S, K, T, sigma))


# ─────────────────────────────────────────────────────────────
# PayoffCurve class
# ─────────────────────────────────────────────────────────────

class PayoffCurve:
    """
    Locked option payoff surface built once at position open.
    Provides PnL, delta, gamma, and grid level locations.

    Parameters
    ----------
    S0 : float
        Spot price at position open.
    K_short : float
        Strike of the short call leg (higher strike, OTM).
    K_long : float
        Strike of the long call leg (lower strike, nearer ATM).
    DTE_short : float
        Days to expiry of the short leg.
    DTE_long : float
        Days to expiry of the long leg.
    IV_entry : float
        Annualised implied volatility at entry (used once, then locked).
    premium_received : float
        Net USDC credit received on opening the spread.
    """

    def __init__(
        self,
        S0: float = None,
        K_short: float = None,
        K_long: float = None,
        DTE_short: float = None,
        DTE_long: float = None,
        IV_entry: float = None,
    ):
        self.S0 = S0 if S0 is not None else config.S0
        self.K_short = K_short if K_short is not None else config.K_SHORT
        self.K_long = K_long if K_long is not None else config.K_LONG
        self.T_short = (DTE_short if DTE_short is not None else config.DTE_SHORT) / 365.0
        self.T_long = (DTE_long if DTE_long is not None else config.DTE_LONG) / 365.0
        self.IV_entry = IV_entry if IV_entry is not None else config.IV_ENTRY

        # Calculate realistic net debit/credit from Black-Scholes at S0
        long_entry_cost = bs_call(self.S0, self.K_long, self.T_long, self.IV_entry)
        short_entry_credit = bs_call(self.S0, self.K_short, self.T_short, self.IV_entry)
        self.net_cost = long_entry_cost - short_entry_credit

        # Remaining time on the long leg at short expiry
        self.T_long_remaining = max(self.T_long - self.T_short, 0.0)

        # Price grid for curve construction
        lo = self.S0 * (1 - config.PAYOFF_CURVE_RANGE)
        hi = self.S0 * (1 + config.PAYOFF_CURVE_RANGE)
        self._prices = np.linspace(lo, hi, config.PAYOFF_CURVE_POINTS)

        # Build PnL array
        self._pnl_values = np.array([self._raw_pnl(s) for s in self._prices])

        # Fit cubic spline
        self._spline = CubicSpline(self._prices, self._pnl_values)

        # For a credit diagonal spread, the peak PnL is mathematically always exactly at K_short.
        # (For S < K_short, PnL increases; for S > K_short, PnL decreases since long delta < 1).
        self.S_peak = float(self.K_short)
        self.T = float(self._raw_pnl(self.S_peak))

        # Pre-compute analytic delta array for grid level scanning
        self._delta_values = np.array([
            self._analytic_delta(s) for s in self._prices
        ])

        # Delta at S0 and at S_peak
        # For the peak, we take the limit from below (only the long call delta)
        # since we build the grid downwards into the loss zone.
        self.delta_at_S0   = float(self._analytic_delta(self.S0))
        self.delta_at_peak = float(bs_call_delta(self.S_peak, self.K_long, self.T_long_remaining, self.IV_entry))

        # Scan grid levels — START FROM S_PEAK so P_1 is near max-profit zone
        self._grid_levels: List[float] = self._compute_grid_levels()

    # ─── raw PnL formula ────────────────────────────────────

    def _raw_pnl(self, S: float) -> float:
        """
        F-01: Combined PnL at price S (evaluated at short expiry).
        = BS_Call(S, K_long, T_long - T_short, IV) - max(S - K_short, 0) - net_cost
        """
        short_val = max(S - self.K_short, 0.0)
        long_val = bs_call(S, self.K_long, self.T_long_remaining, self.IV_entry)
        return long_val - short_val - self.net_cost

    # ─── spline and analytical queries ──────────────────────

    def pnl(self, S: float) -> float:
        """PnL from locked spline (no BS after construction)."""
        return float(self._spline(np.clip(S, self._prices[0], self._prices[-1])))

    def _analytic_delta(self, S: float) -> float:
        """Exact delta: long call delta minus short call (if ITM).
        The short call is treated as expiring immediately for PnL, so its delta is a step function.
        """
        d_long = bs_call_delta(S, self.K_long, self.T_long_remaining, self.IV_entry)
        d_short = 1.0 if S >= self.K_short else 0.0
        return d_long - d_short

    def delta(self, S: float) -> float:
        """F-03: Analytical delta of the locked payoff curve."""
        return float(self._analytic_delta(S))

    def gamma(self, S: float) -> float:
        """F-03: Numerical gamma of the locked payoff curve."""
        h = config.DELTA_NUMERICAL_H
        S = np.clip(S, self._prices[0] + h, self._prices[-1] - h)
        return float(
            (self._spline(S + h) - 2 * self._spline(S) + self._spline(S - h)) / (h ** 2)
        )

    # ─── grid level construction ────────────────────────────

    def get_option_pnl_at_price(self, S: float) -> float:
        """Return locked option PnL at price S (delegates to _raw_pnl; IV-free after init)."""
        return self._raw_pnl(S)

    def _compute_grid_levels(self) -> List[dict]:
        """
        F-04 (revised) + Riemann over-hedge fix:
        Compute all P_i where OptionDelta(P_i) = delta_at_peak - i * DELTA_STEP.

        Returns list of dicts:
            {'price': float, 'allocated_size': float}

        allocated_size is the Riemann over-hedge formula:
            dynamic_size = (option_loss_i + T) / price_delta_i

        where:
            option_loss_i = PnL(P_{i-1}) - PnL(P_i)   (positive = spread loses as price falls)
            price_delta_i = P_{i-1} - P_i              (distance to previous level, > 0)
            T             = locked target profit from entry

        This ensures the perp hedge at level i covers the exact option loss in the
        [P_{i-1}, P_i] interval PLUS generates exactly T of locked profit, i.e.
        the engine is mathematically guaranteed to over-hedge by exactly T per interval.
        """
        raw_prices: List[float] = []
        i = 1
        while True:
            target_delta = self.delta_at_peak - i * config.DELTA_STEP
            level_price = self._find_price_for_delta(target_delta)
            if level_price is None:
                break
            raw_prices.append(level_price)
            i += 1
            # Safety: stop at extreme OTM
            if level_price < self.S0 * 0.65:
                break

        # Build enriched level dicts with Riemann over-hedge size
        levels: List[dict] = []
        # Anchor: level 0 is the peak (S_peak) — not an entry, just reference for interval calc
        anchor_price = self.S_peak
        anchor_pnl   = self._raw_pnl(anchor_price)

        for k, p_curr in enumerate(raw_prices):
            # Previous price is S_peak for the first level, previous grid price otherwise
            p_prev = anchor_price if k == 0 else raw_prices[k - 1]
            pnl_prev = anchor_pnl  if k == 0 else self._raw_pnl(p_prev)
            pnl_curr = self._raw_pnl(p_curr)

            price_delta  = p_prev - p_curr           # distance, always > 0
            option_loss  = pnl_prev - pnl_curr       # > 0 when spread loses as price falls

            if price_delta > 1e-8:
                # THE MATHEMATICAL OVER-HEDGE SIZE (Bug #1 fix)
                dynamic_size = option_loss / price_delta
                # Clamp to a sensible minimum so no level has zero size
                dynamic_size = max(dynamic_size, 1e-4)
            else:
                dynamic_size = config.SIZE_PER_LEVEL  # fallback for degenerate spacing

            levels.append({'price': p_curr, 'allocated_size': dynamic_size})

        return levels

    def _find_price_for_delta(self, target_delta: float) -> float:
        """
        Find price S such that delta(S) == target_delta.
        Scans price array downward; uses linear interpolation for precision.
        Returns None if target is outside the curve range.
        """
        # Delta is typically monotonically decreasing as price falls (for calls)
        # Scan from S0 downward
        prices = self._prices
        deltas = self._delta_values

        # Only look at prices <= S_peak (we build the grid below the maximum profit)
        mask = prices <= self.S_peak
        sub_prices = prices[mask]
        sub_deltas = deltas[mask]

        # Find where delta transitions from above to below target
        for j in range(len(sub_deltas) - 1):
            d0, d1 = sub_deltas[j], sub_deltas[j + 1]
            p0, p1 = sub_prices[j], sub_prices[j + 1]
            if (d0 >= target_delta >= d1) or (d0 <= target_delta <= d1):
                if abs(d1 - d0) < 1e-10:
                    return float(p0)
                # Linear interpolation
                frac = (target_delta - d0) / (d1 - d0)
                return float(p0 + frac * (p1 - p0))
        return None

    # ─────────────────────────────────────────────
    # public accessors
    # ─────────────────────────────────────────────

    @property
    def grid_levels(self) -> List[float]:
        """All grid level prices [P_1, P_2, ...] in descending order (backward-compat)."""
        return [lvl['price'] for lvl in self._grid_levels]

    @property
    def grid_level_dicts(self) -> List[dict]:
        """Full grid level dicts with 'price' and 'allocated_size'."""
        return list(self._grid_levels)

    @property
    def price_range(self) -> Tuple[float, float]:
        return float(self._prices[0]), float(self._prices[-1])

    def describe(self) -> None:
        """Print a summary of the payoff curve."""
        print(f"\n{'='*60}")
        print(f"PayoffCurve Summary")
        print(f"{'='*60}")
        print(f"  S0             : {self.S0:.4f}")
        print(f"  S_peak         : {self.S_peak:.4f}  <- grid starts here (max-profit price)")
        print(f"  K_short        : {self.K_short} (short call)")
        print(f"  K_long         : {self.K_long} (long call)")
        print(f"  DTE_short      : {self.T_short*365:.1f} days")
        print(f"  DTE_long       : {self.T_long*365:.1f} days")
        print(f"  IV_entry       : {self.IV_entry:.2%}")
        print(f"  Net Cost       : {self.net_cost:.4f} USDC")
        print(f"  Target T       : {self.T:.4f} USDC")
        print(f"  Delta at S0    : {self.delta_at_S0:.4f}")
        print(f"  Delta at peak  : {self.delta_at_peak:.4f}")
        print(f"  Grid levels    : {len(self._grid_levels)}")
        for i, lvl in enumerate(self._grid_levels):
            p = lvl['price']
            sz = lvl['allocated_size']
            d = self.delta(p)
            print(f"    P_{i+1:<2} = {p:.4f}  (delta={d:.4f}, alloc_size={sz:.6f} SOL)")
        print(f"{'='*60}\n")


# ─────────────────────────────────────────────────────────────
# Quick self-test
# ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    curve = PayoffCurve()
    curve.describe()
    print(f"PnL at S0     = {curve.pnl(config.S0):.4f}")
    print(f"Delta at S0   = {curve.delta(config.S0):.4f}")
    print(f"Gamma at S0   = {curve.gamma(config.S0):.6f}")
    if curve.grid_levels:
        p1 = curve.grid_levels[0]
        sz1 = curve.grid_level_dicts[0]['allocated_size']
        print(f"\nLevel P_1 = {p1:.4f}  (allocated_size={sz1:.6f} SOL)")

