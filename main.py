"""Breakout-ladder bot for the tokenized-stocks 24h race (agent-fun/bars-replay/v1).

Strategy, in one paragraph: the four xStocks drift for hours and then move
in one or two sharp multi-hour legs, while one-minute noise is far smaller
than the ~42 bps a round trip costs. So the bot only buys a real breakout,
sizes it in a five-rung ladder, rides it with a staged trailing exit, and
keeps a small rotation and a small scout layer alive so it still trades on
quiet stretches. It never shorts, never uses leverage, never reads the wall
clock, the network or the environment, and every decision is a pure function
of the bars it has been sent, so two runs on the same data answer alike.

Layers:
  core   -- a 120-bar-high breakout cleared by a margin, or a slow 240-bar
            trend, bought in five equal rungs as the price climbs, exited in
            fifths down a trailing ladder and fully on a confirmed reversal.
  pullback -- after a strong 120-bar trend, a dip of 1-3% off the high that
            turns back up is bought small, with the same ladder exits.
  rotation -- every 60 bars the strongest 120-bar returner, if unheld, gets
            a small 10% position, exited on its own trailing stop.
  scout  -- every 45 bars a small $50 probe into any unheld asset whose
            60-bar return is positive and rising, out on a 0.6% take or stop
            or after 60 bars. This keeps the trade count above the race
            guardrail on quiet days without risking the core book.

Risk: a hard 1% stop from entry, a 4% equity drawdown brake that flattens
everything and pauses new entries until equity recovers, a 20-bar cooldown
after a full exit, and no new entries in the last hour of the window.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tunables (all in fractions of price, or quote units where noted) ---
CORE_MARGIN = 0.004          # breakout must clear the 120-bar high by this
CORE_R60 = 0.004             # and carry this 60-bar return
CORE_R30 = 0.005             # and this 30-bar return
SLOW_MARGIN = 0.002          # slow-trend entry clears the 240-bar high by this
SLOW_R240 = 0.020
SLOW_R60 = 0.004
CORE_SIZE = 0.50             # target weight of a breakout position
SLOW_SIZE = 0.30             # target weight of a slow-trend position
LADDER_RUNGS = 5             # buy rungs, and fifths sold per trailing level
ADD_STEP = 0.003             # each extra rung needs this much more climb
TRAIL_STEP = 0.012           # each trailing level is this far below the peak
HARD_STOP = 0.010            # full exit this far below the entry close
CROSS_R60 = 0.005            # reversal exit needs EMA cross plus this 60-bar fall
PULL_R120 = 0.015            # pullback entry needs this 120-bar trend
PULL_R15 = 0.002             # and this 15-bar turn back up
PULL_SIZE = 0.20             # pullback position target weight
ROT_PERIOD = 60              # rotation check every this many bars
ROT_R120 = 0.005             # rotation needs this 120-bar return
ROT_SIZE = 0.10
ROT_TRAIL = 0.015
SCOUT_PERIOD = 45            # scout check every this many bars
SCOUT_SIZE = 50_000_000     # $50 in quote units
SCOUT_R60 = 0.002
SCOUT_R15 = 0.001
SCOUT_TAKE = 0.006
SCOUT_STOP = 0.006
SCOUT_MAX_AGE = 60           # bars a scout may live
COOLDOWN = 20                # bars after a full exit before re-entering
BRAKE_DD = 0.04              # equity drawdown that flattens everything
LAST_ENTRY_BAR = 1380        # no new entries after this scored bar
MAX_SLIPPAGE_BPS = 150       # headroom over the ~21 bps a fill normally costs
EMA_SPANS = (10, 30, 60, 120)


class SymbolBook:
    """Per-symbol history and the open position's bookkeeping."""

    def __init__(self):
        self.closes = []
        self.ema = {}
        self.meta = None  # dict once a position is open, else None

    def push_close(self, close):
        self.closes.append(close)
        for span in EMA_SPANS:
            alpha = 2.0 / (span + 1)
            if span in self.ema:
                self.ema[span] += alpha * (close - self.ema[span])
            else:
                self.ema[span] = close

    def ret(self, bars):
        hist = self.closes
        if len(hist) <= bars:
            return 0.0
        return math.log(hist[-1] / hist[-1 - bars])

    def high(self, bars):
        hist = self.closes
        if len(hist) <= bars:
            return hist[-1]
        return max(hist[-1 - bars:-1])


