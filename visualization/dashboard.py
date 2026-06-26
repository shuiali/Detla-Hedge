"""
visualization/dashboard.py — Delta-Grid Dynamic Hedge System

5-panel interactive matplotlib dashboard with animation, sliders, and buttons.

Panels:
  1. Price chart + grid overlay + entry/close/mirror markers
  2. Combined P&L chart (Combined P&L, Option P&L, Hedge P&L + T + shading)
  3. Payoff curve (static reference, moving cursor)
  4. Event log table (live, last 20 events)
  5. KPI summary box

Controls:
  Sliders: σ (volatility), Steps (path duration), Δ-Step (grid delta spacing),
           RatchetS (step size to lock profit), RatchetF (fraction of profit to lock),
           MirrorB (mirror resize band percentage)
  Buttons: GBM, Chop, Trend, V-Crash, Run 100, PLAY/PAUSE, STEP, Reset, FullChart, Export Log
"""

from __future__ import annotations
import numpy as np
import matplotlib
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.widgets import Slider, Button
from typing import Optional, List, Dict, Any
import threading
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
from core.payoff_curve import PayoffCurve
from simulation.backtester import Backtester, PathResult

# Use TkAgg if available for better interactive support; fallback gracefully
try:
    matplotlib.use("TkAgg")
except Exception:
    pass

plt.style.use("dark_background")

# ─── Color palette ──────────────────────────────────────────
C_BG        = "#0d1117"
C_PANEL     = "#161b22"
C_PRICE     = "#58a6ff"
C_COMBINED  = "#3fb950"
C_OPTION    = "#ff7b72"
C_HEDGE     = "#79c0ff"
C_TARGET    = "#d29922"
C_GRID      = "#30363d"
C_ENTRY     = "#f0883e"
C_TP        = "#3fb950"
C_SL        = "#f85149"
C_LOCKED    = "#238636"
C_OPEN      = "#1f6feb"
C_TEXT      = "#c9d1d9"
C_ACCENT    = "#8b949e"


