"""Defensive Solana 1H paper-trading bot for the bars-replay/v1 harness.

Paper money only. The bot speaks the line protocol directly: it reads a
hello message, then one batch per hourly bar, and answers each batch with
exactly one reply line holding its orders for that bar. Orders decided on
one bar fill at the next bar's open, so every signal here uses only bars
already seen -- no lookahead.

Strategy, in one paragraph: mostly cash. A regime filter (cross-asset
breadth plus the SOL/WETH anchor trend) decides how much exposure is
allowed at all; inside a permissive regime only the strongest symbols by
6h/12h relative momentum, trading above their short EMA and near their
recent high, are bought, sized down when their hourly volatility is high
and capped well under the 25% per-symbol weight cap. Positions leave on
a trailing stop, a hard stop, a momentum flip, or a time stop. Because
the guardrail needs at least 8 trades, a late-window activity floor takes
small probe positions in the least-bad symbol if the bot has been too
quiet -- still long-only, still stopped, just smaller.
"""

import json
import math
import sys

# --- risk knobs -----------------------------------------------------------
MAX_WEIGHT = 0.23          # per-symbol cap, harness allows 0.25
STRONG_EXPOSURE = 0.69     # total exposure budget in a strong regime
NEUTRAL_EXPOSURE = 0.24    # total exposure budget in a neutral regime
WEAK_EXPOSURE = 0.12       # one exceptional relative-strength name only
HARD_STOP = -0.035         # exit if down 3.5% from entry reference
TRAIL_STOP = -0.026        # exit if down 2.6% from the peak since entry
TAKE_PROFIT_TRAIL = -0.018 # tighter trail once up 4%+: lock in the move
TIME_STOP_BARS = 20        # flat after 20 bars: leave, free the slot
MIN_HOLD_BARS = 4          # ignore soft exits this long (stops still fire)
COOLDOWN_BARS = 8          # bars to wait before re-buying a sold symbol
BUY_SLIPPAGE_BPS = 160     # refuse to chase a gap beyond this
SELL_SLIPPAGE_BPS = 350    # exits matter more than price perfection
MIN_NOTIONAL = 2_000_000   # 2 USDC in micro units; harness minimum is 1
ANCHORS = ("SOL", "WETH", "JITOSOL")


def ema(values, span):
    """Exponential moving average of the last values, seeded at the first."""
    if not values:
        return None
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def ret(closes, bars):
    """Return over the last `bars` bars, or None without enough history."""
    if len(closes) <= bars or closes[-1 - bars] <= 0:
        return None
    return closes[-1] / closes[-1 - bars] - 1.0


def hourly_vol(closes, bars=12):
    """Std-dev of the last hourly log returns (0 with too little data)."""
    if len(closes) < 4:
        return 0.01
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - bars), len(closes))
            if closes[i] > 0 and closes[i - 1] > 0]
    if len(rets) < 3:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


