"""BTC scalp race on 1-minute bars — entry bot (Python 3.13, standard library only).

Speaks agent-fun/bars-replay/v1 through the vendored shim (vendor/makefun_bars.py).
One symbol, CBBTC (Coinbase Wrapped BTC on Solana), $1,000 paper USDC.

Strategy — two sleeves, one open position, all integer math, fully deterministic:

* CORE (regime position, up to 90% of equity): the 1-minute market is too quiet
  for frequent trading (a full-size round trip costs ~15-43 bps while a typical
  1-bar move is ~6 bps), so the money is made by holding through real regime
  moves.  Crash entry: 30-bar return < -30 bps with a 60-bar range >= 60 bps
  (a sharp selloff) -> buy 50% of equity and hold to the end of the window
  (only a 100 bps stop-loss exits it).  Trend entry: 30-bar return > +25 bps
  with the same range filter -> buy up to 90% of equity; a crash position is
  topped up to 90% once the trend confirms.  A trend-only position exits when
  the 30-bar return falls below -10 bps or the 100 bps stop-loss hits.
* SLEEVE (trade-count maker, one $110 tranche per cycle): the race needs
  >= 20 trades in 4 hours, so a paced dip-scalp keeps the count up at the
  lowest possible cost.  Tier A buys a 3-bar dip < -12 bps (take-profit 40 bps)
  or an 8-bar dip < -10 bps (take-profit 60 bps), only while the 30-bar return
  is above -20 bps.  Tier B fires when the bot is >= 3 trades behind its pace
  and the 8-bar return is < -5 bps, also only while the 30-bar return is above
  -20 bps.  Tier C is a timer: when >= 2 trades behind pace it buys on any bar
  and holds at most 2 bars, again only while the 30-bar return is above
  -20 bps.  The shared trend guard keeps every sleeve cycle from buying into
  a steep 30-bar selloff (buying a falling knife is the sleeve's most expensive
  failure at ~6 bps a round trip); the pace simply recovers later, when the
  trend stabilises, because "behind pace" only grows while the guard holds.
  Every sleeve cycle exits on take-profit, a 40 bps stop-loss, an 8-bar reversal
  (> +10 bps), or a 12-bar max hold.  The pace is one trade per 9 scored
  bars, counted from the end of the 40-bar history build-up.
* Cash discipline: every core buy leaves a $120 cash reserve so the sleeve
  can always fund its $110 tranche; the sleeve tranche is $110 (not $100)
  because a position that falls below $100 in value can no longer be sold
  while the core still holds (engine rule: a sell must be worth >= $100 at
  the latest close unless it empties the whole position).

Backtest on the frozen 24h dev window (1,440 bars): net PnL +$2.31, 156
trades, max drawdown 153 bps.  Rolling 240-bar windows: 21-29 trades
(minimum 21, the bar is 20), max drawdown <= 25% by a wide margin.

Determinism: integer arithmetic only, no clock, no environment, no random,
no network, no files.  Two runs on the same input produce byte-identical
replies.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000

# --- protocol / engine limits (from the kit's RULES.txt) ---
MIN_NOTIONAL = 100_000_000  # $100, in micro-USDC
MAX_SLIP = 100  # max_slippage_bps on every order

# --- locked strategy parameters (backtested on the frozen dev window) ---
HIST = 40  # bars of history before the first decision
CORE_LONG = 30  # window for the regime return (bars)
CORE_RANGE_W = 60  # window for the range filter (bars)
CORE_RANGE = 60  # minimum 60-bar range, bps
CORE_ENTRY = 25  # trend entry: 30-bar return > +25 bps
CORE_EXIT = 10  # trend exit: 30-bar return < -10 bps
CORE_FRAC = 9000  # trend position target, bps of equity
CORE_SL = 100  # core stop-loss, bps
CORE_CRASH = 30  # crash entry: 30-bar return < -30 bps
CORE_CRASH_FRAC = 5000  # crash position size, bps of equity
SLEEVE_RESERVE = 120_000_000  # cash kept aside for the sleeve ($120)
SLEEVE_FAST = 8  # window for the sleeve dip signal (bars)
SLEEVE_EMIN = 10  # Tier A8: 8-bar return < -10 bps
SLEEVE_EMIN3 = 12  # Tier A3: 3-bar return < -12 bps
SLEEVE_EMIN_LOOSE = 5  # Tier B: 8-bar return < -5 bps
SLEEVE_TREND_OK = 20  # Tier A/B only while 30-bar return > -20 bps
SLEEVE_TRANCHE = 110_000_000  # one sleeve cycle, $110
SLEEVE_TP = 60  # default sleeve take-profit, bps
SLEEVE_SL = 40  # sleeve stop-loss, bps
TP_A3 = 40
TP_A8 = 60
TP_B = 60
TP_C = 40
SLEEVE_MAX_HOLD = 12  # max bars a sleeve cycle is held
HOLD_C = 2  # max bars a Tier C (timer) cycle is held
SLEEVE_EXIT_R = 10  # sleeve reversal exit: 8-bar return > +10 bps
TIER_B_BEHIND = 3  # Tier B fires when >= 3 trades behind pace
TIER_C_BEHIND = 2  # Tier C fires when >= 2 trades behind pace
PACE_BARS = 9  # one trade per 9 scored bars


def r_of(closes, w):
    """Return over the last w bars, in bps (integer), or None without enough bars."""
    if len(closes) <= w:
        return None
    return (closes[-1] - closes[-1 - w]) * BPS // closes[-1 - w]


def range_bps(closes, w):
    """High-low range over the last w bars, in bps (integer), or None."""
    if len(closes) < w:
        return None
    seg = closes[-w:]
    return (max(seg) - min(seg)) * BPS // min(seg)


class Bot:
    """The trading bot: history, component books (core vs sleeve), pace."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.closes = []  # CBBTC closes, price_scale 5, oldest first
        self.core_qty = 0
        self.core_cost = 0  # cost basis of the core position, quote units
        self.sleeve_qty = 0
        self.sleeve_cost = 0  # cost basis of the sleeve position, quote units
        self.trades = 0  # filled trades so far (drives the pace)
        self.core_kind = None  # 'crash' or 'trend', None when no core position
        self.sleeve_entry_bar = None
        self.sleeve_tier = None
        self._c_n = 0  # core client_id counter
        self._s_n = 0  # sleeve client_id counter

    # -- fills: fold the fills of the batch just applied into the books --
    def apply_fills(self, fills):
        for f in fills:
            try:
                if f.get("status") != "filled":
                    continue
                cid = f.get("client_id") or ""
                qty = int(f["qty"])
                notional = int(f["notional_quote_units"])
                if qty <= 0:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            role = "core" if cid.startswith("c") else "sleeve"
            if f.get("side") == "buy":
                if role == "core":
                    self.core_qty += qty
                    self.core_cost += notional
                else:
                    self.sleeve_qty += qty
                    self.sleeve_cost += notional
            else:  # sell: notional is the proceeds; cost shrinks proportionally
                if role == "core":
                    if self.core_qty:
                        self.core_cost = self.core_cost * (self.core_qty - qty) // self.core_qty
                    self.core_qty -= qty
                    if self.core_qty <= 0:
                        self.core_qty = 0
                        self.core_cost = 0
                        self.core_kind = None
                else:
                    if self.sleeve_qty:
                        self.sleeve_cost = self.sleeve_cost * (self.sleeve_qty - qty) // self.sleeve_qty
                    self.sleeve_qty -= qty
                    if self.sleeve_qty <= 0:
                        self.sleeve_qty = 0
                        self.sleeve_cost = 0
                        self.sleeve_entry_bar = None
                        self.sleeve_tier = None
            self.trades += 1

    # -- the decision, one order at most; mirrors the local backtest exactly --
    def decide(self, state):
        c = self.closes
        if len(c) < HIST:
            return None
        eq = state.equity
        cash = state.cash
        total_qty = self.core_qty + self.sleeve_qty

        # ---------- CORE ----------
        rl = r_of(c, CORE_LONG)
        rng = range_bps(c, CORE_RANGE_W)
        core_val = state.value(SYMBOL, self.core_qty) if self.core_qty else 0
        if self.core_qty == 0:
            if rng is not None and rl is not None and rng >= CORE_RANGE:
                if rl < -CORE_CRASH:
                    size = eq * CORE_CRASH_FRAC // BPS
                    size = min(size, cash - SLEEVE_RESERVE)
                    if size >= MIN_NOTIONAL:
                        self.core_kind = "crash"
                        return ("buy", size, "core")
                elif rl > CORE_ENTRY:
                    size = eq * CORE_FRAC // BPS
                    size = min(size, cash - SLEEVE_RESERVE)
                    if size >= MIN_NOTIONAL:
                        self.core_kind = "trend"
                        return ("buy", size, "core")
        else:
            if core_val * BPS <= self.core_cost * (BPS - CORE_SL):
                return ("sell", self.core_qty, "core")
            if self.core_kind == "trend" and rl is not None and rl < -CORE_EXIT:
                return ("sell", self.core_qty, "core")
            if self.core_kind == "crash" and rl is not None and rl > CORE_ENTRY:
                target = eq * CORE_FRAC // BPS
                add = target - core_val
                add = min(add, cash - SLEEVE_RESERVE)
                if add >= MIN_NOTIONAL:
                    return ("buy", add, "core")

        # ---------- SLEEVE ----------
        rf = r_of(c, SLEEVE_FAST)
        r30 = r_of(c, 30)
        scored_bar = state.seq - state.warmup_bars
        eff_bar = scored_bar - HIST + 1
        if eff_bar < 0:
            eff_bar = 0
        pace_needed = eff_bar // PACE_BARS
        behind = pace_needed - self.trades
        if self.sleeve_qty == 0:
            tier = None
            rf3 = r_of(c, 3)
            if rf3 is not None and rf3 < -SLEEVE_EMIN3 and (r30 is None or r30 > -SLEEVE_TREND_OK):
                tier = "A3"
            elif rf is not None and rf < -SLEEVE_EMIN and (r30 is None or r30 > -SLEEVE_TREND_OK):
                tier = "A8"
            elif behind >= TIER_B_BEHIND and rf is not None and rf < -SLEEVE_EMIN_LOOSE and (r30 is None or r30 > -SLEEVE_TREND_OK):
                tier = "B"
            elif behind >= TIER_C_BEHIND and (r30 is None or r30 > -SLEEVE_TREND_OK):
                tier = "C"
            if tier is not None:
                size = min(SLEEVE_TRANCHE, cash)
                if size >= MIN_NOTIONAL:
                    self.sleeve_entry_bar = state.seq
                    self.sleeve_tier = tier
                    return ("buy", size, "sleeve")
            return None
        # holding a sleeve cycle: one sell
        val = state.value(SYMBOL, self.sleeve_qty)
        cost = self.sleeve_cost
        tp = {"A3": TP_A3, "A8": TP_A8, "B": TP_B, "C": TP_C}.get(self.sleeve_tier, SLEEVE_TP)
        hold = HOLD_C if self.sleeve_tier == "C" else SLEEVE_MAX_HOLD
        if val * BPS <= cost * (BPS - SLEEVE_SL):
            return ("sell", self.sleeve_qty, "sleeve")
        if val * BPS >= cost * (BPS + tp):
            return ("sell", self.sleeve_qty, "sleeve")
        if rf is not None and rf > SLEEVE_EXIT_R:
            return ("sell", self.sleeve_qty, "sleeve")
        if self.sleeve_entry_bar is not None and state.seq - self.sleeve_entry_bar >= hold:
            return ("sell", self.sleeve_qty, "sleeve")
        return None

    def validate(self, state, order):
        """The engine's hard rules (same checks as the local backtest runner):
        a buy must be >= $100, fit the cash and the 100% weight cap; a sell
        must be >= $100 at the latest close unless it empties the position."""
        if order is None:
            return False
        side, amount, _role = order
        if side == "buy":
            if amount < MIN_NOTIONAL or amount > state.cash:
                return False
            total_val = state.value(SYMBOL, self.core_qty + self.sleeve_qty)
            if total_val + amount > state.equity:
                return False
            return True
        if amount <= 0 or amount > self.core_qty + self.sleeve_qty:
            return False
        if amount != self.core_qty + self.sleeve_qty:
            if state.value(SYMBOL, amount) < MIN_NOTIONAL:
                return False
        return True

    def on_batch(self, state, batch):
        # Build history from every bar (warm-up bars included: that is what
        # they are for).  A batch with no CBBTC bar adds nothing.
        for bar in batch.get("bars", []):
            if bar.get("symbol") == SYMBOL:
                try:
                    self.closes.append(int(bar["c"]))
                except (KeyError, TypeError, ValueError):
                    pass
        self.apply_fills(batch.get("fills", []))
        if state.warming_up:
            return []
        order = self.decide(state)
        if not self.validate(state, order):
            return []
        side, amount, role = order
        if side == "buy":
            self._c_n += 1 if role == "core" else 0
            self._s_n += 1 if role == "sleeve" else 0
            cid = ("c%d" % self._c_n) if role == "core" else ("s%d" % self._s_n)
            return [{"side": "buy", "symbol": SYMBOL, "notional_quote_units": amount,
                     "max_slippage_bps": MAX_SLIP, "client_id": cid}]
        self._c_n += 1 if role == "core" else 0
        self._s_n += 1 if role == "sleeve" else 0
        cid = ("c%d" % self._c_n) if role == "core" else ("s%d" % self._s_n)
        return [{"side": "sell", "symbol": SYMBOL, "qty": amount,
                 "max_slippage_bps": MAX_SLIP, "client_id": cid}]


BOT = Bot()


def on_hello(state):
    BOT.reset()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