class Dashboard:
    """
    Interactive 5-panel backtesting dashboard.
    Call .show() to launch.
    """

    def __init__(self, curve: PayoffCurve = None):
        self.curve = curve if curve is not None else PayoffCurve()
        self.backtester = Backtester(self.curve)

        # Current simulation state
        self._current_result: Optional[PathResult] = None
        self._batch_results: Dict[str, List[PathResult]] = {}
        self._anim_step: int = 0
        self._playing: bool = False

        # Current parameters (from sliders)
        self._sigma = config.SIGMA_DEFAULT
        self._n_steps = config.N_STEPS
        self._delta_step = config.DELTA_STEP
        self._r_step = config.RATCHET_STEP
        self._r_frac = config.RATCHET_FRAC
        self._m_band = config.BAND_PCT

        self._build_figure()
        self._build_controls()
        self._connect_events()

        # Initialize with a default path so it's not empty
        self._run_path("gbm")

    # ─── figure layout ──────────────────────────────────────

    def _build_figure(self):
        """Construct the 5-panel GridSpec layout."""
        self.fig = plt.figure(figsize=(20, 13), facecolor=C_BG)
        self.fig.canvas.manager.set_window_title("Delta-Grid Hedge System — Backtester v3")

        # Reserve bottom area for controls
        gs_main = gridspec.GridSpec(
            3, 3,
            figure=self.fig,
            left=0.05, right=0.98,
            top=0.96, bottom=0.22,
            hspace=0.45, wspace=0.30,
            height_ratios=[5, 4, 3],
            width_ratios=[1.2, 1.2, 1.0]
        )

        # Panel 1: Price chart (spans 2 cols, top row)
        self.ax_price = self.fig.add_subplot(gs_main[0, :2])
        self.ax_price.set_facecolor(C_PANEL)
        self.ax_price.set_title("Price Path + Grid Overlay", color=C_TEXT, fontsize=10, pad=4)
        self.ax_price.set_ylabel("SOL Price (USDC)", color=C_TEXT, fontsize=8)
        self.ax_price.tick_params(colors=C_ACCENT, labelsize=7)

        # Panel 2: Combined P&L (spans 2 cols, mid row)
        self.ax_pnl = self.fig.add_subplot(gs_main[1, :2])
        self.ax_pnl.set_facecolor(C_PANEL)
        self.ax_pnl.set_title("Combined P&L vs Target T", color=C_TEXT, fontsize=10, pad=4)
        self.ax_pnl.set_ylabel("P&L (USDC)", color=C_TEXT, fontsize=8)
        self.ax_pnl.tick_params(colors=C_ACCENT, labelsize=7)

        # Panel 3: Payoff curve (top-right)
        self.ax_payoff = self.fig.add_subplot(gs_main[0, 2])
        self.ax_payoff.set_facecolor(C_PANEL)
        self.ax_payoff.set_title("Payoff Curve", color=C_TEXT, fontsize=9, pad=4)
        self.ax_payoff.set_ylabel("PnL", color=C_TEXT, fontsize=8)
        self.ax_payoff.set_xlabel("SOL Price →", color=C_TEXT, fontsize=7)
        self.ax_payoff.tick_params(colors=C_ACCENT, labelsize=7)

        # Panel 4: Event log (bottom-left)
        self.ax_log = self.fig.add_subplot(gs_main[2, :2])
        self.ax_log.set_facecolor(C_PANEL)
        self.ax_log.set_title("Event Log", color=C_TEXT, fontsize=9, pad=4)
        self.ax_log.axis("off")

        # Panel 5: KPI summary (spans row 1-2, right col)
        self.ax_kpi = self.fig.add_subplot(gs_main[1:, 2])
        self.ax_kpi.set_facecolor(C_PANEL)
        self.ax_kpi.set_title("KPI Summary", color=C_TEXT, fontsize=9, pad=4)
        self.ax_kpi.axis("off")

        # Draw static payoff curve immediately
        self._draw_payoff_curve()

    # ─── controls ───────────────────────────────────────────

    def _build_controls(self):
        """Build sliders and buttons in the bottom control area."""
        fig = self.fig
        slider_color = C_PANEL

        def make_slider(left, bottom, label, valmin, valmax, valinit, valstep=None):
            ax = fig.add_axes([left, bottom, 0.12, 0.015], facecolor=slider_color)
            kw = dict(valmin=valmin, valmax=valmax, valinit=valinit,
                      color=C_ACCENT, track_color=C_PANEL)
            if valstep is not None:
                kw["valstep"] = valstep
            sl = Slider(ax, label, **kw)
            sl.label.set_color(C_TEXT)
            sl.label.set_fontsize(7)
            sl.valtext.set_color(C_ACCENT)
            sl.valtext.set_fontsize(7)
            return sl

        row1 = 0.16
        self.sl_sigma      = make_slider(0.06, row1, "σ",          0.30, 2.50, self._sigma,      0.05)
        self.sl_steps      = make_slider(0.22, row1, "Steps",      100,  1000, self._n_steps,    50)
        self.sl_dstep      = make_slider(0.38, row1, "Δ-Step",     0.02, 0.15, self._delta_step, 0.01)
        self.sl_r_step     = make_slider(0.54, row1, "RatchetS",   0.10, 0.60, self._r_step,     0.05)
        self.sl_r_frac     = make_slider(0.70, row1, "RatchetF",   0.10, 0.60, self._r_frac,     0.05)
        self.sl_m_band     = make_slider(0.86, row1, "MirrorB",    0.01, 0.10, self._m_band,     0.01)

        # ── Path-type buttons ──────────────────────────────
        btn_y = 0.10
        btn_w = 0.065
        btn_h = 0.025
        btn_gap = 0.072

        def make_btn(left, label, color=C_PANEL):
            ax = fig.add_axes([left, btn_y, btn_w, btn_h])
            ax.set_facecolor(color)
            b = Button(ax, label, color=color, hovercolor=C_ACCENT)
            b.label.set_color(C_TEXT)
            b.label.set_fontsize(8)
            return b

        self.btn_gbm      = make_btn(0.05,        "GBM")
        self.btn_chop     = make_btn(0.05 + btn_gap,   "Chop")
        self.btn_trend    = make_btn(0.05 + 2*btn_gap,  "Trend")
        self.btn_vreversal= make_btn(0.05 + 3*btn_gap,  "V-Crash")
        self.btn_run100   = make_btn(0.05 + 4*btn_gap,  "Run 100", color="#1f3a1f")
        self.btn_play     = make_btn(0.05 + 5*btn_gap,  "Play")
        self.btn_step     = make_btn(0.05 + 6*btn_gap,  "Step")
        self.btn_reset    = make_btn(0.05 + 7*btn_gap,  "Reset")
        self.btn_fullchart= make_btn(0.05 + 8*btn_gap,  "FullChart")
        self.btn_exportlog= make_btn(0.05 + 9*btn_gap,  "Export Log")

        # Status bar at very bottom
        self.ax_status = fig.add_axes([0.05, 0.015, 0.93, 0.020], facecolor=C_BG)
        self.ax_status.axis("off")
        self.status_text = self.ax_status.text(
            0, 0.5,
            "Ready. Select a path type to run a backtest.",
            color=C_ACCENT, fontsize=8, va="center",
        )

    # ─── event connections ──────────────────────────────────

    def _connect_events(self):
        self.btn_gbm.on_clicked(lambda e: self._run_path("gbm"))
        self.btn_chop.on_clicked(lambda e: self._run_path("chop"))
        self.btn_trend.on_clicked(lambda e: self._run_path("trend"))
        self.btn_vreversal.on_clicked(lambda e: self._run_path("v_reversal"))
        self.btn_run100.on_clicked(lambda e: self._run_batch_all())
        self.btn_play.on_clicked(self._toggle_play)
        self.btn_step.on_clicked(self._step_animation)
        self.btn_reset.on_clicked(self._reset_animation)
        self.btn_fullchart.on_clicked(lambda e: self._spawn_full_chart())
        self.btn_exportlog.on_clicked(lambda e: self._export_event_log())

        self.sl_sigma.on_changed(lambda v: setattr(self, "_sigma", v))
        self.sl_steps.on_changed(lambda v: setattr(self, "_n_steps", int(v)))
        self.sl_dstep.on_changed(self._on_dstep_change)
        self.sl_r_step.on_changed(lambda v: setattr(self, "_r_step", v))
        self.sl_r_frac.on_changed(lambda v: setattr(self, "_r_frac", v))
        self.sl_m_band.on_changed(lambda v: setattr(self, "_m_band", v))

    def _on_dstep_change(self, val):
        """Changing delta_step requires rebuilding the payoff curve + engine."""
        self._delta_step = val
        config.DELTA_STEP = val
        self.curve = PayoffCurve()
        self.backtester = Backtester(self.curve)
        self._draw_payoff_curve()
        self.fig.canvas.draw_idle()

    # ─── run handlers ───────────────────────────────────────

    def _run_path(self, path_type: str):
        """Run a single path and draw the full result."""
        config.DELTA_STEP   = self._delta_step
        config.RATCHET_STEP = self._r_step
        config.RATCHET_FRAC = self._r_frac
        config.BAND_PCT     = self._m_band

        params = {}
        if path_type == "gbm":
            params = {"sigma": self._sigma}
        elif path_type == "v_reversal":
            params = {"drop": 5.0, "t_crash": 10, "recovery": 2.0}

        self._set_status(f"Running {path_type}... sigma={self._sigma:.2f}")
        self.fig.canvas.draw_idle()

        self.curve = PayoffCurve()
        self.backtester = Backtester(self.curve)
        result = self.backtester.run_single(
            path_type, params, seed=None, n_steps=int(self._n_steps)
        )
        self._current_result = result
        self._anim_step = len(result.prices)  # show full path
        self._draw_full_result(result)
        a_str = "A=PASS" if result.criterion_a else "A=FAIL"
        c_str = "C=PASS" if result.criterion_c else "C=FAIL"
        self._set_status(
            f"{path_type.upper()} | T={result.T:.4f} | Final={result.kpis['final_combined_pnl']:.4f} | "
            f"{a_str} | {c_str}"
        )
        self.fig.canvas.draw_idle()

    def _run_batch_all(self):
        """Run 100 paths for all 4 types in a background thread."""
        self._set_status("Running 100 paths × 4 types... (this may take ~10s)")
        self.fig.canvas.draw_idle()

        def worker():
            config.DELTA_STEP  = self._delta_step
            config.RATCHET_STEP = self._r_step
            config.RATCHET_FRAC = self._r_frac
            config.BAND_PCT     = self._m_band
            self.curve = PayoffCurve()
            self.backtester = Backtester(self.curve)
            results = self.backtester.run_stress_batch(n_paths_per_type=100)
            self._batch_results = results
            report = self.backtester.validation_report(results)
            self.backtester.print_validation_report(report)
            self.fig.canvas.draw_idle()
            gate = "PASS" if report["both_gates_pass"] else "FAIL"
            self._set_status(f"Batch complete. Gate A+C: {gate} | See terminal for details.")

        t = threading.Thread(target=worker, daemon=True)
        t.start()

    # ─── animation controls ─────────────────────────────────

    def _toggle_play(self, event):
        if self._current_result is None:
            return
        self._playing = not self._playing
        self.btn_play.label.set_text("Pause" if self._playing else "Play")
        if self._playing:
            self._anim_step = 0
            self._animate()

    def _animate(self):
        if not self._playing or self._current_result is None:
            return
        r = self._current_result
        if self._anim_step >= len(r.prices):
            self._playing = False
            self.btn_play.label.set_text("Play")
            return
        self._draw_partial_result(r, self._anim_step)
        self._anim_step += 3  # speed: 3 bars per frame
        self.fig.canvas.draw_idle()
        self.fig.canvas.start_event_loop(0.05)
        self.fig.canvas.flush_events()
        if self._playing:
            self.fig.canvas.manager.window.after(50, self._animate)

    def _step_animation(self, event):
        if self._current_result is None:
            return
        self._playing = False
        self.btn_play.label.set_text("Play")
        r = self._current_result
        self._anim_step = min(self._anim_step + 1, len(r.prices))
        self._draw_partial_result(r, self._anim_step)
        self.fig.canvas.draw_idle()

    def _reset_animation(self, event):
        self._playing = False
        self._anim_step = 0
        self.btn_play.label.set_text("Play")
        if self._current_result:
            self._draw_full_result(self._current_result)
            self.fig.canvas.draw_idle()

    def _spawn_full_chart(self):
        """Spawn a new full-screen figure for the price chart."""
        if not self._current_result:
            return
        
        fig2 = plt.figure(figsize=(16, 9), facecolor=C_BG)
        fig2.canvas.manager.set_window_title("Delta-Grid Hedge System — Full Price Chart")
        ax = fig2.add_subplot(111)
        ax.set_facecolor(C_PANEL)
        
        # Save current axes reference temporarily, redirect drawing
        old_ax_price = self.ax_price
        self.ax_price = ax
        
        r = self._current_result
        n = min(self._anim_step, len(r.prices))
        if n == 0:
            n = len(r.prices)
            
        prices = r.prices[:n]
        bars = r.bars[:n]
        
        self._draw_panel1_price(r, prices, bars)
        
        # Restore ax
        self.ax_price = old_ax_price
        plt.show(block=False)

    # ─── drawing: full/partial result ────────────────────────

    def _draw_full_result(self, r: PathResult):
        self._draw_partial_result(r, len(r.prices))

    def _draw_partial_result(self, r: PathResult, n_bars: int):
        """Draw panels 1, 2, 4, 5 with the first n_bars of data."""
        n = min(n_bars, len(r.prices))
        prices = r.prices[:n]
        bars   = r.bars[:n]
        opt_pnl  = r.option_pnl_series[:n]
        lkd_pnl  = r.locked_pnl_series[:n]
        opn_pnl  = r.open_pnl_series[:n]
        comb_pnl = r.combined_pnl_series[:n]
        T = r.T

        self._draw_panel1_price(r, prices, bars)
        self._draw_panel2_pnl(bars, opt_pnl, lkd_pnl, opn_pnl, comb_pnl, T)
        self._draw_panel5_log(r.event_log)
        if n >= len(r.prices):
            self._draw_panel6_kpi(r.kpis)

    # ─── Panel 1: Price chart ────────────────────────────────

    def _draw_panel1_price(self, r: PathResult, prices: np.ndarray, bars: list):
        ax = self.ax_price
        ax.cla()
        ax.set_facecolor(C_PANEL)
        ax.set_title(
            f"Price Path [{r.path_type.upper()}] | "
            f"Short Entries={r.kpis['n_entries']} | Ratchet Locks={r.kpis['n_ratchet_locks']}",
            color=C_TEXT, fontsize=10, pad=4
        )
        ax.set_ylabel("SOL Price (USDC)", color=C_TEXT, fontsize=8)
        ax.tick_params(colors=C_ACCENT, labelsize=7)

        # Price line
        ax.plot(bars, prices, color=C_PRICE, lw=1.2, zorder=5, label="Price")

        # Grid levels
        for lvl in self.curve.grid_levels:
            ax.axhline(lvl, color=C_GRID, lw=0.6, ls="--", zorder=1)

        # Event markers
        entry_bars, entry_prices = [], []
        close_bars, close_prices = [], []
        buy_bars, buy_prices = [], []
        sell_bars, sell_prices = [], []
        lock_bars, lock_prices = [], []

        for ev in r.event_log:
            b = ev["bar"]
            if b >= len(bars):
                continue
            et = ev["event_type"]
            if et in ("ENTRY", "ENTRY_FILL"):
                entry_bars.append(b); entry_prices.append(ev.get("plot_price", ev["price"]))
            elif et == "STOP_CLOSE" or et.startswith("TP"):
                close_bars.append(b); close_prices.append(ev.get("plot_price", ev["price"]))
            elif et == "MIRROR_BUY":
                buy_bars.append(b); buy_prices.append(ev.get("plot_price", ev["price"]))
            elif et == "MIRROR_SELL":
                sell_bars.append(b); sell_prices.append(ev.get("plot_price", ev["price"]))
            elif et == "RATCHET_LOCK":
                lock_bars.append(b); lock_prices.append(ev.get("plot_price", ev["price"]))

        if entry_bars:
            ax.scatter(entry_bars, entry_prices, marker="v", color=C_ENTRY, s=50, zorder=10, label="Short Entry")
        if close_bars:
            ax.scatter(close_bars, close_prices, marker="^", color=C_TP, s=50, zorder=10, label="StopClose")
        if buy_bars:
            ax.scatter(buy_bars, buy_prices, marker="o", color=C_HEDGE, s=35, zorder=9, label="MirrorBuy")
        if sell_bars:
            ax.scatter(sell_bars, sell_prices, marker="s", color="magenta", s=35, zorder=9, label="MirrorSell")
        if lock_bars:
            ax.scatter(lock_bars, lock_prices, marker="D", color=C_TARGET, s=50, zorder=10, label="RatchetLock")

        if len(prices) > 0:
            p_min, p_max = np.min(prices), np.max(prices)
            margin = (p_max - p_min) * 0.2
            if margin < 1e-6:
                margin = prices[0] * 0.05
            ax.set_ylim(p_min - margin, p_max + margin)

        ax.grid(True, color=C_GRID, alpha=0.3, lw=0.5)
        ax.legend(loc="upper right", fontsize=7.5, framealpha=0.3, facecolor=C_PANEL, labelcolor=C_TEXT)
        for spine in ax.spines.values():
            spine.set_color(C_GRID)

    # ─── Panel 2: Combined P&L ───────────────────────────────

    def _draw_panel2_pnl(self, bars, opt_pnl, lkd_pnl, opn_pnl, comb_pnl, T):
        ax = self.ax_pnl
        ax.cla()
        ax.set_facecolor(C_PANEL)
        ax.set_title("Combined P&L vs Target T", color=C_TEXT, fontsize=10, pad=4)
        ax.set_ylabel("P&L (USDC)", color=C_TEXT, fontsize=8)
        ax.tick_params(colors=C_ACCENT, labelsize=7)

        hedge_pnl = [l + o for l, o in zip(lkd_pnl, opn_pnl)]

        ax.plot(bars, opt_pnl,   color=C_OPTION,   lw=1.0, ls="--", alpha=0.8, label="Option PnL")
        ax.plot(bars, hedge_pnl, color=C_HEDGE,    lw=1.0, ls="--", alpha=0.8, label="Hedge PnL")
        ax.plot(bars, comb_pnl,  color=C_COMBINED, lw=1.8, label="Combined PnL")

        if bars:
            ax.axhline(T,         color=C_TARGET, lw=1.2, ls="--", label=f"T={T:.3f}")
            ax.axhline(0.5 * T,   color=C_TARGET, lw=0.8, ls=":",  alpha=0.6, label="0.5T")
            ax.axhline(0,         color=C_ACCENT, lw=0.6, ls=":")

            # Shade area between combined PnL and T
            arr = np.array(comb_pnl)
            t_arr = np.full_like(arr, T)
            ax.fill_between(bars, arr, t_arr, where=arr >= t_arr, alpha=0.15, color=C_COMBINED, label="Above T")
            ax.fill_between(bars, arr, t_arr, where=arr < t_arr, alpha=0.15, color=C_OPTION, label="Below T")

            # Acceptable zone (0.5T to T)
            ax.axhspan(0.5 * T, T, alpha=0.05, color=C_TP)

        ax.legend(loc="upper right", fontsize=7.5, framealpha=0.3, facecolor=C_PANEL, labelcolor=C_TEXT)
        ax.grid(True, color=C_GRID, alpha=0.3, lw=0.5)
        for spine in ax.spines.values():
            spine.set_color(C_GRID)

    # ─── Panel 3: Payoff curve ───────────────────────────────

    def _draw_payoff_curve(self, current_price: Optional[float] = None):
        ax = self.ax_payoff
        ax.cla()
        ax.set_facecolor(C_PANEL)
        ax.set_title("Payoff Curve (locked at entry)", color=C_TEXT, fontsize=9, pad=4)
        ax.set_ylabel("PnL (USDC)", color=C_TEXT, fontsize=8)
        ax.set_xlabel("SOL Price →", color=C_TEXT, fontsize=7)
        ax.tick_params(colors=C_ACCENT, labelsize=7)

        curve = self.curve
        T = curve.T
        prices_arr = np.linspace(*curve.price_range, 300)
        pnl_arr = np.array([curve.pnl(p) for p in prices_arr])

        # Color by zone
        green = pnl_arr >= T
        orange = (pnl_arr >= 0) & ~green
        red = pnl_arr < 0

        ax.plot(prices_arr[green],  pnl_arr[green],  color=C_TP,     lw=1.5)
        ax.plot(prices_arr[orange], pnl_arr[orange], color=C_ENTRY,  lw=1.5)
        ax.plot(prices_arr[red],    pnl_arr[red],    color=C_SL,     lw=1.5)

        ax.axhline(T, color=C_TARGET, lw=1.0, ls="--", label=f"T={T:.3f}")
        ax.axhline(0, color=C_ACCENT, lw=0.6, ls=":")

        # Grid level markers
        for p_i in curve.grid_levels:
            ax.axvline(p_i, color=C_GRID, lw=0.5, ls="--", alpha=0.7)

        # Current price cursor
        if current_price is not None:
            ax.axvline(current_price, color=C_PRICE, lw=1.2, ls="-", alpha=0.9, label=f"S={current_price:.2f}")

        ax.legend(loc="upper right", fontsize=7, framealpha=0.3, facecolor=C_PANEL, labelcolor=C_TEXT)
        ax.grid(True, color=C_GRID, alpha=0.3, lw=0.5)
        for spine in ax.spines.values():
            spine.set_color(C_GRID)

    # ─── Panel 4: Event log ──────────────────────────────────

    def _draw_panel5_log(self, event_log: List[Dict]):
        ax = self.ax_log
        ax.cla()
        ax.set_facecolor(C_PANEL)
        ax.set_title(f"Event Log ({len(event_log)} events)", color=C_TEXT, fontsize=9, pad=4)
        ax.axis("off")

        last_20 = event_log
        if not last_20:
            ax.text(0.5, 0.5, "No events yet.", color=C_ACCENT,
                    ha="center", va="center", transform=ax.transAxes, fontsize=8)
            return

        headers = ["Bar", "Exec", "Plot", "Event", "Lvl", "Size", "PnL", "CombPnL"]
        col_x = [0.01, 0.11, 0.22, 0.34, 0.55, 0.64, 0.75, 0.88]
        row_h = 1.0 / (len(last_20) + 2)

        # Headers
        for i, h in enumerate(headers):
            ax.text(col_x[i], 1 - row_h * 0.5, h,
                    color=C_ACCENT, fontsize=7.5, fontweight="bold",
                    transform=ax.transAxes, va="top")

        # Rows
        color_map = {
            "ENTRY": C_ENTRY, "ENTRY_FILL": C_ENTRY,
            "STOP_CLOSE": C_TP,
            "RATCHET_LOCK": C_TARGET,
            "MIRROR_BUY": C_HEDGE,
            "MIRROR_SELL": "magenta",
            "MIRROR_CLOSE": C_SL,
        }

        for row_idx, ev in enumerate(last_20):
            y = 1 - row_h * (row_idx + 1.5)
            et = ev["event_type"]
            row_color = color_map.get(et, C_TEXT)
            if et.startswith("TP"):
                row_color = C_TP

            vals = [
                str(ev["bar"]),
                f"{ev.get('exec_price', ev['price']):.3f}",
                f"{ev.get('plot_price', ev['price']):.3f}",
                et[:12],
                str(ev["level"]),
                f"{ev['size']:.3f}",
                f"{ev['profit_loss']:+.3f}",
                f"{ev['combined_pnl']:.3f}",
            ]
            for ci, v in enumerate(vals):
                ax.text(col_x[ci], y, v, color=row_color, fontsize=7,
                        transform=ax.transAxes, va="center")

    # ─── Panel 5: KPI summary ────────────────────────────────

    def _draw_panel6_kpi(self, kpis: Dict[str, Any]):
        ax = self.ax_kpi
        ax.cla()
        ax.set_facecolor(C_PANEL)
        ax.set_title("KPI Summary", color=C_TEXT, fontsize=10, pad=4)
        ax.axis("off")

        T = kpis["target_T"]

        def kpi_row(label, value, pass_fail=None):
            color = C_TEXT
            if pass_fail is True:
                color = C_TP
            elif pass_fail is False:
                color = C_SL
            return label, str(value), color

        rows = [
            kpi_row("Target T",          f"{T:.4f} USDC"),
            kpi_row("Final PnL",         f"{kpis['final_combined_pnl']:.4f}"),
            kpi_row("Deviation",         f"{kpis['deviation']:+.4f}  ({kpis['deviation_pct']:+.1f}%)"),
            kpi_row("Path Minimum",      f"{kpis['path_minimum']:.4f}"),
            kpi_row("Max Drawdown",      f"{kpis['peak_to_trough_drawdown']:.4f}"),
            kpi_row("Short Entries",     f"{kpis['n_entries']}"),
            kpi_row("Ratchet Locks",     f"{kpis['n_ratchet_locks']}"),
            kpi_row("Locked Profit L",   f"{kpis['locked_profit']:.4f} USDC"),
            kpi_row("Taker Fees",        f"{kpis['total_taker_fees']:.4f} USDC"),
            kpi_row("Maker Ratio",       f"{kpis['maker_ratio']:.1%}"),
            kpi_row("Criterion A",       "PASS" if kpis["criterion_a_pass"] else "FAIL", kpis["criterion_a_pass"]),
            kpi_row("Criterion C",       "PASS" if kpis["criterion_c_pass"] else "FAIL", kpis["criterion_c_pass"]),
            kpi_row("V-Reversal",        "Detected" if kpis["v_reversal_detected"] else "None"),
        ]

        row_h = 1.0 / (len(rows) + 1)
        for i, (label, val, color) in enumerate(rows):
            y = 1 - row_h * (i + 0.8)
            ax.text(0.02, y, label + ":", color=C_ACCENT, fontsize=8.5,
                    transform=ax.transAxes, va="center")
            ax.text(0.55, y, val, color=color, fontsize=8.5,
                    transform=ax.transAxes, va="center", fontweight="bold")

    # ─── status bar ─────────────────────────────────────────

    def _set_status(self, msg: str):
        self.status_text.set_text(msg)
        self.fig.canvas.draw_idle()

    # ─── event log export ────────────────────────────────────

    def _export_event_log(self):
        """Export the event log of the current path to CSV and clipboard."""
        if not self._current_result or not self._current_result.event_log:
            self._set_status("No event log to export.")
            return

        import csv
        import io
        import datetime

        log = self._current_result.event_log
        
        # Build CSV string
        buf = io.StringIO()
        fieldnames = [
            "bar",
            "price",
            "exec_price",
            "trigger_price",
            "plot_price",
            "event_type",
            "level",
            "size",
            "profit_loss",
            "combined_pnl",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(log)
        csv_str = buf.getvalue()

        # Save to file in the workspace root
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        fpath = os.path.join(root_dir, f"event_log_{ts}.csv")
        
        try:
            with open(fpath, "w", newline="") as f:
                f.write(csv_str)
            file_ok = True
        except Exception as e:
            file_ok = False
            print(f"[Export Error] Failed to write CSV file: {e}")

        # Copy to clipboard
        clipboard_ok = False
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            root.clipboard_clear()
            root.clipboard_append(csv_str)
            root.update()
            root.destroy()
            clipboard_ok = True
        except Exception:
            pass

        if not clipboard_ok:
            try:
                import subprocess
                process = subprocess.Popen(['clip'], stdin=subprocess.PIPE, text=True)
                process.communicate(input=csv_str)
                clipboard_ok = True
            except Exception:
                pass

        # Display status report
        status_parts = []
        if file_ok:
            fname = os.path.basename(fpath)
            status_parts.append(f"Saved to {fname}")
            try:
                print(f"\n[Export] Saved event log ({len(log)} rows) to: {fpath}")
            except UnicodeEncodeError:
                safe_fpath = fpath.encode('ascii', errors='replace').decode('ascii')
                print(f"\n[Export] Saved event log ({len(log)} rows) to: {safe_fpath}")
        else:
            status_parts.append("Save file failed")

        if clipboard_ok:
            status_parts.append("copied to clipboard")
            print("[Export] Copied event log to clipboard.")
        else:
            status_parts.append("clipboard copy failed")

        status_msg = " | ".join(status_parts)
        self._set_status(f"Export log: {status_msg}")

    # ─── show ────────────────────────────────────────────────

    def show(self):
        """Launch the dashboard (blocking)."""
        print("\n[Dashboard] Launching. Use buttons to run paths.")
        print(f"[Dashboard] PayoffCurve: T={self.curve.T:.4f}, "
              f"{len(self.curve.grid_levels)} grid levels")
        self.curve.describe()
        plt.show(block=True)
