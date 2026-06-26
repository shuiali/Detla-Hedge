"""
simulation/backtester.py — Delta-Grid Dynamic Hedge System

Single-path runner and batch runner.
Connects PayoffCurve → OrderBook → HedgeEngine → PnLLedger → PathSimulator.

Usage:
    backtester = Backtester(curve)
    result = backtester.run_single("gbm", sigma=0.8, seed=42)
    batch   = backtester.run_batch("v_reversal", n_paths=100)
    report  = backtester.validation_report(batch_results)
"""

from __future__ import annotations
from typing import Dict, Any, List, Optional
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
from core.payoff_curve import PayoffCurve
from core.order_book import OrderBook
from core.hedge_engine import HedgeEngine
from core.pnl_ledger import PnLLedger
from simulation.path_simulator import PathSimulator


# ─────────────────────────────────────────────────────────────
# PathResult  — full output from one simulation run
# ─────────────────────────────────────────────────────────────

class PathResult:
    """Stores all data from a single path simulation."""
    def __init__(
        self,
        path_type: str,
        prices: np.ndarray,
        kpis: Dict[str, Any],
        option_pnl_series: List[float],
        locked_pnl_series: List[float],
        open_pnl_series: List[float],
        combined_pnl_series: List[float],
        event_log: List[Dict],
        engine_snapshot: List[Dict],
        params: Dict[str, Any],
    ):
        self.path_type = path_type
        self.prices = prices
        self.kpis = kpis
        self.option_pnl_series = option_pnl_series
        self.locked_pnl_series = locked_pnl_series
        self.open_pnl_series = open_pnl_series
        self.combined_pnl_series = combined_pnl_series
        self.event_log = event_log
        self.engine_snapshot = engine_snapshot
        self.params = params
        self.bars = list(range(len(prices)))

    @property
    def T(self) -> float:
        return self.kpis["target_T"]

    @property
    def criterion_a(self) -> bool:
        return self.kpis["criterion_a_pass"]

    @property
    def criterion_c(self) -> bool:
        return self.kpis["criterion_c_pass"]


# ─────────────────────────────────────────────────────────────
# Backtester
# ─────────────────────────────────────────────────────────────

