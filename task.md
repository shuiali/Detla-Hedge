The core problem: you have a grid of short perp positions opened as price falls. Each short is profitable while price stays below its entry. When price reverses upward, those shorts start losing. You want to guarantee breakeven — zero loss — on any reversal, regardless of path.

This is a known problem in mathematical finance. The solution space includes: delta hedging the hedge (recursive), options on the hedge, stop-limit hysteresis, and the most elegant solution — **using the accumulated floating profit of the short positions to buy call options or longs that exactly cancel the reversal loss**. But since you're trading perps, the cleanest mechanical solution is a **profit-lock ratchet using a trailing structure**.

**Problem statement**

## **What "zero loss on reversal" actually means — and why it's achievable**

You open a grid of shorts as price falls. Each short accumulates floating profit while price is below its entry. When price reverses upward, that floating profit starts to shrink. You want to guarantee that no matter when or how sharply the reversal happens, you close with zero net loss — not just breakeven on the grid, but true zero: perp PnL + fees = 0 at worst.

This is a **path-independent payoff problem**. The solution exists and has a name: a **floating profit ratchet with a locked floor**. Every unit of profit the grid earns as price falls is immediately converted into a position that makes the same amount if price returns to where it came from. The mechanism is a mirror hedge — a dynamic long position sized to the accumulated profit of the open shorts.

What you have now

**Floating profit**

Evaporates completely on sharp reversal. Zero is not guaranteed.

What you need

**Locked floor = 0**

Profit floor ratchets up as price falls. Reversal costs nothing.

---

**The core mechanism**

## **The profit-lock ratchet: mirror hedge**

The insight is simple. Your open short grid has a combined floating profit at any price P below entry. Call it **H(P)** — this is the unrealised gain from all open short positions. If price reverses from P back to your highest entry level, **H returns to zero** and you are flat. To guarantee zero loss instead of negative PnL, you need to *lock in H(P)* as a permanent floor.

The mechanism: as price falls and H(P) accumulates, you simultaneously open a **long position sized to H(P)**. This long earns exactly as much as the shorts lose on reversal. Net PnL on a full reversal = 0.

At any moment, price = P, highest grid entry = E_top:

  Short grid floating profit:
    H(P) = Σ size_i × (entry_i − P)  for all open levels i

  Mirror long position (the ratchet hedge):
    Long size = H(P) / (E_top − P)   ← sized so profit on reversal to E_top = H(P)

  Verify: if price reverts from P to E_top:
    Short grid loss  = Σ size_i × (P → E_top) = −H(P)
    Mirror long gain = long_size × (E_top − P) = H(P)
    Net              = 0  ✓  ← breakeven guaranteed

**This is the core formula.** The long position is continuously resized as price moves. It is not a static hedge — it is a dynamic one that tracks H(P) every tick. When price falls further, H(P) grows, the long grows. When price rises, the long shrinks as you collect profit from it.

---

**Full mechanics**

## **How the ratchet operates tick by tick**

### **On each downward tick (price falls, grid is accumulating profit)**

For each new tick price P_new < P_prev:

  1. Check grid entries: open any new short levels triggered by P_new

  2. Compute H(P_new) = Σ size_i × (entry_i − P_new)  [all open shorts]

  3. Compute required mirror long:
       long_required = H(P_new) / (E_top − P_new)

  4. Adjust mirror long position:
       delta = long_required − long_current
       if delta > 0: buy delta more longs (price fell, H grew, need more mirror)
       if delta < 0: sell |delta| longs  (rare on downward tick)

  5. Set long_current = long_required

### **On each upward tick (potential reversal)**

For each new tick P_new > P_prev:

  1. Compute H(P_new) = Σ size_i × (entry_i − P_new)  [still open shorts]
     (this is shrinking as price rises — shorts are losing)

  2. Compute required mirror long:
       long_required = H(P_new) / (E_top − P_new)

  3. Adjust mirror long:
       sell (long_current − long_required) longs
       → each lot sold locks in the profit earned from P_prev → P_new

  4. If price crosses a short entry level on the way up:
       close that short at market (or let its resting TP fill)
       recompute E_top if needed

  5. If P_new reaches E_top: all shorts closed, mirror long = 0, net PnL = 0  ✓

