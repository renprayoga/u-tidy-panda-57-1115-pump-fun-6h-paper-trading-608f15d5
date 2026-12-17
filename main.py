"""Tidy Ladder: risk-first accelerating-momentum ladder for pump.fun curves.

Design notes (from studying the dev window and the public leaderboard's
shape, not from any other entry's code):

* Fresh launches are mostly bundled dumps, so a curve must age a few hundred
  slots before it can be bought at all.
* Ignition is a *short* tape event: over the last ~45 slots net SOL must be
  flowing in, from several distinct buyers, with the newer half of the
  window at least as strong as the older half (acceleration), price up a
  moderate amount and sitting near the window high. A 90-second window was
  tried first and systematically bought the top; the tape has to be short.
* The first buy is a probe. Size is added in slices only while price holds
  at/above the last buy and net inflow continues, up to a stake capped by
  both equity and a small share of the curve's real reserve (a position
  large versus the reserve pays its own impact twice and cannot exit).
* Exits are whole-position and mechanical: hard stop versus cost, trailing
  stop from the peak price once in profit, flow-fade exit, and a time limit
  that only a clear winner may outlive. One partial skim banks part of a
  large multiple; near graduation half is banked into strength.
* Equity drawdown throttles, then halts, new entries. A pacing guardrail
  opens tiny probe round trips on liquid curves if distinct coins traded
  lag the pace needed for the template's 20-coin / 0.01 SOL round-trip bar.

Deterministic: no clock, no randomness, no environment; candidates are
sorted by (-score, mint) and only mints touched by the batch are scanned.
The vendored SDK shim owns the wire protocol.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- ignition tape ----------------------------------------------------------
WINDOW_SLOTS = 45
FADE_SLOTS = 20
MIN_AGE_SLOTS = 500
MIN_REAL_SOL = 6.0
MAX_REAL_SOL = 75.0
MIN_NET_SOL = 1.2
MIN_BUYS = 3
MIN_BUYERS = 6
MIN_PRICE_UP = 0.04
MAX_PRICE_UP = 1.20
NEAR_HIGH = 0.93
ACCEL_MIN = 0.9
MAX_BUYER_SHARE = 0.65
CREATOR_SELL_MAX_SOL = 0.3
MAX_ENTRIES_PER_MINT = 3
REENTRY_COOLDOWN_SLOTS = 200

# --- sizing -----------------------------------------------------------------
INITIAL_SOL = 0.025            # at 10 SOL equity; scaled by equity/10
ADD_SOL = 0.08
ADD_MIN_MULT = 1.8        # adds only to proven winners, never to hope:
                          # on the dev window pyramiding into ordinary
                          # strength systematically bought the top
ADD_COOLDOWN_SLOTS = 6
STAKE_FRAC_EQUITY = 0.06
STAKE_FRAC_REAL = 0.02
MAX_EXPOSURE_FRAC = 0.30
MIN_SLICE_SOL = 0.012
BUY_SLIPPAGE_BPS = 1800
SELL_SLIPPAGE_BPS = 10000

# --- exits ------------------------------------------------------------------
STOP_MULT = 0.78
TRAIL_ARM_MULT = 1.15
TRAIL_DROP = 0.30
MAX_HOLD_SLOTS = 1800
HOLD_IF_UP_MULT = 1.35
FADE_NET_SOL = -0.8
SKIM_MULT = 1.6
SKIM_FRAC = 0.50
GRADUATION_REAL_SOL = 74.0

# --- portfolio guardrails ---------------------------------------------------
DD_THROTTLE = 0.14
DD_HALT = 0.32
GUARDRAIL_TARGET = 24
GUARDRAIL_PACE_S = 4 * 3600   # reach the distinct-coin bar by ~4h in
PROBE_HOLD_SLOTS = 300        # probes exit fast: they exist for the bar


class Mint:
    __slots__ = ("created_slot", "creator", "tape", "entries",
                 "cooldown_until", "creator_sold")

    def __init__(self, slot):
        self.created_slot = slot
        self.creator = None
        self.tape = deque()        # (slot, signed_sol, user, is_buy, price)
        self.entries = 0
        self.cooldown_until = -1
        self.creator_sold = deque()  # (slot, sol)


class Position:
    __slots__ = ("first_slot", "peak_price", "last_buy_price",
                 "last_add_slot", "skimmed", "grad_banked", "is_probe")

    def __init__(self, slot, price, is_probe=False):
        self.first_slot = slot
        self.peak_price = price
        self.last_buy_price = price
        self.last_add_slot = -10 ** 9
        self.skimmed = False
        self.grad_banked = False
        self.is_probe = is_probe


mints = {}
meta = {}
bought_mints = set()
start_ts = None
last_now = 0
equity_peak = 0.0


def _price(curve):
    return curve.virtual_quote_reserves / max(curve.virtual_token_reserves, 1)


def _liq_sol(curve, tokens):
    if tokens <= 0 or curve.virtual_token_reserves <= 0:
        return 0.0
    vq, vt = curve.virtual_quote_reserves, curve.virtual_token_reserves
    return max(0.0, vq - (vq * vt) / (vt + tokens)) / SOL


def _prune(m, slot):
    horizon = slot - WINDOW_SLOTS
    while m.tape and m.tape[0][0] < horizon:
        m.tape.popleft()
    while m.creator_sold and m.creator_sold[0][0] < horizon:
        m.creator_sold.popleft()


def _tape_stats(m, slot):
    net = buy = sell = 0.0
    buys = 0
    buyers = {}
    high = 0.0
    first_price = None
    mid = slot - WINDOW_SLOTS // 2
    net_old = net_new = 0.0
    fade_net = 0.0
    for s, signed, user, is_buy, price in m.tape:
        net += signed
        if s < mid:
            net_old += signed
        else:
            net_new += signed
        if s >= slot - FADE_SLOTS:
            fade_net += signed
        if first_price is None:
            first_price = price
        high = max(high, price)
        if is_buy:
            buys += 1
            buy += signed
            buyers[user] = buyers.get(user, 0.0) + signed
        else:
            sell -= signed
    return net, buy, sell, buys, buyers, high, first_price, net_old, net_new, fade_net


def _observe(state, batch):
    touched, seen = [], set()
    for e in batch["events"]:
        mint = e["mint"]
        m = mints.get(mint)
        if m is None:
            m = mints[mint] = Mint(e["slot"])
        if e["event"] == "CreateEvent":
            m.created_slot = e["slot"]
            m.creator = e.get("creator") or e.get("user")
        elif e["event"] == "TradeEvent":
            try:
                sol = int(e.get("sol_amount") or 0) / SOL
                vq = int(e["virtual_quote_reserves"])
                vt = int(e["virtual_token_reserves"])
            except (TypeError, ValueError, KeyError):
                continue
            is_buy = bool(e.get("is_buy"))
            user = e.get("user") or ""
            m.tape.append((e["slot"], sol if is_buy else -sol, user, is_buy,
                           vq / max(vt, 1)))
            if not is_buy and m.creator is not None and user == m.creator:
                m.creator_sold.append((e["slot"], sol))
            if m.creator is None:
                m.creator = e.get("creator")
            _prune(m, e["slot"])
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
    return touched


def _ignition(m, curve, slot):
    real = curve.real_quote_reserves / SOL
    if curve.complete or not (MIN_REAL_SOL <= real <= MAX_REAL_SOL):
        return None
    if slot - m.created_slot < MIN_AGE_SLOTS:
        return None
    if m.entries >= MAX_ENTRIES_PER_MINT or slot < m.cooldown_until:
        return None
    _prune(m, slot)
    net, buy, sell, buys, buyers, high, first_price, net_old, net_new, _ = \
        _tape_stats(m, slot)
    if net < MIN_NET_SOL or buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return None
    price = _price(curve)
    if first_price is None or first_price <= 0:
        return None
    up = price / first_price - 1.0
    if not (MIN_PRICE_UP <= up <= MAX_PRICE_UP):
        return None
    if high <= 0 or price < NEAR_HIGH * high:
        return None
    if net_new < ACCEL_MIN * max(net_old, 0.0):
        return None
    if buy > 0 and max(buyers.values()) > MAX_BUYER_SHARE * buy:
        return None
    if sum(s for _, s in m.creator_sold) > CREATOR_SELL_MAX_SOL:
        return None
    return net / max(real, 1.0) + 0.04 * len(buyers) + up


def on_batch(state, batch):
    global start_ts, last_now, equity_peak
    slot = batch["slot"]
    for e in batch["events"]:
        raw = e.get("timestamp")
        if raw is not None:
            try:
                last_now = max(last_now, int(raw))
            except (TypeError, ValueError):
                pass
    if start_ts is None and last_now > 0:
        start_ts = last_now
    touched = _observe(state, batch)

    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    scale = max(0.2, min(3.0, (state.cash / SOL) / 10.0))

    liq = {}
    equity = state.cash / SOL
    for mint, hold in state.positions.items():
        curve = state.curves.get(mint)
        value = _liq_sol(curve, hold.token_amount) if curve else 0.0
        liq[mint] = value
        equity += value
    equity = max(equity, 0.01)
    equity_peak = max(equity_peak, equity)
    drawdown = 1.0 - equity / equity_peak if equity_peak > 0 else 0.0

    pending_buy, pending_sell = {}, set()
    for p in state.pending.values():
        if p.order["side"] == "buy":
            pending_buy[p.order["mint"]] = \
                pending_buy.get(p.order["mint"], 0) + int(p.order["quote_lamports"])
        else:
            pending_sell.add(p.order["mint"])

    orders = []

    # --- exits --------------------------------------------------------------
    for mint in sorted(state.positions):
        if len(orders) >= max_orders or mint in pending_sell:
            continue
        hold = state.positions[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = _price(curve)
        pm = meta.get(mint)
        if pm is None:
            pm = meta[mint] = Position(slot, price)
        pm.peak_price = max(pm.peak_price, price)
        cost = hold.cost_lamports / SOL
        mult = liq.get(mint, 0.0) / cost if cost > 0 else 0.0
        m = mints.get(mint)
        fade_net = 0.0
        if m is not None:
            _prune(m, slot)
            fade_net = _tape_stats(m, slot)[9]
        real = curve.real_quote_reserves / SOL

        sell_frac = 0.0
        if pm.is_probe and slot - pm.first_slot >= PROBE_HOLD_SLOTS:
            sell_frac = 1.0
        elif mult <= STOP_MULT and cost >= MIN_SLICE_SOL:
            sell_frac = 1.0
        elif mult >= TRAIL_ARM_MULT and price <= (1.0 - TRAIL_DROP) * pm.peak_price:
            sell_frac = 1.0
        elif fade_net <= FADE_NET_SOL and mult < 1.3:
            sell_frac = 1.0
        elif slot - pm.first_slot >= MAX_HOLD_SLOTS and mult < HOLD_IF_UP_MULT:
            sell_frac = 1.0
        elif real >= GRADUATION_REAL_SOL and not pm.grad_banked:
            sell_frac, pm.grad_banked = 0.5, True
        elif mult >= SKIM_MULT and not pm.skimmed:
            sell_frac, pm.skimmed = SKIM_FRAC, True
        if sell_frac <= 0:
            continue
        tokens = hold.token_amount if sell_frac >= 1.0 \
            else int(hold.token_amount * sell_frac)
        if tokens <= 0:
            continue
        orders.append({"side": "sell", "mint": mint, "token_amount": tokens,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})
        if sell_frac >= 1.0:
            if m is not None:
                m.cooldown_until = slot + REENTRY_COOLDOWN_SLOTS
            meta.pop(mint, None)

    # --- pyramid adds on held winners ---------------------------------------
    deployed = sum(liq.values()) + sum(pending_buy.values()) / SOL
    for mint in sorted(state.positions):
        if len(orders) >= max_orders or mint in pending_sell:
            continue
        curve = state.curves.get(mint)
        pm = meta.get(mint)
        m = mints.get(mint)
        if curve is None or curve.complete or pm is None or m is None:
            continue
        if slot - pm.last_add_slot < ADD_COOLDOWN_SLOTS:
            continue
        price = _price(curve)
        if price < 0.995 * pm.last_buy_price:
            continue
        _prune(m, slot)
        if _tape_stats(m, slot)[0] <= 0:
            continue
        hold = state.positions[mint]
        cost = hold.cost_lamports / SOL
        mult = liq.get(mint, 0.0) / cost if cost > 0 else 0.0
        if mult < ADD_MIN_MULT:
            continue
        real = curve.real_quote_reserves / SOL
        stake = min(equity * STAKE_FRAC_EQUITY, real * STAKE_FRAC_REAL)
        held = liq.get(mint, 0.0) + pending_buy.get(mint, 0) / SOL
        room = equity * MAX_EXPOSURE_FRAC - deployed
        amount_sol = min(state.max_buy_lamports(mint) / SOL * 0.98,
                         ADD_SOL * scale, stake - held, room,
                         free / SOL - tx / SOL)
        if amount_sol < MIN_SLICE_SOL:
            continue
        amount = int(amount_sol * SOL)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        deployed += amount_sol
        pm.last_add_slot = slot
        pm.last_buy_price = price
        if amount >= int(0.01 * SOL):
            bought_mints.add(mint)

    # --- new entries ----------------------------------------------------------
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    elapsed = (last_now - start_ts) if start_ts is not None else 0
    pace_target = GUARDRAIL_TARGET * min(1.0, elapsed / GUARDRAIL_PACE_S)
    guardrail = len(bought_mints) < pace_target and elapsed > 1800
    candidates = []
    for mint in touched:
        if mint in state.positions or mint in pending_buy:
            continue
        curve = state.curves.get(mint)
        m = mints.get(mint)
        if curve is None or m is None:
            continue
        score = _ignition(m, curve, slot)
        if score is not None:
            candidates.append((score, mint, False))
        elif guardrail and mint not in bought_mints and not curve.complete:
            real = curve.real_quote_reserves / SOL
            if 4.0 <= real <= 70.0 and slot - m.created_slot >= MIN_AGE_SLOTS:
                candidates.append((0.001, mint, True))
    candidates.sort(key=lambda c: (-c[0], c[1]))

    for score, mint, is_probe in candidates:
        if len(orders) >= max_orders or slots_free <= 0:
            break
        if drawdown > DD_HALT and not is_probe:
            break
        curve = state.curves[mint]
        room = equity * MAX_EXPOSURE_FRAC - deployed
        want = MIN_SLICE_SOL * 1.5 if is_probe else INITIAL_SOL * scale
        if drawdown > DD_THROTTLE and not is_probe:
            want *= 0.5
        amount_sol = min(state.max_buy_lamports(mint) / SOL * 0.98, want,
                         room, free / SOL - tx / SOL)
        if amount_sol < MIN_SLICE_SOL:
            continue
        amount = int(amount_sol * SOL)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        deployed += amount_sol
        slots_free -= 1
        mints[mint].entries += 1
        pm = Position(slot, _price(curve), is_probe=is_probe)
        pm.last_add_slot = slot
        pm.last_buy_price = _price(curve)
        meta[mint] = pm
        if amount >= int(0.01 * SOL):
            bought_mints.add(mint)

    ordered_now = {o["mint"] for o in orders}
    for mint in list(meta):
        if (mint not in state.positions and mint not in pending_buy
                and mint not in ordered_now):
            meta.pop(mint, None)
    return orders[:max_orders]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
