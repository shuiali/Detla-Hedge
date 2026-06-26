"""
config.py — Delta-Grid Dynamic Hedge System
All tunable parameters in one place.
Edit here; no other file contains magic numbers.
"""

# ─────────────────────────────────────────────
# Option Leg (synthetic payoff curve parameters)
# ─────────────────────────────────────────────
S0 = 73.61          # Current SOL spot price (live from Bybit 2026-06-17)
K_SHORT = 73.6      # Short call strike (near ATM so we start at peak profit)
K_LONG = 67.5       # Long call strike  (ITM)
DTE_SHORT = 2       # Days to expiry for short leg
DTE_LONG = 7        # Days to expiry for long leg
IV_ENTRY = 0.80     # Annualised IV at position open (used ONCE to build curve)
# Net cost is calculated automatically from Black-Scholes using these parameters.

# ─────────────────────────────────────────────
# Grid Parameters
# ─────────────────────────────────────────────
DELTA_STEP = 0.01       # Delta increment between grid levels
SIZE_PER_LEVEL = 5.0    # Fallback SOL size only for degenerate grid spacing.
                         # Normal execution size comes from each level's allocated_size
                         # computed by the Riemann over-hedge formula in payoff_curve.py.

# ─────────────────────────────────────────────
# Mirror Hedge / Ratchet Parameters
# ─────────────────────────────────────────────
RATCHET_STEP = 0.30     # How much H(P) must grow above last_lock_H before next lock fires (30%)
RATCHET_FRAC = 0.30     # Fraction of current H(P) locked into L on each ratchet event (30%)
BAND_PCT = 0.02         # Dead band percentage before mirror resize fires (2%)
MIN_RESIZE = 0.01       # Minimum resize notional (in USDC/SOL equivalent value) to prevent micro-adjustments
SPIKE_PCT = 0.005       # Single-bar price change percentage (0.5%) that forces immediate mirror resize
SL_BUFFER = 0.0         # Mirror emergency stop buffer above E_top (USDC). 0 = exactly E_top.


# ─────────────────────────────────────────────
# Fees
# ─────────────────────────────────────────────
MAKER_FEE = 0.0000     # 0%   — resting limit orders (TPs, proximity entries)
TAKER_FEE = 0.0005   # 0.05% — emergency SL market orders and gap fallback entries

# ─────────────────────────────────────────────
# Simulation
# ─────────────────────────────────────────────
N_PATHS = 100          # Paths per batch run
N_STEPS = 288          # Bars per path (1 full trading day at 5-min bars)
DT = 1.0 / (365.0 * 288) # Time step in years (288 bars/day * 365 days/year)
SIGMA_DEFAULT = 0.80   # Annualised volatility for GBM paths

# ─────────────────────────────────────────────
# Validation Criteria
# ─────────────────────────────────────────────
CRITERION_A_TOL = 0.50   # |deviation| <= 50% of T (per path)
CRITERION_A_RATE = 0.80  # >= 80% of paths must pass Criterion A
CRITERION_C_FLOOR = 0.50 # Path minimum >= 50% of T (per path)
CRITERION_C_RATE = 0.95  # >= 95% of paths must pass Criterion C

# ─────────────────────────────────────────────
# Payoff Curve Construction
# ─────────────────────────────────────────────
PAYOFF_CURVE_POINTS = 200      # Number of price points for spline construction
PAYOFF_CURVE_RANGE = 0.30      # +/- 30% of S0
DELTA_NUMERICAL_H = 0.03       # Step size for numerical delta/gamma

# ─────────────────────────────────────────────
# Bybit Data
# ─────────────────────────────────────────────
BYBIT_SYMBOL = "SOLUSDT"
BYBIT_KLINE_INTERVAL = "1"     # 1-minute bars
BYBIT_KLINE_LIMIT = 1000       # Max bars to fetch
OHLC_TICKS_PER_BAR = 10       # Synthetic tick reconstruction per OHLC bar
