"""Focused regression checks for the mirror-ratchet hedge engine."""

import sys

sys.path.insert(0, ".")

from core.hedge_engine import HedgeEngine
from core.order_book import OrderBook
from core.payoff_curve import PayoffCurve
from core.pnl_ledger import PnLLedger


def test_tp_handler_closes_and_locks_profit():
    curve = PayoffCurve()
    ledger = PnLLedger(curve)

    ledger.on_entry(0, 100.0, 1.0, 0)
    ledger.on_tp(0, 99.0, 1.0, 1, 1)
    snap = ledger.peek(99.0)

    assert snap["n_open_positions"] == 0
    assert snap["locked_hedge_pnl"] == 1.0
    assert snap["realized_hedge_pnl"] == 1.0


def test_locked_floor_is_monotonic_but_realized_pnl_is_truthful():
    curve = PayoffCurve()
    ledger = PnLLedger(curve)

    ledger.on_mirror_resize(1.0, 100.0, 0.0, 0)
    ledger.on_mirror_resize(-1.0, 90.0, 0.0, 1)
    snap = ledger.peek(90.0)

    assert ledger.locked_pnl == 0.0
    assert snap["realized_hedge_pnl"] == -10.0


def test_fees_reduce_combined_pnl():
    curve = PayoffCurve()
    no_fee = PnLLedger(curve)
    with_fee = PnLLedger(curve)

    no_fee.on_mirror_resize(1.0, 100.0, 0.0, 0)
    with_fee.on_mirror_resize(1.0, 100.0, 0.05, 0)

    assert abs(no_fee.peek(100.0)["combined_pnl"] - with_fee.peek(100.0)["combined_pnl"] - 0.05) < 1e-9


def test_bounce_tp_adds_credit_and_reposts_reduced_entry():
    curve = PayoffCurve()
    order_book = OrderBook()
    ledger = PnLLedger(curve)
    engine = HedgeEngine(curve, order_book, ledger)

    prices = [
        curve.S0,
        73.30,
        73.00,
        72.70,
        73.10,
    ]
    for bar, price in enumerate(prices):
        engine.step(price, bar)

    assert engine.hedge_credit[0] > 0.0
    allocated = curve.grid_level_dicts[0]["allocated_size"]
    reentry_orders = [
        order for order in order_book.open_orders
        if order.level_idx == 0 and order.tag == "entry"
    ]
    assert reentry_orders
    assert reentry_orders[0].size < allocated


def test_upward_grid_exit_flattens_entire_perp_hedge():
    curve = PayoffCurve()
    order_book = OrderBook()
    ledger = PnLLedger(curve)
    engine = HedgeEngine(curve, order_book, ledger)

    prices = [
        curve.S0,
        73.30,
        73.00,
        72.70,
        74.00,
    ]
    last_events = []
    for bar, price in enumerate(prices):
        last_events = engine.step(price, bar)

    snap = ledger.peek(prices[-1])
    event_types = {event["event_type"] for event in last_events}

    assert snap["n_open_positions"] == 0
    assert ledger.M == 0.0
    assert "MIRROR_EMERGENCY_SL" in event_types or "ENTRY_CROSS_CLOSE" in event_types or "GRID_EXIT_CLOSE" in event_types


def test_upward_oscillation_closes_shorts_flat_at_entry():
    curve = PayoffCurve()
    order_book = OrderBook()
    ledger = PnLLedger(curve)
    engine = HedgeEngine(curve, order_book, ledger)

    prices = [
        curve.S0,
        73.3296,
        73.2989,
        73.0687,
        73.0633,
        73.0687,
        73.2555,
        73.3296,
        73.1380,
        73.2337,
        73.3206,
        73.4580,
    ]
    for bar, price in enumerate(prices):
        engine.step(price, bar)
        ledger.snapshot(price, bar)

    negative_stop_closes = [
        row for row in ledger.event_log
        if row["event_type"] == "STOP_CLOSE" and row["profit_loss"] < -1e-9
    ]
    assert negative_stop_closes == []


if __name__ == "__main__":
    test_tp_handler_closes_and_locks_profit()
    test_locked_floor_is_monotonic_but_realized_pnl_is_truthful()
    test_fees_reduce_combined_pnl()
    test_bounce_tp_adds_credit_and_reposts_reduced_entry()
    test_upward_grid_exit_flattens_entire_perp_hedge()
    test_upward_oscillation_closes_shorts_flat_at_entry()
    print("Ratchet regression checks passed.")