class Backtester:
    """
    Runs single and batch backtests for the Delta-Grid Hedge System.

    Each run creates fresh instances of OrderBook, HedgeEngine, PnLLedger.
    The PayoffCurve is shared (locked at construction, reused across paths).
    """

    def __init__(self, curve: PayoffCurve = None):
        self.curve = curve if curve is not None else PayoffCurve()
        self.simulator = PathSimulator(S0=self.curve.S0)

    def run_single(
        self,
        path_type: str = "gbm",
        params: Optional[Dict[str, Any]] = None,
        seed: Optional[int] = 42,
        n_steps: Optional[int] = None,
    ) -> PathResult:
        """
        Run one complete backtest path.

        path_type: 'gbm', 'chop', 'v_reversal', 'trend'
        params: path-specific parameters (sigma, drop, theta, etc.)
        seed: RNG seed for reproducibility
        """
        params = params or {}
        n_steps = n_steps or config.N_STEPS
        self.simulator.n_steps = n_steps

        # Generate price path
        prices = self._generate_path(path_type, params, seed)

        # Fresh components for this run
        ob = OrderBook()
        ledger = PnLLedger(self.curve)
        engine = HedgeEngine(self.curve, ob, ledger)

        # Series accumulators
        option_pnl_series = []
        locked_pnl_series = []
        open_pnl_series = []
        combined_pnl_series = []

        # Run tick-by-tick simulation
        for bar_idx, price in enumerate(prices):
            # Step engine (state machine + fill processing)
            engine.step(price, bar_idx)

            # Record PnL snapshot
            snap = ledger.snapshot(price, bar_idx)
            option_pnl_series.append(snap["option_pnl"])
            locked_pnl_series.append(snap["locked_hedge_pnl"])
            open_pnl_series.append(snap["open_hedge_pnl"])
            combined_pnl_series.append(snap["combined_pnl"])

        # Compute KPIs
        kpis = ledger.compute_kpis()
        kpis["path_type"] = path_type
        kpis["seed"] = seed
        kpis["n_steps"] = n_steps

        return PathResult(
            path_type=path_type,
            prices=prices,
            kpis=kpis,
            option_pnl_series=option_pnl_series,
            locked_pnl_series=locked_pnl_series,
            open_pnl_series=open_pnl_series,
            combined_pnl_series=combined_pnl_series,
            event_log=list(ledger.event_log),
            engine_snapshot=engine.get_state_snapshot(),
            params=params,
        )

    def run_batch(
        self,
        path_type: str = "gbm",
        n_paths: int = None,
        params: Optional[Dict[str, Any]] = None,
        base_seed: int = 42,
        n_steps: Optional[int] = None,
        progress_callback=None,
    ) -> List[PathResult]:
        """
        Run N paths of a given type and collect all results.
        progress_callback(i, n) called after each path (for dashboard progress bar).
        """
        n_paths = n_paths or config.N_PATHS
        results = []
        for i in range(n_paths):
            seed = base_seed + i
            result = self.run_single(path_type, params, seed, n_steps)
            results.append(result)
            if progress_callback:
                progress_callback(i + 1, n_paths)
        return results

    def run_stress_batch(
        self,
        n_paths_per_type: int = 100,
        base_seed: int = 42,
        progress_callback=None,
    ) -> Dict[str, List[PathResult]]:
        """
        Run full stress test: all 4 path types, N paths each.
        Returns dict keyed by path_type.
        """
        results = {}
        path_types = [
            ("gbm",        {}),
            ("chop",       {}),
            ("v_reversal", {}),
            ("trend",      {}),
        ]
        for pt, params in path_types:
            results[pt] = self.run_batch(
                pt, n_paths_per_type, params, base_seed, progress_callback=progress_callback
            )
        return results

    # ─── validation report ───────────────────────────────────

    def validation_report(
        self, batch_results: Dict[str, List[PathResult]]
    ) -> Dict[str, Any]:
        """
        Check Gate A and Gate C across all path types.
        Also computes aggregate statistics per path type.
        """
        report = {
            "gate_a_pass": True,
            "gate_c_pass": True,
            "by_type": {},
        }

        for path_type, results in batch_results.items():
            n = len(results)
            if n == 0:
                continue

            a_passes = sum(1 for r in results if r.criterion_a)
            c_passes = sum(1 for r in results if r.criterion_c)
            v_violations = sum(1 for r in results if r.kpis.get("v_reversal_violation"))

            a_rate = a_passes / n
            c_rate = c_passes / n
            v_violation_rate = v_violations / n

            deviations = [r.kpis["deviation"] for r in results]
            minimums = [r.kpis["path_minimum"] for r in results]
            final_pnls = [r.kpis["final_combined_pnl"] for r in results]
            T = results[0].T

            type_report = {
                "n_paths": n,
                "target_T": T,
                "criterion_a_rate": a_rate,
                "criterion_c_rate": c_rate,
                "gate_a_pass": a_rate >= config.CRITERION_A_RATE,
                "gate_c_pass": c_rate >= config.CRITERION_C_RATE,
                "v_violation_rate": v_violation_rate,
                "v_violation_pass": v_violation_rate < 0.05,
                "mean_deviation": float(np.mean(deviations)),
                "std_deviation": float(np.std(deviations)),
                "mean_path_min": float(np.mean(minimums)),
                "worst_path_min": float(np.min(minimums)),
                "mean_final_pnl": float(np.mean(final_pnls)),
                "median_final_pnl": float(np.median(final_pnls)),
                "mean_n_entries": float(np.mean([r.kpis["n_entries"] for r in results])),
                "mean_ratchet_locks": float(np.mean([r.kpis["n_ratchet_locks"] for r in results])),
                "mean_locked_profit": float(np.mean([r.kpis["locked_profit"] for r in results])),
                "mean_total_taker_fees": float(np.mean([r.kpis["total_taker_fees"] for r in results])),
            }
            report["by_type"][path_type] = type_report

            if not type_report["gate_a_pass"]:
                report["gate_a_pass"] = False
            if not type_report["gate_c_pass"]:
                report["gate_c_pass"] = False

        report["both_gates_pass"] = report["gate_a_pass"] and report["gate_c_pass"]
        return report

    def print_validation_report(self, report: Dict[str, Any]) -> None:
        """Pretty-print the validation report to console."""
        print("\n" + "=" * 70)
        print("VALIDATION REPORT — Delta-Grid Hedge System")
        print("=" * 70)

        overall = "PASS" if report["both_gates_pass"] else "FAIL"
        print(f"\nOverall: {overall}")
        print(f"  Gate A (>={config.CRITERION_A_RATE:.0%} within +/-10% of T): "
              f"{'PASS' if report['gate_a_pass'] else 'FAIL'}")
        print(f"  Gate C (>={config.CRITERION_C_RATE:.0%} above 50%T):       "
              f"{'PASS' if report['gate_c_pass'] else 'FAIL'}")

        for pt, r in report["by_type"].items():
            print(f"\n-- {pt.upper()} ({r['n_paths']} paths, T={r['target_T']:.4f})")
            a_sym = "PASS" if r["gate_a_pass"] else "FAIL"
            c_sym = "PASS" if r["gate_c_pass"] else "FAIL"
            print(f"   Criterion A: {r['criterion_a_rate']:.1%} {a_sym}  "
                  f"(need >={config.CRITERION_A_RATE:.0%})")
            print(f"   Criterion C: {r['criterion_c_rate']:.1%} {c_sym}  "
                  f"(need >={config.CRITERION_C_RATE:.0%})")
            print(f"   V-reversal violation: {r['v_violation_rate']:.1%}  "
                  f"{'PASS' if r['v_violation_pass'] else 'FAIL'} (target <5%)")
            print(f"   Mean deviation: {r['mean_deviation']:+.4f}  "
                  f"Std: {r['std_deviation']:.4f}")
            print(f"   Mean final PnL: {r['mean_final_pnl']:.4f}  "
                  f"Worst path min: {r['worst_path_min']:.4f}")
            print(f"   Avg entries: {r['mean_n_entries']:.1f}  "
                  f"Avg Ratchet Locks: {r['mean_ratchet_locks']:.1f}  "
                  f"Avg Locked Profit: {r['mean_locked_profit']:.4f}")
            print(f"   Avg taker fees: {r['mean_total_taker_fees']:.4f} USDC")

        print("\n" + "=" * 70)
        if not report["both_gates_pass"]:
            print("ACTION: Adjust DELTA_STEP and/or RATCHET parameters in config.py and rerun.")
        else:
            print("Both gates pass. System is validated for paper trading.")
        print("=" * 70 + "\n")

    # ─── helper ──────────────────────────────────────────────

    def _generate_path(
        self, path_type: str, params: Dict, seed: Optional[int]
    ) -> np.ndarray:
        if path_type == "gbm":
            return self.simulator.gbm(seed=seed, **params)
        elif path_type == "chop":
            return self.simulator.chop_ou(seed=seed, **params)
        elif path_type == "v_reversal":
            return self.simulator.v_reversal(seed=seed, **params)
        elif path_type == "trend":
            return self.simulator.trend_down_recovery(seed=seed, **params)
        else:
            raise ValueError(f"Unknown path_type: '{path_type}'. "
                             f"Use: 'gbm', 'chop', 'v_reversal', 'trend'")
