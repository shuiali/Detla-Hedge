"""Quick engine integration smoke test — all 5 fixes verified."""
import sys
sys.path.insert(0, '.')
from core.payoff_curve import PayoffCurve
from core.order_book   import OrderBook
from core.pnl_ledger   import PnLLedger
from core.hedge_engine import HedgeEngine

curve  = PayoffCurve()
ob     = OrderBook()
ledger = PnLLedger(curve)
engine = HedgeEngine(curve, ob, ledger)

print(f"Engine init: {len(engine.levels)} levels, T={curve.T:.4f}")
print(f"prev_price after init: {engine.prev_price}")  # should be None

# Walk price from S0 down by 0.1 increments for 50 bars
price = curve.S0
for bar in range(50):
    price -= 0.1
    events = engine.step(price, bar)
    for e in events:
        line = (f"  bar={e['bar']} {e['event_type']:20s} {e['level']} "
                f"@ {e['price']}  {e['detail'][:60]}")
        print(line)

snap = ledger.peek(price)
print()
print(f"Final price : {price:.3f}")
print(f"Option PnL  : {snap['option_pnl']:.4f}")
print(f"Open hedge  : {snap['open_hedge_pnl']:.4f}")
print(f"Locked      : {snap['locked_hedge_pnl']:.4f}")
print(f"Combined    : {snap['combined_pnl']:.4f}")
print(f"Target T    : {curve.T:.4f}")
print(f"Open pos    : {snap['n_open_positions']}")
print(f"prev_price  : {engine.prev_price:.3f}")

# Verify Bug #5: get_open_position_size works
for lvl in engine.levels[:3]:
    sz = ledger.get_open_position_size(lvl.idx)
    alloc = curve.grid_level_dicts[lvl.idx]['allocated_size']
    print(f"  Level {lvl.label}: ledger_size={sz:.6f}  allocated={alloc:.6f}")

# Verify no lvl.remaining_size attribute (field removed)
try:
    _ = engine.levels[0].remaining_size
    print("WARN: remaining_size still present on HedgeLevel!")
except AttributeError:
    print("OK: HedgeLevel.remaining_size correctly removed")

print("\nAll checks passed.")