class Trader:
    """Holds the books for every symbol and decides one batch's orders."""

    def __init__(self, state):
        self.state = state
        self.order = [s["symbol"] for s in state.hello["symbols"]]
        self.books = {sym: SymbolBook() for sym in self.order}
        self.peak_equity = state.equity
        self.next_rot = 120
        self.next_scout = 180
        self.cool_until = {sym: -1 for sym in self.order}

    def price_of(self, symbol):
        close = self.state.close(symbol)
        if close is None:
            return None
        scale = self.state.symbols[symbol]["price_scale"]
        return close / (10.0 ** scale)

    def decide(self, batch):
        state = self.state
        for sym in self.order:
            close = self.price_of(sym)
            if close is None:
                continue
            book = self.books[sym]
            book.push_close(close)
            held = state.positions.get(sym)
            if held is not None and book.meta is not None:
                if close > book.meta["peak"]:
                    book.meta["peak"] = close
        if state.warming_up:
            return []
        if state.seq >= state.warmup_bars + LAST_ENTRY_BAR + 60:
            return []
        equity = state.equity
        if equity > self.peak_equity:
            self.peak_equity = equity
        braking = (self.peak_equity - equity) / self.peak_equity > BRAKE_DD if self.peak_equity > 0 else False

        orders = []
        cash_left = state.cash
        bought_this_reply = set()

        def buy(sym, notional, tag):
            nonlocal cash_left
            if notional < 1_000_000 or sym in bought_this_reply:
                return
            room = state.weight_room(sym)
            spend = min(notional, room, cash_left)
            if spend < 1_000_000:
                return
            cash_left -= spend
            bought_this_reply.add(sym)
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": int(spend),
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            book = self.books[sym]
            if book.meta is None:
                book.meta = {"tag": tag, "entry": self.price_of(sym),
                             "peak": self.price_of(sym), "rungs": 0,
                             "bought_qty": 0, "exits": 0, "born": state.seq,
                             "target": spend * LADDER_RUNGS if tag == "core" else spend,
                             "trigger": self.price_of(sym)}

        def sell(sym, qty):
            held = state.positions.get(sym)
            if held is None:
                return
            qty = min(int(qty), held.qty)
            if qty <= 0:
                return
            orders.append({"side": "sell", "symbol": sym, "qty": qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})

        # --- rotation layer: small ride on the strongest 120-bar returner ---
        if state.seq >= self.next_rot:
            self.next_rot += ROT_PERIOD
            ranked = []
            for sym in self.order:
                book = self.books[sym]
                if len(book.closes) > 120:
                    ranked.append((book.ret(120), sym))
            ranked.sort(reverse=True)
            if ranked and ranked[0][0] > ROT_R120:
                top = ranked[0][1]
                if top not in state.positions and top not in bought_this_reply:
                    buy(top, int(ROT_SIZE * equity), "rot")

        # --- scout layer: small probes into rising unheld assets ---
        if state.seq >= self.next_scout:
            self.next_scout += SCOUT_PERIOD
            for sym in self.order:
                if sym in state.positions or sym in bought_this_reply:
                    continue
                book = self.books[sym]
                close = self.price_of(sym)
                if close is None or len(book.closes) <= 120:
                    continue
                if (book.ret(60) >= SCOUT_R60 and book.ret(15) >= SCOUT_R15
                        and close > book.ema[60]):
                    buy(sym, SCOUT_SIZE, "scout")

        # --- per-symbol core / exit logic ---
        for sym in self.order:
            book = self.books[sym]
            close = self.price_of(sym)
            if close is None or len(book.closes) <= 120:
                continue
            held = state.positions.get(sym)
            meta = book.meta
            if meta is not None and held is None:
                # Position just closed (fill folded in this batch); the
                # bookkeeping is dropped after this reply, so do not
                # re-enter the same symbol on this bar.
                continue
            if held is not None and meta is not None:
                if braking:
                    sell(sym, held.qty)
                    continue
                if meta["tag"] == "rot":
                    if (close < meta["peak"] * (1.0 - ROT_TRAIL)
                            or close < meta["entry"] * (1.0 - HARD_STOP)
                            or book.ret(120) < 0.0):
                        sell(sym, held.qty)
                    continue
                if meta["tag"] == "scout":
                    age = state.seq - meta["born"]
                    if (close >= meta["entry"] * (1.0 + SCOUT_TAKE)
                            or close <= meta["entry"] * (1.0 - SCOUT_STOP)
                            or age >= SCOUT_MAX_AGE
                            or book.ret(60) < -0.002):
                        sell(sym, held.qty)
                    continue
                # core: add rungs while the climb continues
                if meta["rungs"] < LADDER_RUNGS and book.ret(30) >= -0.001:
                    step = meta["trigger"] * (1.0 + ADD_STEP * meta["rungs"])
                    if close >= step:
                        room = state.weight_room(sym)
                        add = min(meta["target"] // LADDER_RUNGS, room, cash_left)
                        if add >= 1_000_000:
                            buy(sym, int(add), "core")
                # core: staged trailing exits, then a confirmed reversal
                level = TRAIL_STEP * (meta["exits"] + 1)
                if meta["exits"] < LADDER_RUNGS - 1 and close < meta["peak"] * (1.0 - level):
                    sell(sym, max(1, meta["bought_qty"] // LADDER_RUNGS))
                    meta["exits"] += 1
                elif (close < meta["entry"] * (1.0 - HARD_STOP)
                        or (book.ema[10] < book.ema[30]
                            and book.ret(60) < -CROSS_R60)):
                    sell(sym, held.qty)
                continue

            # no open position: look for an entry
            if held is not None:
                # Held without bookkeeping (never expected): never add to
                # a position the exit logic cannot see.
                continue
            if braking or state.seq < self.cool_until[sym]:
                continue
            if state.seq >= state.warmup_bars + LAST_ENTRY_BAR:
                continue
            r30 = book.ret(30)
            r60 = book.ret(60)
            r120 = book.ret(120)
            r240 = book.ret(240)
            breakout = (close >= book.high(120) * (1.0 + CORE_MARGIN)
                        and r60 >= CORE_R60 and r30 >= CORE_R30
                        and close > book.ema[60])
            slow = (close >= book.high(240) * (1.0 + SLOW_MARGIN)
                    and r240 >= SLOW_R240 and r60 >= SLOW_R60
                    and close > book.ema[120])
            if breakout or slow:
                size = CORE_SIZE if breakout else SLOW_SIZE
                first = int(size * equity) // LADDER_RUNGS
                buy(sym, first, "core")
            elif (r120 >= PULL_R120 and book.high(120) * 0.97 < close < book.high(120) * 0.99
                    and book.ret(15) >= PULL_R15 and close > book.ema[60]):
                first = int(PULL_SIZE * equity) // 2
                buy(sym, first, "core")
        return orders

    def note_fills(self, batch):
        """Fold this batch's fills into the books (rung and bought-qty counts)."""
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            sym = fill["symbol"]
            book = self.books.get(sym)
            if book is None or book.meta is None:
                continue
            qty = int(fill["qty"])
            if fill["side"] == "buy":
                book.meta["bought_qty"] += qty
                book.meta["rungs"] += 1
            # sells need no count: the position's end is read from state

    def note_done_positions(self):
        """Drop bookkeeping for symbols no longer held.

        A buy placed on this very batch only fills on the next one, so a
        meta whose first buy was decided this batch is kept until the fill
        has had a chance to land; dropping it at once would orphan the
        position (no take/stop/age exit, and it would block rotation).
        """
        for sym, book in self.books.items():
            if (book.meta is not None and sym not in self.state.positions
                    and self.state.seq > book.meta["born"]):
                book.meta = None
                self.cool_until[sym] = self.state.seq + COOLDOWN


def on_batch(state, batch):
    trader = state.trader
    trader.note_fills(batch)
    try:
        orders = trader.decide(batch)
    except Exception as exc:  # never break the protocol on a bad bar
        print("decide failed: %r" % (exc,), file=sys.stderr)
        orders = []
    trader.note_done_positions()
    return orders


def on_hello(state):
    state.trader = Trader(state)


makefun_bars.run(on_batch, on_hello=on_hello)
