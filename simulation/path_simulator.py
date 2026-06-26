"""
simulation/path_simulator.py — Delta-Grid Dynamic Hedge System

Generates synthetic price paths for backtesting.
4 path types specified in blueprint v2.0, Section 2.4.

Type 1: GBM       — geometric Brownian motion with variable sigma
Type 2: Chop      — Ornstein-Uhlenbeck mean reversion (oscillates within 1 grid level)
Type 3: VReversal — Flash crash (linear drop) + V-shaped recovery + GBM tail
Type 4: Trend     — Strong downtrend + OU consolidation + mild recovery
"""

from __future__ import annotations
import numpy as np
from typing import Optional, Dict, Any
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config


# ─────────────────────────────────────────────────────────────
# PathSimulator
# ─────────────────────────────────────────────────────────────

class PathSimulator:
    """
    Generates price path arrays for backtesting.

    All paths return a 1D numpy array of prices (length = n_steps).
    S0 is the starting price.
    """

    def __init__(self, S0: float = None, n_steps: int = None, dt: float = None):
        self.S0 = S0 if S0 is not None else config.S0
        self.n_steps = n_steps if n_steps is not None else config.N_STEPS
        self.dt = dt if dt is not None else config.DT

    # ─── GBM ─────────────────────────────────────────────────

    def gbm(
        self,
        sigma: float = None,
        mu: float = 0.0,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        """
        Type 1: Geometric Brownian Motion.
        dS = mu*S*dt + sigma*S*dW
        mu=0 for pure random walk (no directional bias).
        sigma in {0.6, 0.8, 1.0, 1.5, 2.0} for stress testing.
        """
        rng = np.random.default_rng(seed)
        sigma = sigma if sigma is not None else config.SIGMA_DEFAULT
        prices = np.zeros(self.n_steps)
        prices[0] = self.S0
        dW = rng.normal(0, np.sqrt(self.dt), self.n_steps - 1)
        for i in range(1, self.n_steps):
            prices[i] = prices[i - 1] * np.exp(
                (mu - 0.5 * sigma ** 2) * self.dt + sigma * dW[i - 1]
            )
        return prices

    # ─── Ornstein-Uhlenbeck Chop ────────────────────────────

    def chop_ou(
        self,
        sigma: float = 0.80,
        theta: float = 10.0,
        mu: float = None,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        """
        Type 2: Mean-reverting chop (Ornstein-Uhlenbeck).
        dS = theta*(mu - S)*dt + sigma*S*dW
        Configured to oscillate within ~1 grid level around S0.

        theta controls reversion speed:
          theta=5  → slow oscillation (wide swings)
          theta=10 → medium (default)
          theta=20 → tight oscillation (many reversals)
        """
        rng = np.random.default_rng(seed)
        mu = mu if mu is not None else self.S0
        prices = np.zeros(self.n_steps)
        prices[0] = self.S0
        dW = rng.normal(0, np.sqrt(self.dt), self.n_steps - 1)
        for i in range(1, self.n_steps):
            S = prices[i - 1]
            drift = theta * (mu - S) * self.dt
            diffusion = sigma * S * dW[i - 1]
            prices[i] = max(S + drift + diffusion, self.S0 * 0.30)
        return prices

    # ─── Flash Crash + V-Reversal ────────────────────────────

    def v_reversal(
        self,
        drop: float = 5.0,
        t_crash: int = 10,
        recovery: float = 2.0,
        t_recover: int = None,
        sigma_tail: float = 0.80,
        noise_scale: float = 0.10,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        """
        Type 3: Flash crash + V-shaped recovery.

        Phase 1: Linear drop of `drop` points in `t_crash` bars (with noise)
        Phase 2: Linear recovery of S0 + `recovery` in `t_recover` bars
        Phase 3: GBM from recovery point for remaining bars

        drop      in {3, 5, 8, 12} pt
        t_crash   in {5, 10, 20} bars
        t_recover = t_crash (symmetric) or t_crash * 0.5 (faster = more dangerous)
        recovery  in {0.5, 2.0, 5.0} pt above S0 (partial to overshoot)
        """
        rng = np.random.default_rng(seed)
        t_recover = t_recover if t_recover is not None else t_crash
        prices = np.zeros(self.n_steps)
        prices[0] = self.S0

        crash_bottom = self.S0 - drop
        recovery_top = self.S0 + recovery

        # Phase 1: Crash
        for i in range(1, min(t_crash, self.n_steps)):
            linear = self.S0 - drop * (i / t_crash)
            noise = rng.normal(0, noise_scale)
            prices[i] = linear + noise

        if t_crash >= self.n_steps:
            return prices

        prices[t_crash] = crash_bottom

        # Phase 2: Recovery
        recover_end = min(t_crash + t_recover, self.n_steps)
        for i in range(t_crash + 1, recover_end):
            frac = (i - t_crash) / t_recover
            linear = crash_bottom + (recovery_top - crash_bottom) * frac
            noise = rng.normal(0, noise_scale)
            prices[i] = linear + noise

        if recover_end >= self.n_steps:
            prices[t_crash:] = np.linspace(crash_bottom, recovery_top,
                                            self.n_steps - t_crash)
            return prices

        prices[recover_end - 1] = recovery_top

        # Phase 3: GBM tail
        S = recovery_top
        dW = rng.normal(0, np.sqrt(self.dt), self.n_steps - recover_end)
        for i in range(recover_end, self.n_steps):
            S = S * np.exp(
                (-0.5 * sigma_tail ** 2) * self.dt + sigma_tail * dW[i - recover_end]
            )
            prices[i] = max(S, self.S0 * 0.30)

        return prices

    # ─── Trend Down + Partial Recovery ──────────────────────

    def trend_down_recovery(
        self,
        mu_down: float = -0.50,
        sigma_down: float = 0.80,
        theta_consol: float = 10.0,
        mu_up: float = 0.20,
        sigma_up: float = 0.60,
        n_phase1: int = 150,
        n_phase2: int = 80,
        seed: Optional[int] = None,
    ) -> np.ndarray:
        """
        Type 4: Sustained downtrend + OU consolidation + mild recovery.

        Phase 1 (n_phase1 bars): GBM with strong negative drift (mu=-0.5)
        Phase 2 (n_phase2 bars): OU process around terminal price of Phase 1
        Phase 3 (remaining bars): GBM with mild positive drift (mu=+0.2)
        """
        rng = np.random.default_rng(seed)
        n_phase3 = self.n_steps - n_phase1 - n_phase2

        prices = np.zeros(self.n_steps)
        prices[0] = self.S0

        # Phase 1: Downtrend GBM
        dW = rng.normal(0, np.sqrt(self.dt), n_phase1 - 1)
        for i in range(1, n_phase1):
            prices[i] = prices[i - 1] * np.exp(
                (mu_down - 0.5 * sigma_down ** 2) * self.dt + sigma_down * dW[i - 1]
            )

        # Phase 2: OU consolidation around Phase 1 end price
        mu_consol = prices[n_phase1 - 1]
        dW = rng.normal(0, np.sqrt(self.dt), n_phase2)
        for i in range(n_phase2):
            idx = n_phase1 + i
            if idx >= self.n_steps:
                break
            S = prices[idx - 1]
            drift = theta_consol * (mu_consol - S) * self.dt
            diffusion = sigma_down * S * dW[i]
            prices[idx] = max(S + drift + diffusion, self.S0 * 0.30)

        # Phase 3: Mild recovery GBM
        if n_phase3 > 0:
            start_idx = n_phase1 + n_phase2
            S = prices[start_idx - 1]
            dW = rng.normal(0, np.sqrt(self.dt), n_phase3)
            for i in range(n_phase3):
                idx = start_idx + i
                if idx >= self.n_steps:
                    break
                S = S * np.exp(
                    (mu_up - 0.5 * sigma_up ** 2) * self.dt + sigma_up * dW[i]
                )
                prices[idx] = max(S, self.S0 * 0.30)

        return prices

    # ─── batch generators ────────────────────────────────────

    def generate_batch(
        self,
        path_type: str,
        n_paths: int = None,
        params: Optional[Dict[str, Any]] = None,
        base_seed: Optional[int] = 42,
    ) -> list:
        """
        Generate N paths of a given type.
        path_type: 'gbm', 'chop', 'v_reversal', 'trend'
        Returns list of numpy arrays.
        """
        n_paths = n_paths if n_paths is not None else config.N_PATHS
        params = params or {}
        paths = []

        for i in range(n_paths):
            seed = None if base_seed is None else base_seed + i
            if path_type == "gbm":
                p = self.gbm(seed=seed, **params)
            elif path_type == "chop":
                p = self.chop_ou(seed=seed, **params)
            elif path_type == "v_reversal":
                p = self.v_reversal(seed=seed, **params)
            elif path_type == "trend":
                p = self.trend_down_recovery(seed=seed, **params)
            else:
                raise ValueError(f"Unknown path_type: {path_type}")
            paths.append(p)
        return paths

    # ─── stress test batch ───────────────────────────────────

    def stress_batch_gbm(self, n_per_sigma: int = 20, base_seed: int = 42) -> Dict[float, list]:
        """Run GBM paths at 5 different sigma levels."""
        sigmas = [0.6, 0.8, 1.0, 1.5, 2.0]
        results = {}
        for sigma in sigmas:
            results[sigma] = self.generate_batch(
                "gbm", n_per_sigma, {"sigma": sigma}, base_seed
            )
        return results

    def stress_batch_v_reversal(self, base_seed: int = 42) -> list:
        """
        Run V-reversal paths across parameter matrix:
        D in {3,5,8,12}, T_crash in {5,10,20} → 12 combinations, sampled.
        """
        paths = []
        seed = base_seed
        for drop in [3.0, 5.0, 8.0, 12.0]:
            for t_crash in [5, 10, 20]:
                for recovery in [0.5, 2.0, 5.0]:
                    p = self.v_reversal(
                        drop=drop, t_crash=t_crash, recovery=recovery, seed=seed
                    )
                    paths.append({
                        "path": p,
                        "params": {"drop": drop, "t_crash": t_crash, "recovery": recovery},
                    })
                    seed += 1
        return paths