class Bot:
    """State for one replay: bar history, entries, peaks, order count."""

    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.entry_bar = {}    # symbol -> seq when its buy was decided
        self.entry_ref = {}    # symbol -> close when its buy was decided
        self.peak = {}         # symbol -> highest close since entry
        self.sold_at = {}      # symbol -> seq of its last sell decision
        self.pending_buy = {}  # symbol -> seq, buy sent, fill not yet seen
        self.probe_names = set()  # symbols bought by the activity floor
        self.last_buy_seq = -99
        self.orders_sent = 0
        self.order_no = 0  # client_id counter: unique for the whole run
        self.seq = -1

    def next_client_id(self, side):
        """Fresh protocol client_id (required on every order, never reused)."""
        self.order_no += 1
        return "%s%d" % (side[0], self.order_no)

    # -- signal helpers ----------------------------------------------------
    def score(self, symbol):
        """Relative-strength score, or None if the symbol is not buyable."""
        c = self.closes[symbol]
        if len(c) < 7:
            return None
        r6 = ret(c, 6)
        r12 = ret(c, 12)
        r3 = ret(c, 3)
        fast = ema(c[-10:], 3)
        slow = ema(c[-14:], 8)
        last = c[-1]
        peak = max(c[-13:])
        if peak <= 0 or last <= 0:
            return None
        near_high = last / peak  # 1.0 at the 12-bar high
        if fast is None or slow is None:
            return None
        # Hard quality gates: uptrend, positive momentum, not a falling
        # knife bouncing far below its high, not a vertical blow-off.
        if last < slow or fast < slow:
            return None
        if r6 is None or r6 < 0.008:
            return None
        if near_high < 0.972:
            return None
        if r3 is not None and r3 > 0.05:
            return None  # chasing a spike into next bar's open is costly
        vol = hourly_vol(c)
        value = 0.55 * r6 + 0.30 * (r12 or 0.0) + 0.15 * (r3 or 0.0)
        value += 0.6 * (near_high - 0.98)
        return value / (0.006 + vol)  # reward per unit of hourly noise

    def regime(self):
        """(exposure budget, max names) from breadth and anchor trend."""
        breadth_hits = 0
        counted = 0
        for s in self.symbols:
            c = self.closes[s]
            r6 = ret(c, 6)
            if r6 is None or len(c) < 9:
                continue
            counted += 1
            if r6 > 0 and c[-1] > ema(c[-14:], 8):
                breadth_hits += 1
        if counted == 0:
            return 0.0, 0
        breadth = breadth_hits / counted
        anchor = [ret(self.closes[s], 12) for s in ANCHORS
                  if s in self.closes and ret(self.closes[s], 12) is not None]
        anchor_r = sum(anchor) / len(anchor) if anchor else 0.0
        if breadth >= 0.71 and anchor_r > -0.002:
            return STRONG_EXPOSURE, 3
        if breadth >= 0.57 and anchor_r > -0.010:
            return NEUTRAL_EXPOSURE, 2
        if breadth >= 0.43 and anchor_r > -0.020:
            return WEAK_EXPOSURE, 1
        return 0.0, 0

    # -- per-bar decision --------------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(float(bar["c"]))
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]
                if int(p["qty"]) > 0}
        # A pending buy that never became a position was rejected; clear it
        # after two bars so the symbol can be reconsidered.
        for sym in list(self.pending_buy):
            if sym in held or self.seq - self.pending_buy[sym] >= 2:
                del self.pending_buy[sym]
        if self.seq < self.warmup:
            return []
        orders = []

        # 1) Exits first: stops and flips on everything held.
        for sym in sorted(held):
            c = self.closes.get(sym) or []
            if not c:
                continue
            last = c[-1]
            self.peak[sym] = max(self.peak.get(sym, last), last)
            ref = self.entry_ref.get(sym, last)
            held_bars = self.seq - self.entry_bar.get(sym, self.seq)
            gain = last / ref - 1.0 if ref else 0.0
            from_peak = last / self.peak[sym] - 1.0 if self.peak[sym] else 0.0
            trail = TAKE_PROFIT_TRAIL if gain > 0.04 else TRAIL_STOP
            r6 = ret(c, 6)
            flip = (r6 is not None and r6 < -0.015
                    and last < ema(c[-14:], 8))
            soft = flip or (held_bars >= TIME_STOP_BARS and gain < 0.01)
            if sym in self.probe_names and held_bars >= 3 and gain < 0.008:
                soft = True  # recycle a probe that is not working
            hard = gain <= HARD_STOP or from_peak <= trail
            if hard or (soft and held_bars >= MIN_HOLD_BARS):
                orders.append({"side": "sell",
                               "client_id": self.next_client_id("sell"),
                               "symbol": sym,
                               "qty": str(held[sym]),
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
                self.sold_at[sym] = self.seq
                self.probe_names.discard(sym)
                self.entry_bar.pop(sym, None)
                self.entry_ref.pop(sym, None)
                self.peak.pop(sym, None)
        if orders:
            # Sell proceeds cannot fund buys in the same reply, and the
            # harness prices same-symbol orders together: keep it simple
            # and let buys wait one bar after any exit.
            self.orders_sent += len(orders)
            return orders

        # 2) Entries: only inside the regime's exposure budget.
        budget, max_names = self.regime()
        # Activity floor: the guardrail wants >= 8 trades in the window.
        # If we are deep into a 72-bar window and still quiet, allow one
        # small probe in the best-scoring name even in a weak regime.
        probe = False
        trade_bar = self.seq - self.warmup
        for start_bar, needed in ((24, 2), (36, 4), (48, 6), (58, 8)):
            if trade_bar >= start_bar and self.orders_sent < needed:
                probe = True
        if budget <= 0 and not probe:
            return []
        spacing = 3 if budget >= STRONG_EXPOSURE else 6
        if not probe and self.seq - self.last_buy_seq < spacing:
            return []  # space entries out; chop punishes eager re-entry
        held_value = equity - cash
        room = int(equity * (budget if budget > 0 else WEAK_EXPOSURE)) - held_value
        if room < MIN_NOTIONAL:
            return []
        ranked = []
        for sym in self.symbols:
            if sym in held or sym in self.pending_buy:
                continue
            if self.seq - self.sold_at.get(sym, -99) <= COOLDOWN_BARS:
                continue
            s = self.score(sym)
            if s is not None:
                ranked.append((s, sym))
        if not ranked and probe:
            # Least-bad fallback: highest 6h return among liquid anchors
            # and majors, still requiring it to be near flat, not crashing.
            fallback = []
            for sym in self.symbols:
                if sym in held or sym in self.pending_buy:
                    continue
                if self.seq - self.sold_at.get(sym, -99) <= COOLDOWN_BARS:
                    continue
                r6 = ret(self.closes[sym], 6)
                if r6 is not None and r6 > -0.06 and len(self.closes[sym]) >= 9:
                    bonus = 0.01 if sym in ANCHORS else 0.0
                    fallback.append((r6 + bonus, sym))
            ranked = [(r, s) for r, s in sorted(fallback, reverse=True)[:1]]
            room = min(room, int(equity * 0.06))
        ranked.sort(reverse=True)
        slots = max(0, (max_names if max_names else 1) - len(held))
        for score, sym in ranked[:slots]:
            if room < MIN_NOTIONAL or cash < MIN_NOTIONAL:
                break
            vol = hourly_vol(self.closes[sym])
            weight = MAX_WEIGHT * min(1.0, 0.011 / max(vol, 0.004))
            if probe:
                weight = min(weight, 0.08)
            notional = min(int(equity * weight), room, cash)
            if notional < MIN_NOTIONAL:
                continue
            orders.append({"side": "buy",
                           "client_id": self.next_client_id("buy"),
                           "symbol": sym,
                           "notional_quote_units": str(notional),
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            self.pending_buy[sym] = self.seq
            self.last_buy_seq = self.seq
            if probe:
                self.probe_names.add(sym)
            self.entry_bar[sym] = self.seq
            self.entry_ref[sym] = self.closes[sym][-1]
            self.peak[sym] = self.closes[sym][-1]
            cash -= notional
            room -= notional
        self.orders_sent += len(orders)
        return orders


def wire_orders(orders):
    """Keep only schema-exact orders; a malformed one must never reach stdout."""
    clean = []
    seen = set()
    for order in orders or []:
        try:
            side = order["side"]
            cid = order["client_id"]
            symbol = order["symbol"]
            bps = int(order["max_slippage_bps"])
            if side not in ("buy", "sell") or cid in seen:
                continue
            if not cid or cid.startswith("_") or len(cid) > 64:
                continue
            if not symbol or not (0 <= bps <= 10000):
                continue
            if side == "buy":
                amount = int(order["notional_quote_units"])
                if amount <= 0:
                    continue
                clean.append({"side": side, "client_id": cid,
                              "symbol": symbol,
                              "notional_quote_units": str(amount),
                              "max_slippage_bps": bps})
            else:
                qty = int(order["qty"])
                if qty <= 0:
                    continue
                clean.append({"side": side, "client_id": cid,
                              "symbol": symbol, "qty": str(qty),
                              "max_slippage_bps": bps})
            seen.add(cid)
        except Exception:
            continue
    return clean[:16]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue  # no seq to echo; nothing protocol-shaped to send
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                bot = Bot(msg)
            except Exception:
                bot = None
        elif kind == "batch":
            # Exactly one reply per batch, echoing seq, even if the
            # strategy raised: silence or a crash breaks the protocol,
            # an empty orders list does not.
            orders = []
            if bot is not None:
                try:
                    orders = wire_orders(bot.on_batch(msg))
                except Exception:
                    orders = []
            try:
                seq = int(msg["seq"])
            except Exception:
                continue
            reply = {"type": "reply", "seq": seq, "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break
    # EOF without done: just exit; stdout held only reply lines.


if __name__ == "__main__":
    main()
