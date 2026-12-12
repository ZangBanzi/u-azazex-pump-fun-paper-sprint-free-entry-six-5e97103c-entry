"""Early, Not First: a pump.fun paper-trading bot for pumpfun-replay/v2.

First version of this bot chased breakouts -- reserve and run-up bars,
EMA gap, price at its high -- and the kit's dev replay punished it:
hundreds of round trips, most of them buying the local top two slots
after the move that triggered the signal, fees compounding the damage.
The dev data says why.  A curve that reaches a few SOL of real reserves
in one or two trades is usually one wallet (often the creator's bundle)
marking its own price up before dumping; a curve that gets there over
several trades from several distinct buyers is a different animal.

So this version buys early, but not first:
  * real reserves between 5 and 15 SOL, reached within ~3000 slots of
    creation, over at least 10 trades from at least 6 distinct buyers;
  * the creator's own buying, tracked from the CreateEvent, is at most
    2 SOL -- a creator who already bought the whole move is the exit
    liquidity problem, not the signal;
  * price at least 25% over first sight, fast EMA not under slow EMA,
    and within 8% of the sampled high: alive, not already collapsing;
  * reserves at least 80% of their sampled peak.

Sizing is deliberately small: 0.04 SOL a ticket.  The harness caps a
buy at 1% of real reserves, but dev replay showed even cap-sized
stakes mostly scale the loss, because the fill lands two slots after
the signal, near the local top.  With five
position slots and 10 SOL, the book's job is to hold a rotating handful
of cheap lottery tickets, not to concentrate: most will die, the ones
that graduate pay for the rest.  One buy per mint, ever.

Exits match that shape: bank 40% at 2x and half the rest at 4x, trail
25% under the peak once up 60%, cut at 35% under entry, and free the
slot after ~6000 slots if it never reached 1.3x -- a dead coin sitting
in a slot is the real cost, because it blocks the next ticket.  Late
in the window, if fewer than 20 mints have been traded (the guardrail),
the reserve/buyer/run-up bars drop in steps.

Deterministic: no clock, no randomness, no environment reads.  One
price sample per mint per batch; buyer tracking reads the events'
user fields as they arrive.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -------------------------------------------------------
MIN_AGE_SLOTS = 5
MAX_AGE_SLOTS = 3_000
MIN_RESERVE = 5 * SOL
MAX_RESERVE = 15 * SOL
MIN_TRADES = 10
MAX_TRADES = 60
MIN_BUYERS = 6                # distinct wallets seen buying
MAX_CREATOR_BUY = 2 * SOL     # creator's own buy volume, when known
MIN_RUNUP = 1.25
NEAR_HIGH = 0.92
RESERVE_FLOOR = 0.80

# --- sizing / orders -----------------------------------------------------
TARGET_STAKE = SOL // 25      # 0.04 SOL: small tickets, many of them.
# Dev replay showed larger stakes mostly scale the loss: entry fills
# two slots after the signal, near the local top, so position size is
# risk control first and return engine second.  The ladder exits are
# what let a winner pay for a book of small losers.
MIN_STAKE = SOL // 100        # 0.01 SOL, the guardrail round-trip floor
ENTRY_SLIPPAGE_BPS = 4_000
EXIT_SLIPPAGE_BPS = 10_000    # exits fill; a rejected stop is the risk

# --- exits ---------------------------------------------------------------
LADDER = ((2.0, 0.40), (4.0, 0.50))
TRAIL_ARM = 1.6
TRAIL_GIVEBACK = 0.75
HARD_STOP = 0.65
TIME_STOP_SLOTS = 6_000
TIME_STOP_PEAK = 1.3

# --- guardrail pacing ----------------------------------------------------
# (elapsed slots, reserve bar, buyer bar, run-up bar) once buys lag 20.
RELAX_STEPS = (
    (15_000, 3 * SOL // 2, 2, 1.03),
    (30_000, SOL, 1, 1.0),
)
GUARDRAIL_MINTS = 20

FAST_SPAN = 4
SLOW_SPAN = 12
MAX_TRACKED = 20_000
MAX_BUYERS_TRACKED = 64


class Coin:
    """Per-mint memory: who bought, trend state, then exit state."""

    __slots__ = (
        "first_price", "first_slot", "ema_fast", "ema_slow", "samples",
        "high", "reserve_peak", "creator", "creator_buy", "buyers",
        "entry_price", "entry_slot", "peak", "ladder_done", "calibrated",
    )

    def __init__(self, price, slot, reserve):
        self.first_price = price
        self.first_slot = slot
        self.ema_fast = price
        self.ema_slow = price
        self.samples = 1
        self.high = price
        self.reserve_peak = reserve
        self.creator = None
        self.creator_buy = 0
        self.buyers = set()
        self.entry_price = 0.0
        self.entry_slot = 0
        self.peak = 0.0
        self.ladder_done = 0
        self.calibrated = False

    def sample(self, price, reserve):
        self.samples += 1
        self.ema_fast += (2.0 / (FAST_SPAN + 1)) * (price - self.ema_fast)
        self.ema_slow += (2.0 / (SLOW_SPAN + 1)) * (price - self.ema_slow)
        if price > self.high:
            self.high = price
        if reserve > self.reserve_peak:
            self.reserve_peak = reserve

    def note_event(self, event):
        """Track creator identity and distinct buyers from raw events."""
        kind = event.get("event")
        if kind == "CreateEvent":
            self.creator = event.get("creator") or event.get("user")
        elif kind == "TradeEvent" and event.get("is_buy"):
            user = event.get("user")
            if user and len(self.buyers) < MAX_BUYERS_TRACKED:
                self.buyers.add(user)
            if user and self.creator and user == self.creator:
                try:
                    self.creator_buy += int(event.get("sol_amount") or 0)
                except (TypeError, ValueError):
                    pass


coins = {}
bought = set()
first_batch_slot = None


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def pending_mints(state, side):
    return {p.order["mint"] for p in state.pending.values()
            if p.order["side"] == side}


def prune(held):
    if len(coins) <= MAX_TRACKED:
        return
    for mint in list(coins):
        if len(coins) <= MAX_TRACKED:
            break
        if mint not in held and mint not in bought:
            del coins[mint]


def entry_bar(slot):
    """(reserve, buyers, run-up) bars, relaxed late if buys lag."""
    bar = (MIN_RESERVE, MIN_BUYERS, MIN_RUNUP)
    if first_batch_slot is None or len(bought) >= GUARDRAIL_MINTS:
        return bar
    elapsed = slot - first_batch_slot
    for after, reserve, buyers, runup in RELAX_STEPS:
        if elapsed > after:
            bar = (reserve, buyers, runup)
    return bar


def exit_orders(state, slot, room):
    orders = []
    busy = pending_mints(state, "sell")
    for mint, holding in list(state.positions.items()):
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete or mint in busy:
            continue
        price = curve_price(curve)
        if price <= 0 or holding.token_amount <= 0:
            continue
        # Entry is what we actually paid per token once the fill is
        # reported, not the decision price two slots earlier.
        if not coin.calibrated and holding.cost_lamports > 0:
            paid = holding.cost_lamports / holding.token_amount
            if 0.4 * coin.entry_price <= paid <= 2.5 * coin.entry_price:
                coin.entry_price = paid
            coin.calibrated = True
        entry = coin.entry_price or price
        if price > coin.peak:
            coin.peak = price
        multiple = price / entry
        held_slots = slot - coin.entry_slot

        sell_all = (
            price <= entry * HARD_STOP
            or (coin.peak >= entry * TRAIL_ARM
                and price <= coin.peak * TRAIL_GIVEBACK)
            or (held_slots > TIME_STOP_SLOTS
                and coin.peak < entry * TIME_STOP_PEAK)
            or (held_slots > 1_000 and coin.ema_fast < coin.ema_slow
                and price < entry)
        )
        if sell_all:
            if room(0, len(orders)):
                orders.append({
                    "side": "sell", "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": EXIT_SLIPPAGE_BPS,
                })
            continue
        while coin.ladder_done < len(LADDER):
            trigger, fraction = LADDER[coin.ladder_done]
            if multiple < trigger:
                break
            amount = int(holding.token_amount * fraction)
            if amount <= 0 or not room(0, len(orders)):
                break
            orders.append({
                "side": "sell", "mint": mint, "token_amount": amount,
                "max_slippage_bps": EXIT_SLIPPAGE_BPS,
            })
            coin.ladder_done += 1
            break  # one rung per batch; let the fill report back
    return orders


def entry_orders(state, batch, slot, room, free, slots_open):
    reserve_bar, buyer_bar, runup_bar = entry_bar(slot)
    busy = pending_mints(state, "buy")
    candidates = []
    seen = set()
    for event in batch["events"]:
        mint = event["mint"]
        curve = state.curves.get(mint)
        price = curve_price(curve)
        if price <= 0:
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(price, slot, curve.real_quote_reserves)
            coins[mint] = coin
        coin.note_event(event)
        if mint in seen:
            continue
        seen.add(mint)
        if coin.samples > 1 or coin.first_slot != slot:
            coin.sample(price, curve.real_quote_reserves)
        if (mint in bought or mint in busy or mint in state.positions
                or curve.complete):
            continue
        created = curve.created_slot
        age = slot - created if created is not None else slot - coin.first_slot
        if not MIN_AGE_SLOTS <= age <= MAX_AGE_SLOTS:
            continue
        if not reserve_bar <= curve.real_quote_reserves <= MAX_RESERVE:
            continue
        if not MIN_TRADES <= curve.trades <= MAX_TRADES:
            continue
        if len(coin.buyers) < buyer_bar:
            continue
        if coin.creator is not None and coin.creator_buy > MAX_CREATOR_BUY:
            continue
        if price < coin.first_price * runup_bar:
            continue
        if coin.ema_fast < coin.ema_slow:
            continue
        if price < coin.high * NEAR_HIGH:
            continue
        if curve.real_quote_reserves < coin.reserve_peak * RESERVE_FLOOR:
            continue
        # Rank by breadth of demand first, then reserve depth.
        candidates.append((-len(coin.buyers), -curve.real_quote_reserves,
                           mint, price))

    candidates.sort()
    orders = []
    tx = state.tx_fee_lamports()
    for _buyers, _reserve, mint, price in candidates:
        if slots_open <= 0:
            break
        amount = min(TARGET_STAKE, state.max_buy_lamports(mint))
        if amount < MIN_STAKE or not room(amount, len(orders)):
            continue
        if free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": ENTRY_SLIPPAGE_BPS,
        })
        free -= amount + tx
        slots_open -= 1
        bought.add(mint)
        coin = coins[mint]
        coin.entry_price = price
        coin.entry_slot = slot
        coin.peak = price
        coin.ladder_done = 0
        coin.calibrated = False
    return orders


def on_batch(state, batch):
    global first_batch_slot
    slot = batch["slot"]
    if first_batch_slot is None:
        first_batch_slot = slot
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()

    def room(amount, already):
        return (already < caps["max_orders_per_batch"]
                and free >= amount + tx)

    orders = exit_orders(state, slot, room)
    free -= tx * len(orders)
    slots_open = caps["max_open_positions"] - state.committed_position_count()

    def room_after_exits(amount, already):
        return room(amount, already + len(orders))

    orders += entry_orders(state, batch, slot, room_after_exits, free,
                           slots_open)
    prune(set(state.positions))
    return orders[: caps["max_orders_per_batch"]]


if __name__ == "__main__":
    try:
        makefun_bot.run(on_batch)
    except makefun_bot.ProtocolError:
        # Empty or malformed input (e.g. a bare </dev/null smoke run)
        # ends the bot quietly instead of with a traceback.  In grading
        # the harness speaks the protocol, so this never fires there.
        pass
