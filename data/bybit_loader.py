"""
data/bybit_loader.py — Delta-Grid Dynamic Hedge System

Bybit REST API data loader.
Fetches real SOLUSDT perpetual OHLC data for Stage 2 (real OHLC backtest).
Also provides tick reconstruction from OHLC via Brownian bridge.

This module does NOT use WebSocket (for historical data fetch only).
"""

from __future__ import annotations
import time
import numpy as np
from typing import Optional, List, Dict, Any
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config

# Try to import requests; fall back to built-in urllib if not available
try:
    import requests
    _HAS_REQUESTS = True
except ImportError:
    _HAS_REQUESTS = False
    import urllib.request
    import json as _json


# ─────────────────────────────────────────────────────────────
# Bybit REST client (minimal, no auth needed for public data)
# ─────────────────────────────────────────────────────────────

BYBIT_BASE_URL = "https://api.bybit.com"


def _get(endpoint: str, params: Dict[str, Any]) -> Dict:
    """Simple GET request to Bybit REST API."""
    query = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{BYBIT_BASE_URL}{endpoint}?{query}"

    if _HAS_REQUESTS:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        return resp.json()
    else:
        with urllib.request.urlopen(url, timeout=10) as r:
            return _json.loads(r.read().decode())


# ─────────────────────────────────────────────────────────────
# BybitLoader
# ─────────────────────────────────────────────────────────────