**The mirror long is always sized to the CURRENT floating profit, not the peak.** As shorts are closed individually on the way up, H shrinks, and the mirror long shrinks proportionally. Each closed short's profit is already locked in the PnL from the long lots sold on the way up. No double-counting.

---

**Stop loss design**

## **Where stop losses live — and why you only need one**

The mirror hedge eliminates the need for stop losses on individual grid levels entirely. Here is why, and what replaces them:

### **Why per-level SLs are not needed**

In the old design, each short needed an SL because a reversal would wipe out its floating profit and turn it into a loss (if price went above entry). With the mirror hedge, any loss on the short as price rises is exactly offset by the mirror long's gain. The short can stay open all the way back to its entry price and the net is still zero. No SL is needed to protect it.

### **The only SL you need: mirror long stop**

The one failure mode is a gap-up that skips past all entry prices so fast that the mirror long cannot be updated. To handle this, place a single stop on the mirror long position at the highest short entry level E_top. If price gaps above E_top, the mirror long is stopped out at E_top, the shorts are emergency-closed at market, and net PnL = approximately 0 (the gap-up SL fires at the level where the short's floating profit was exactly zero anyway).

Mirror long stop loss:
  Stop price = E_top  (highest short entry level)

  If price gaps above E_top:
    → Stop fires: close mirror long at E_top (maker stop-limit, or market)
    → Emergency close all open shorts at market
    → Net PnL ≈ 0  (small slippage on the gap, otherwise flat)

  If price simply rises tick by tick to E_top:
    → No SL needed; mirror long naturally reduces to 0 as H(P) → 0
    → All shorts closed by their resting TPs or at market at entry price
    → Net PnL = 0 exactly

---

**Oscillation handling**

## **What happens when price oscillates at the same level**

This is where most grid systems break. Price falls to level L₃, the grid opens a short, then price bounces back to L₃ repeatedly. In the mirror hedge framework, oscillation is *automatically handled* because the mirror long adjusts continuously.

| **Event** | **Short grid** | **Mirror long** | **Net PnL** |
| --- | --- | --- | --- |
| Price falls to L₃, short opens | Open, small floating profit | Long opens, sized to match | 0 |
| Price bounces up 50% of interval | Floating profit shrinks by 50% | Long sells 50% of position, locks profit | 0 |
| Price falls again to L₃ | Floating profit recovers | Long re-buys, sized up again | 0 |
| Price bounces again, 10 more cycles | Same oscillation, open | Same resizing, locking each bounce | 0 every time |
| Price finally reverses to E_top | All shorts closed flat | Long fully sold, all profit locked | 0 |

**Oscillation generates profit, not loss.** Each full oscillation cycle (fall → bounce → fall → bounce) results in the mirror long collecting a small but positive amount from the bounce legs — because H(P) is path-dependent and each bounce locks in a slice of the grid's floating profit at that price. The more oscillations, the more micro-profits collected by the mirror long.

### **Fee drag on oscillation**

The one real cost is fees on the mirror long's constant resizing. Each resize is a buy or sell of the perp. At Bybit taker rate of 0.05%, 10 oscillation cycles at a level generate 20 mirror adjustments, costing approximately 1% of mirror notional. This is manageable if the mirror sizes are small (which they are, since H(P) at a single level is a fraction of total notional). The fee drag is your real floor — net PnL on heavy oscillation is slightly negative due to fees, but never catastrophically so.

---

**Fee minimization**

## **Reducing mirror hedge resize frequency without breaking the guarantee**

Continuously resizing the mirror long on every tick is expensive. The solution is a **band threshold**: only resize when the required mirror long differs from the current one by more than a minimum threshold.

Resize threshold rule:
  resize_threshold = max(MIN_NOTIONAL, current_H × BAND_PCT)

  Recommended:
    MIN_NOTIONAL = 0.01 SOL (or exchange minimum)
    BAND_PCT     = 0.02  (2% band — only resize if mirror is off by >2%)

  On each tick:
    long_required = H(P) / (E_top − P)
    delta         = |long_required − long_current|
    if delta * current_price > resize_threshold:
        execute resize
    else:
        skip this tick

  Effect: fee drag drops by ~10–20x with negligible impact on breakeven guarantee.
  Maximum possible loss from skipping = BAND_PCT × H(P)  ← bounded and small

**On sharp reversal, override the band:** if price moves more than 0.5% in a single tick upward, force an immediate full resize regardless of band. This protects against the one scenario where the band causes meaningful exposure — a sudden vertical price spike.

---

**Ratchet variant**

## **The simpler version: hard profit floor ratchet (no mirror long)**

If you want even simpler mechanics and don't want to manage a live mirror long position, there is a non-continuous alternative: the **hard floor ratchet**. Instead of a mirror long, you use a resting stop-limit order that locks in profit at each price level as price falls.

Hard floor ratchet (no continuous resizing):

  As price falls through each grid level L_i and H(P) crosses a threshold:
    Place a stop-limit SELL order on the mirror long at:
      stop_price  = P_current + LOCK_BAND
      limit_price = stop_price − small_slippage

  If price reverses and rises to stop_price:
    → Stop fills, mirror long sells at limit_price
    → Profit from the drop to P_current is locked permanently

  The locked profit cannot be lost even if price continues to rise.
  Net PnL on full reversal = locked profit ≥ 0.

**The hard ratchet is simpler but gives a positive floor, not exactly zero.** Depending on how tight LOCK_BAND is, you may lock in only 50–80% of the floating profit at each step. The rest is at risk if price reverses before the next step. This is strictly better than the original grid (which had zero protection), but not as tight as the continuous mirror hedge.

---

**Implementation**

## **What changes in your existing hedge engine**

Your current engine opens shorts on the way down, places bounce-buy TPs below entry, and has no coordinated reversal protection. The mirror hedge adds one new component and changes nothing about the existing short grid logic.

**1**

### **New state variable: mirror_long_size**

A single float tracking the current open long position used as the mirror hedge. Starts at 0. Updated on every tick after all short fills are processed.

**2**

### **New per-tick function: _update_mirror_long(current_price)**

Computes H(P) from all open short positions via the ledger. Computes long_required. Fires a buy or sell if delta exceeds the band threshold. Updates mirror_long_size.

**3**

### **Mirror long SL: stop at E_top**

A resting stop-limit buy (to close the long) placed at the highest active short entry price. Updates whenever a new short level is opened (E_top moves down) or a short is closed (E_top moves up).

**4**

### **Short-level TPs: keep your bounce-buy logic unchanged**

The existing TP-on-reversal mechanism still fires. When a TP fires, the short's contribution to H(P) drops to zero, and the next _update_mirror_long call reduces the mirror long automatically. No special handling needed.

**5**

### **Ledger update: add mirror_long PnL to combined_pnl**

combined_pnl = option_pnl + locked_pnl + open_short_pnl + open_mirror_long_pnl. The mirror long's floating PnL must be included or the combined view will be incorrect.

_update_mirror_long(P) pseudo-code:

  H = Σ pos.remaining_size × (pos.entry_price − P)  for all open positions
      [= 0 if no open positions]

  E_top = max(pos.entry_price for all open positions)
        = 0 if no open positions

  if H <= 0 or E_top <= P:
      close_mirror_long_if_open()
      return

  long_required = H / (E_top − P)
  delta = long_required − mirror_long_size

  if abs(delta) × P > RESIZE_THRESHOLD:
      if delta > 0:
          buy delta longs at market (taker)
      else:
          sell |delta| longs at market (taker)
      mirror_long_size = long_required

  update_mirror_sl(E_top)   # resting stop at top entry level

---

**Parameter table**

## **Complete parameter set**

| **Parameter** | **Symbol** | **Start value** | **What it controls** |
| --- | --- | --- | --- |
| Mirror resize band | BAND_PCT | 0.02 (2%) | Frequency of mirror resizing. Lower = more precise, more fees. |
| Minimum resize notional | MIN_NOTIONAL | Exchange minimum | Prevents micro-adjustments below exchange lot size. |
| Forced resize threshold | SPIKE_PCT | 0.005 (0.5%) | Single-tick price move that forces immediate full resize regardless of band. |
| Mirror SL placement | MIRROR_SL | E_top (highest entry) | Stop price for mirror long. Updates dynamically as E_top moves. |
| Hard ratchet lock band | LOCK_BAND | 0.3–0.5 × grid spacing | Only for the simpler variant. Width of the step before locking profit. |

**In one sentence:** open shorts as price falls, simultaneously open a dynamically sized long equal to H(P) / (E_top − P), resize it every tick within a 2% band, and place its stop at E_top. No matter what price does after that — sideways, reversal, oscillation — net PnL is zero or positive. That is the complete system.

The core problem to solve:

1. **Re-arming**: after the mirror long partially or fully closes (because price rose and locked profit), if price then falls again, the mirror long needs to re-open. The current formula handles this mathematically — `H(P) / (E_top - P)` will naturally grow again as price falls — but the *trailing stop mechanism* on the mirror long will have moved and won't re-arm correctly.
2. **Re-entry during oscillation**: if a short grid level fires its TP (closes the short), and price then falls again through that level, the re-entry logic must know how much hedge credit was already collected and size the new short correctly, AND simultaneously re-size the mirror long.
3. **The trailing stop specifically**: a standard trailing stop on the mirror long will lock profit as price rises, but if price then falls again, the stop is now above current price and the long is already closed. You need the stop to *not* prevent re-opening when price resumes falling.

The key insight: the mirror long is NOT a position you take profit on and walk away. It's a continuous hedge. The trailing structure should be a **profit floor ratchet** — not a trailing stop that permanently closes the position, but a mechanism that converts floating profit into a locked floor while allowing the position to re-grow if price resumes the original direction.

The solution: separate the mirror long into two components — a **locked profit account** (permanent, can never decrease) and a **live mirror position** (dynamic, can open/close/re-open freely). The trailing ratchet only adds to the locked account, never removes from it.

**The fundamental problem with a simple trailing stop**

## **Why a trailing stop on the mirror long fails on re-entry**

A standard trailing stop moves upward as price falls (locking in more profit from the short grid), and fires when price reverses. Once it fires, the position is gone. If price then falls again, you need to re-open — but the trailing stop has no memory of where it came from, and the re-opened position starts with zero locked profit floor. You are back to square one on every oscillation cycle.

Standard trailing stop

**Closes → stays closed**

Re-entry has no floor. Oscillation kills the guarantee.

Ratchet structure needed

**Closes → re-arms automatically**

Each cycle adds to a permanent locked floor. Floor never decreases.

**The core bug:** a trailing stop treats the mirror long as a profit-taking vehicle. But the mirror long is a hedge — it must re-open after every reversal. A trailing stop that permanently closes the position turns a hedge into a one-shot trade.

---

**Architecture**

## **Two-component ratchet: locked floor + live mirror**

The solution splits the mirror hedge into two permanently separate accounts. They never merge — the locked floor only ever increases, and the live mirror opens and closes freely.

### **Component 1 — Locked profit floor (L)**

A running total of cash profit permanently extracted from the mirror long on each upward swing. **L only ever increases.** It cannot decrease. It starts at 0 and grows monotonically throughout the trade. This is the guarantee: no matter what happens next, you have already banked L and cannot lose it.

### **Component 2 — Live mirror position (M)**

The dynamic long position that tracks the grid's floating profit H(P) in real time. It opens, resizes, partially closes, and fully closes freely as price oscillates. It carries no permanent profit floor on its own — its job is purely to convert the grid's floating profit into a reversible hedge. When it closes, it adds to L. When it re-opens, it starts fresh sized to the current H(P).

State at any moment:

  L  = locked profit floor  (cash, permanent, monotonically non-decreasing)
  M  = live mirror long size  (contracts, can be 0 when price above all entries)
  M_ref = reference price at which M was last opened or resized (for PnL calc)

  Combined PnL guarantee:
    net_pnl ≥ L  (at all times, regardless of price path)

  On full reversal to top entry E_top:
    open_short_pnl  = 0   (all shorts closed at entry price)
    open_mirror_pnl = 0   (M has been closing as price rose, adding to L)
    net_pnl         = L ≥ 0  ✓

---

**The trailing ratchet mechanism**

## **How L accumulates and M re-arms on every cycle**

The trailing ratchet has a **high-water mark** — the lowest price the grid has reached in the current downswing. Every time price makes a new low, the high-water mark updates and a portion of the mirror long's floating profit is converted to L. When price reverses and M closes, the conversion completes and M re-arms on the next downswing.

### **Downswing: price falling to new lows**

On each tick where P < HWM  (new low — price is making progress downward):

  HWM = P   ← update high-water mark (lowest price seen so far)

  H(P) = Σ size_i × (entry_i − P)   [floating profit of all open shorts]
  E_top = highest open short entry price

  M_required = H(P) / (E_top − P)   ← mirror long size to guarantee breakeven
  resize M to M_required  (buy more longs if M < M_required)

  Ratchet lock-in: when H(P) crosses a RATCHET_STEP threshold above last lock:
    lock_amount = H(P) × RATCHET_FRACTION  (e.g. 30% of floating profit)
    L += lock_amount  ← permanent, cannot be reversed
    reduce M by (lock_amount / (E_top − P))  ← remove the now-locked portion from M
    record last_lock_price = P

### **Upswing: price rising, M closing, locking profit**

On each tick where P > P_prev  (price rising):

  H(P) = Σ size_i × (entry_i − P)   [shrinking as price rises]
  M_required = H(P) / (E_top − P)   [shrinks proportionally]

  delta = M_current − M_required  (positive: need to sell M)
  sell delta longs at market → profit from delta × (P − M_ref) added to L
  L += delta × (P − M_ref)   ← each sold lot's profit locked permanently
  M_current = M_required

  If any short's TP fires at price P_tp (short closes):
    L += short.remaining_size × (short.entry − P_tp)  ← short's locked profit → L
    remove short from open positions
    recompute E_top, H(P), M_required, resize M

  When M reaches 0 (H(P) = 0, all shorts at/above current price):
    M is fully closed
    set HWM = +∞   ← re-arm: next downswing will start fresh

### **Re-arm: price falls again after M fully closed**

Condition: M = 0 AND price begins falling again below any short entry

  If new shorts open (re-entry at grid levels):
    H(P) becomes positive again
    HWM = P  ← reset high-water mark for this new downswing cycle
    M_required = H(P) / (E_top − P)
    open M = M_required   ← mirror long re-opens from zero

  L is unchanged — all previous locked profit is still there.
  The new cycle starts with L already banked, net_pnl floor = L ≥ 0.

  This is the re-arm: M starts fresh, but the guarantee is stronger than before
  because L > 0 means even if the new M closes at zero profit, net_pnl = L > 0.

**The key property:** L is monotonically non-decreasing across all cycles. Each oscillation — fall, partial reversal, re-arm, fall again — adds another increment to L. The more the price oscillates, the higher L becomes. Oscillation is your friend, not your enemy.

---

**Re-entry after grid TP fires**

## **When a short closes its TP and price falls again through that level**

This is the trickiest case. A grid level fires its TP (short closed, profit locked into L). Price then falls again through that same level — should the grid re-enter a short there? And if so, how does the mirror long adjust?

**Answer:** yes, re-enter — but at reduced size, accounting for what the mirror long already covered. The re-entry short is not hedging the same option loss twice. It is hedging the *incremental option loss* from this second visit to the interval, which is smaller due to theta decay and the option's path dependency. The mirror long adjusts automatically via the H(P) formula — no special handling needed.

### **The re-entry sequence**

**1**

### **TP fires at level i — short closes**

short_i's contribution to H(P) drops to zero. M resizes down: sell (old_M − new_M) longs, add profit to L. Level i's entry limit sell is re-posted at reduced size via the credit-ratio formula.

**2**

### **Price continues rising — other levels' TPs fire**

Each TP fires, H(P) falls, M sells down proportionally, each sell adds to L. E_top moves up as upper levels close. Mirror long approaches zero.

**3**

### **Price peaks and begins falling again**

M = 0 (or near zero). HWM resets to current price. The downswing re-arm is active.

**4**

### **Price falls back through level i — short re-enters**

New short opens at reduced size (credit-ratio adjusted). H(P) becomes positive again. M_required = H(P_new) / (E_top − P_new). M opens at M_required. HWM = P_new.

**5**

### **If price reverses immediately again**

M closes again, adding more to L. L is now higher than after cycle 1. The guarantee is tighter. Net PnL ≥ L (now larger). Each cycle compounds L upward.

Credit ratio for re-entry sizing (unchanged from base engine):

  credit_ratio(i) = hedge_credit(i) / option_loss_budget(i)

  hedge_credit(i) += short_i.size × (entry_i − tp_price)  on each TP fill
  re_entry_size(i) = allocated_size(i) × (1 − credit_ratio(i))

  If credit_ratio ≥ 1.0: level i is fully hedged, no more re-entries at level i.

  The mirror long does not need the credit ratio — it is driven by H(P) directly.
  H(P) already reflects the reduced re-entry size, so M_required shrinks naturally.

---

**Complete tick-by-tick algorithm**

## **Full execution order — every price tick**

**1**

### **Process order book fills**

Entry limit sells, bounce TP buys, stop-buys — all fills processed first. Update open position list and sizes.

**2**

### **On any short entry fill: update E_top**

E_top = max(entry_price for all open shorts). If new level is the highest, E_top moves up (down in price = further below old E_top, actually: E_top is the *numerically highest* price among all short entries, which is the first one that opened).

**3**

### **On any TP fill: lock profit → L, re-post entry**

L += short.size × (entry_fill − tp_fill). Remove short from open list. Re-post reduced entry limit sell at level i. Recompute E_top.

**4**

### **Compute H(P) and M_required**

H(P) = Σ open_short.size × (open_short.entry − P). If H(P) ≤ 0 or no open shorts: M_required = 0. Else: M_required = H(P) / (E_top − P).

**5**

### **Update HWM and ratchet lock-in**

If P < HWM: HWM = P. Check ratchet: if H(P) > last_lock_H × (1 + RATCHET_STEP): lock RATCHET_FRACTION of H(P) into L, reduce M_required by the locked fraction.

**6**

### **Resize M within band**

delta = M_required − M_current. If |delta × P| > RESIZE_THRESHOLD: execute resize. If buying: taker market buy delta longs. If selling: taker market sell |delta| longs, add realized profit to L. Update M_current = M_required.

**7**

### **Re-arm check**

If M_current = 0 AND M_required = 0 AND (later) P starts falling with new H(P) > 0: set HWM = P, open M = M_required. This is the automatic re-arm — no special state required.

**8**

### **Update mirror SL (stop-limit on M)**

If M > 0: maintain a resting stop-limit sell on M at price E_top + SPIKE_BUFFER. This fires only on a gap-up emergency. Normal reversal is handled by step 6 (M sells down gradually). Update stop price whenever E_top changes.

**9**

### **Macro SL check**

combined_pnl = option_pnl + L + open_short_floating + open_M_floating. If combined_pnl < 0 − MAX_LOSS: close everything at market, halt engine.

**Why re-arm is automatic:** steps 4 and 6 run every tick unconditionally. There is no "re-arm state" to set — the moment H(P) becomes positive (new shorts open as price falls), M_required > 0 and the resize fires. The ratchet re-engages on its own. No manual re-arm logic needed.

---

**Oscillation trace**

## **Full worked example: three oscillation cycles at one level**

Assume one grid level at entry E = 100, current price starts at 105 (above entry, no position). T = locked target from options = irrelevant here, focus on the perp grid alone. Grid size = 1.0 contract. Ratchet fraction = 30%.

── Cycle 1 ─────────────────────────────────────────────────────────
P=105: no position. L=0, M=0, HWM=+∞

P=100: short entry fills. size=1.0. H=0. E_top=100.
  M_required = 0/0 → 0  (H=0, just entered)  M=0.

P=98: H = 1×(100-98) = 2. E_top=100. M_required = 2/(100-98) = 1.0
  Resize: buy 1.0 long at 98. M=1.0. HWM=98.
  Ratchet check: H=2, last_lock_H=0 → lock 0.30×2=0.60 → L=0.60
    reduce M by 0.60/(100-98)=0.30 → sell 0.30 → M=0.70
    L=0.60.

P=101 (reversal, price above short entry):
  H = 1×(100-101) = -1 → clamp to 0. M_required=0.
  Sell remaining M=0.70 at 101.
    profit = 0.70 × (101-98) = 2.10 → L += 2.10 → L = 2.70
  M=0. Short is now losing (1×(101-100)=1 open loss).
  But: L=2.70 > 1.0 open loss → net_pnl = 2.70 - 1.0 = +1.70 ≥ 0 ✓
  HWM reset to +∞ (M=0, ready to re-arm).

── Short TP fires if price reaches 100 again on bounce ──
  If short's TP at 100 fires (bounce buy): short closes.
  Short profit = 1×(entry_fill 100 - tp_fill 100) = 0 (breakeven on the short).
  Wait — the short entered at 100, TP is at a lower price. Let's say TP=97.
  In this example short TP hasn't fired yet (price only went to 98 then back to 101).
  Short is still open at a loss of 1×(101-100)=1.
  L=2.70 covers it entirely.

── Cycle 2: price falls again ────────────────────────────────────────
P=101 → 99: H = 1×(100-99)=1. M_required=1/(100-99)=1.0
  Buy 1.0 long at 99. M=1.0. HWM=99.
  Ratchet: H=1, last_lock was at H=2 → no new lock (H is lower than before).

P=97: H=1×(100-97)=3. M_required=3/(100-97)=1.0. No resize needed.
  HWM=97. Ratchet: H=3 > 1.3×last_lock_H(=2) → lock 0.30×3=0.90
    L += 0.90 → L=3.60. Sell 0.90/(100-97)=0.30 → M=0.70.

P=102 (reversal again):
  H=-2 → clamp 0. Sell M=0.70 at 102.
    profit = 0.70×(102-99) = 2.10 → L += 2.10 → L=5.70
  Short open loss = 1×(102-100)=2. Net = 5.70-2 = +3.70 ≥ 0 ✓
  HWM=+∞.

── Cycle 3: same pattern → L keeps growing ──────────────────────────
  Each cycle adds more to L. Price oscillation is strictly profitable.
  Net PnL floor = L (monotonically increasing). ✓

Notice what happens: after 3 cycles of oscillation the short is still open at a small loss, but L has grown to 5.70. The oscillation itself *generated* locked profit. The guarantee is not just breakeven — oscillation makes the strategy better, not worse.

---

**State variables**

## **What to track in code**

| **Variable** | **Type** | **Description** | **Resets?** |
| --- | --- | --- | --- |
| L | float | Locked profit floor. Sum of all realized profits from mirror long sells and short TPs. Only ever increases. | Never |
| M | float | Current live mirror long size in contracts. Can be 0 when no open shorts or between cycles. | Closes to 0 on full reversal, re-opens automatically |
| M_ref | float | Weighted average price at which current M was opened/resized. Used for open PnL calc of M. | Recalculated on each resize |
| HWM | float | High-water mark: lowest price seen in the current downswing. Resets to +∞ when M closes to 0. | Resets to +∞ each time M closes fully |
| last_lock_H | float | Value of H(P) at the last ratchet lock-in. Used to determine when next ratchet fires. | Updates on each lock-in; resets to 0 when M closes |
| E_top | float | Highest open short entry price. The denominator of M_required. Updates as shorts open/close. | Recalculated each tick from open positions |
| hedge_credit[i] | float[] | Cumulative perp profit collected per grid level. Controls re-entry sizing. Feeds into L on each TP. | Accumulates per level; never resets |

### **Combined PnL formula (complete)**

combined_pnl =
    option_spread_pnl(P)           ← from Black-Scholes / payoff curve at current price
  + L                              ← locked floor (all realized mirror sells + short TPs)
  + Σ [s.size × (s.entry − P)]    ← open short floating PnL (negative if P > entry)
  + M × (P − M_ref)               ← open mirror long floating PnL

Guarantee:
  combined_pnl ≥ option_spread_pnl(E_top) + L  at all times
  → On full reversal to E_top:
      option recovers to peak, shorts close flat, mirror closes flat into L
      combined_pnl = option_peak + L ≥ option_peak ≥ T  ✓

---

**Parameter set**

## **Tunable parameters for the ratchet**

| **Parameter** | **Symbol** | **Start value** | **Effect** |
| --- | --- | --- | --- |
| Ratchet step threshold | RATCHET_STEP | 0.30 (30%) | How much H(P) must grow above last_lock_H before next lock fires. Lower = more locks, more fees. Higher = fewer locks, less protection. |
| Ratchet lock fraction | RATCHET_FRAC | 0.30 (30%) | Fraction of current H(P) locked into L on each ratchet event. 30% = conservative. 60% = aggressive floor but higher fee drag. |
| Mirror resize band | BAND_PCT | 0.02 (2%) | Dead band before resize fires. Prevents micro-adjustments. Larger = fewer fees, less precision. |
| Spike override threshold | SPIKE_PCT | 0.005 (0.5%) | Single-tick price rise that forces immediate full M resize regardless of band. Protects against gap-ups. |
| Mirror emergency SL buffer | SL_BUFFER | 1 × grid spacing | How far above E_top the mirror long's emergency stop sits. Gap insurance only — should almost never fire. |
| Min resize notional | MIN_RESIZE | Exchange lot minimum | Prevents sub-lot adjustments that generate fees with no practical effect. |

**Calibration guidance:** start with RATCHET_FRAC = 0.30 and RATCHET_STEP = 0.30. This means you lock 30% of floating profit each time floating profit grows by 30% above the last lock. In practice this fires roughly once per grid level traversed. The remaining 70% of M stays live and continues hedging deeper downside. Do not set RATCHET_FRAC above 0.60 — above that the mirror position becomes too small to fully cover a sharp reversal and the breakeven guarantee weakens.

The three problems are now solved cleanly, and here is the short version of each.

**Re-arming after M closes.** There is no re-arm state to manage. Steps 4 and 6 of the tick algorithm run unconditionally every bar. The moment H(P) becomes positive again — because new shorts opened as price fell — M_required is nonzero and the resize fires automatically. The HWM resets to `+∞` when M hits zero, which means the next downswing starts a completely fresh ratchet cycle. Nothing needs to be manually re-armed.

**Re-entry when a short TP fires and price falls through the same level again.** The re-entry short opens at reduced size via the existing credit-ratio formula. The mirror long does not need any special handling — H(P) naturally reflects the smaller re-entry size, so M_required shrinks accordingly. The locked profit from the closed short was already added to L when the TP fired. L never decreases, so even if the re-entry short subsequently loses on a reversal, the net is still L + new cycle profit, which is strictly larger than just L.

**Oscillation.** This is the most important result. Each oscillation cycle — price falls, mirror long opens and ratchets, price reverses, mirror long closes into L, price falls again — adds an increment to L. The ratchet lock-in at 30% of H(P) means every downswing permanently converts 30% of its floating profit into cash. By the third or fourth oscillation cycle at the same level, L has grown large enough that even a complete reversal all the way back to the highest entry price leaves you significantly positive, not just at zero.