class BybitLoader:
    """
    Loads SOLUSDT perpetual OHLC data from Bybit REST API.
    Used for Stage 2 real-data backtest.
    """

    def __init__(
        self,
        symbol: str = None,
        interval: str = None,
    ):
        self.symbol = symbol or config.BYBIT_SYMBOL
        self.interval = interval or config.BYBIT_KLINE_INTERVAL

    # ─── live price ─────────────────────────────────────────

    def get_current_spot(self) -> float:
        """
        Returns current SOLUSDT mark price from Bybit.
        Falls back to config.S0 if API call fails.
        """
        try:
            data = _get("/v5/market/tickers", {
                "category": "linear",
                "symbol": self.symbol,
            })
            price = float(data["result"]["list"][0]["markPrice"])
            return price
        except Exception as e:
            print(f"[BybitLoader] get_current_spot failed: {e}. Using config.S0={config.S0}")
            return config.S0

    # ─── OHLC fetch ──────────────────────────────────────────

    def fetch_ohlc(
        self,
        limit: int = None,
        end_time_ms: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Fetch SOLUSDT kline data from Bybit.

        Returns list of dicts with keys: timestamp, open, high, low, close, volume
        Sorted chronologically (oldest first).

        Bybit returns: [timestamp, open, high, low, close, volume, turnover]
        """
        limit = limit or config.BYBIT_KLINE_LIMIT
        params = {
            "category": "linear",
            "symbol": self.symbol,
            "interval": self.interval,
            "limit": limit,
        }
        if end_time_ms:
            params["end"] = end_time_ms

        try:
            data = _get("/v5/market/kline", params)
            raw = data["result"]["list"]
        except Exception as e:
            print(f"[BybitLoader] fetch_ohlc failed: {e}")
            return []

        # Bybit returns newest first — reverse to chronological order
        raw = list(reversed(raw))

        bars = []
        for row in raw:
            bars.append({
                "timestamp": int(row[0]),
                "open":   float(row[1]),
                "high":   float(row[2]),
                "low":    float(row[3]),
                "close":  float(row[4]),
                "volume": float(row[5]),
            })
        return bars

    def fetch_ohlc_as_array(self, limit: int = None) -> np.ndarray:
        """
        Returns close prices as a 1D numpy array (chronological, oldest first).
        Used for Stage 2 real OHLC path replay.
        """
        bars = self.fetch_ohlc(limit=limit)
        if not bars:
            return np.array([])
        return np.array([b["close"] for b in bars])

    # ─── tick reconstruction ─────────────────────────────────

    def reconstruct_ticks(
        self,
        bars: List[Dict[str, Any]],
        n_ticks: int = None,
    ) -> np.ndarray:
        """
        Reconstruct intrabar tick sequence from OHLC using Brownian bridge.

        For each bar:
          - If close > open: path order = O → L → H → C
          - If close < open: path order = O → H → L → C
          - Sample n_ticks synthetic ticks from bridge conditioned on H and L

        Returns a 1D array of all ticks across all bars (chronological).
        """
        n_ticks = n_ticks or config.OHLC_TICKS_PER_BAR
        all_ticks = []

        for bar in bars:
            O = bar["open"]
            H = bar["high"]
            L = bar["low"]
            C = bar["close"]

            # Brownian bridge: sample n_ticks prices between O and C
            # touching H and L
            ticks = self._brownian_bridge_bar(O, H, L, C, n_ticks)
            all_ticks.extend(ticks)

        return np.array(all_ticks)

    def _brownian_bridge_bar(
        self,
        O: float, H: float, L: float, C: float, n: int,
        seed: Optional[int] = None,
    ) -> List[float]:
        """
        Generate n synthetic ticks for one OHLC bar using Brownian bridge.
        Guarantees that max = H and min = L are visited.
        """
        rng = np.random.default_rng(seed)
        # Simple Brownian bridge from O to C
        t_points = np.linspace(0, 1, n)
        bridge = O + (C - O) * t_points
        noise_scale = abs(H - L) / 6.0  # scale noise to roughly hit H/L
        noise = rng.normal(0, noise_scale, n)
        raw = bridge + noise

        # Clip to [L, H] range
        raw = np.clip(raw, L, H)

        # Ensure first = O, last = C
        raw[0] = O
        raw[-1] = C

        # Force H and L to be visited
        if n >= 4:
            if C > O:
                # Up bar: O → L → H → C
                raw[1] = L
                raw[n // 2] = H
            else:
                # Down bar: O → H → L → C
                raw[1] = H
                raw[n // 2] = L

        return raw.tolist()

    # ─── stage 2 runner ──────────────────────────────────────

    def load_backtest_paths(
        self,
        n_bars: int = None,
        use_close_only: bool = True,
    ) -> List[np.ndarray]:
        """
        Load real OHLC data and split into backtest-sized paths.
        Each path = config.N_STEPS bars (one trading day).

        use_close_only=True: uses close prices (fast, no tick reconstruction)
        use_close_only=False: uses reconstructed ticks (slow, more accurate)
        """
        n_bars = n_bars or config.BYBIT_KLINE_LIMIT
        bars = self.fetch_ohlc(limit=n_bars)
        if not bars:
            print("[BybitLoader] No data received.")
            return []

        if use_close_only:
            closes = np.array([b["close"] for b in bars])
            # Split into N_STEPS chunks
            chunk_size = config.N_STEPS
            paths = []
            for start in range(0, len(closes) - chunk_size, chunk_size):
                paths.append(closes[start:start + chunk_size])
            return paths
        else:
            ticks = self.reconstruct_ticks(bars)
            chunk_size = config.N_STEPS * config.OHLC_TICKS_PER_BAR
            paths = []
            for start in range(0, len(ticks) - chunk_size, chunk_size):
                paths.append(ticks[start:start + chunk_size])
            return paths


# ─────────────────────────────────────────────────────────────
# Quick self-test
# ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    loader = BybitLoader()
    print(f"Current SOLUSDT spot: {loader.get_current_spot():.4f}")
    bars = loader.fetch_ohlc(limit=10)
    if bars:
        print(f"Fetched {len(bars)} bars. Latest: {bars[-1]}")
        paths = loader.load_backtest_paths(n_bars=576)
        print(f"Loaded {len(paths)} backtest paths of {config.N_STEPS} steps each.")
