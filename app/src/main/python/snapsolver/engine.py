"""Move-finding engine for Marvel Snap.

Snap has hidden information (the opponent's hand and deck, your future draws),
so the engine does not claim the perfect move. For each play you could make
this turn it plays the rest of the game out many times against a model of an
unknown opponent, and ranks plays by how often you end up winning.

Pure Python, no dependencies, so it also runs on a phone (Termux).
"""
from __future__ import annotations

import itertools
import math
import random
import time
from collections import Counter
from dataclasses import dataclass, field

from .cards import get_card, with_stats, base_name
from .locations import is_known, get_location

LANE_NAMES = ("Left", "Middle", "Right")
HAND_LIMIT = 7


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class CardInst:
    __slots__ = ("name", "d", "buff", "revealed", "turn_played", "pending", "silenced",
                 "used", "created", "order", "moved")

    def __init__(self, name, buff=0, revealed=True, d=None, turn_played=0, pending=0, silenced=False,
                 used=False, created=False, order=0, moved=0):
        self.name = name
        self.d = d or get_card(name)
        self.buff = buff
        self.revealed = revealed
        self.turn_played = turn_played
        self.pending = pending
        self.silenced = silenced   # its abilities were removed (Enchantress)
        self.used = used           # Activate / once-per-game ability used
        self.created = created     # made by an ability, not played from your deck
        self.order = order         # 1, 2, 3... in the order you played your cards
        self.moved = moved         # times you moved it yourself (Moveable)

    @property
    def cost(self):
        return self.d.cost

    def copy(self):
        return CardInst(self.name, self.buff, self.revealed, self.d, self.turn_played, self.pending,
                        self.silenced, self.used, self.created, self.order, self.moved)


class Lane:
    """One location. Your cards are modelled one by one; the opponent's as powers."""
    __slots__ = ("loc", "ld", "mine", "opp_cards", "opp_offset", "my_offset",
                 "opp_played_this_turn")

    def __init__(self, loc=None, mine=None, opp_cards=None, opp_offset=0, my_offset=0):
        self.loc = loc
        self.ld = get_location(loc)
        self.mine = mine if mine is not None else []
        self.opp_cards = list(opp_cards or [])
        self.opp_offset = opp_offset
        self.my_offset = my_offset
        self.opp_played_this_turn = 0

    @property
    def capacity(self):
        return self.ld.capacity

    def copy(self):
        ln = Lane.__new__(Lane)
        ln.loc, ln.ld = self.loc, self.ld
        ln.mine = [c.copy() for c in self.mine]
        ln.opp_cards = list(self.opp_cards)
        ln.opp_offset = self.opp_offset
        ln.my_offset = self.my_offset
        ln.opp_played_this_turn = self.opp_played_this_turn
        return ln


class Game:
    def __init__(self, turn, energy, lanes, hand, deck, last_turn=6, stake=1,
                 i_snapped=False, opp_snapped=False):
        self.turn = turn
        self.energy = energy
        self.lanes = lanes
        self.hand = hand
        self.deck = deck
        self.last_turn = last_turn
        self.stake = stake
        self.i_snapped = i_snapped
        self.opp_snapped = opp_snapped

    def copy(self):
        g = Game.__new__(Game)
        g.__dict__.update(self.__dict__)
        g.lanes = [ln.copy() for ln in self.lanes]
        g.hand = list(self.hand)
        g.deck = list(self.deck)
        return g


# ---------------------------------------------------------------------------
# Power
# ---------------------------------------------------------------------------

def _repeat(g, sli, src=None):
    ld = g.lanes[sli].ld
    if ld.ongoing_disabled:
        return 0
    rep = 2 if ld.ongoing_repeat else 1
    for c in g.lanes[sli].mine:  # Onslaught: other allies' Ongoing effects here apply again
        if c is not src and c.revealed and not c.silenced and "onslaught" in c.d.flags:
            rep *= 2
    return rep


def _sources(g):
    """Your revealed cards with Ongoing effects, as (lane, card, repeat). Most boards
    have none or one, so collecting them once makes every power sum cheap."""
    out = []
    for sli, lane in enumerate(g.lanes):
        for c in lane.mine:
            if c.revealed and c.d.has_ongoing and not c.silenced:
                out.append((sli, c, _repeat(g, sli, c)))
    return out


# ---------------------------------------------------------------------------
# Mechanics used by card abilities (destroy, discard, move, create, buff)
# ---------------------------------------------------------------------------

_FALLBACK_RNG = random.Random(12345)


def rng_of(g):
    return getattr(g, "rng", None) or _FALLBACK_RNG


def _flagged(lane, flag):
    for c in lane.mine:
        f = c.d.flags
        if f and flag in f and c.revealed and not c.silenced:
            return True
    return False


def destroy(g, li, inst):
    """Destroy one of your cards (unless something protects it). Returns True if it went."""
    lane = g.lanes[li]
    check_time()
    if inst not in lane.mine or "indestructible" in inst.d.flags or _flagged(lane, "armor"):
        return False
    if getattr(lane.ld, "no_destroy", False):
        return False
    ofx = getattr(g, "ofx", None)
    if ofx is not None and ofx.has(li, "armor"):
        return False
    if inst.cost in (1, 6) and any(_flagged(ln, "caiera") for ln in g.lanes):
        return False
    pw = card_power_raw(g, li, inst)
    lane.mine.remove(inst)
    g.destroyed = getattr(g, "destroyed", 0) + 1
    g.destroyed_power = getattr(g, "destroyed_power", 0) + max(pw, 0)
    g.destroyed_cards = getattr(g, "destroyed_cards", ()) + ((inst.name, pw, g.turn, li),)
    g.destroyed_at = tuple(sorted(set(getattr(g, "destroyed_at", ())) | {li}))
    if inst.d.on_destroy and not inst.silenced:
        inst.d.on_destroy(g, li, inst)
    for j, ln in enumerate(g.lanes):
        for c in list(ln.mine):
            if c.revealed and not c.silenced and c.d.on_ally_destroyed and c in ln.mine:
                c.d.on_ally_destroyed(g, j, c, li, inst)
    # Angel flies out of your hand or deck to replace a destroyed ally
    for pile in (g.hand, g.deck):
        angel = next((n for n in pile if "angel" in get_card(n).flags), None)
        if angel and len(lane.mine) < lane.capacity:
            pile.remove(angel)
            add_card(g, li, angel)
            break
    return True


def discard(g, name):
    if name not in g.hand or any(ln.ld.no_discard for ln in g.lanes):
        return False
    g.hand.remove(name)
    g.discards = getattr(g, "discards", 0) + 1
    g.discarded = getattr(g, "discarded", ()) + (name,)
    if getattr(g, "last_discard_turn", None) != g.turn:
        g.last_discard_turn = g.turn
        g.discard_turns = getattr(g, "discard_turns", 0) + 1
    d = get_card(name)
    if d.on_discard:
        d.on_discard(g, name)
    for j, ln in enumerate(g.lanes):
        for c in ln.mine:
            if c.revealed and not c.silenced and c.d.on_ally_discard:
                c.d.on_ally_discard(g, j, c, name)
    return True


def move(g, inst, src, dst):
    """Move one of your cards between locations, if there's room and nothing forbids it."""
    if src == dst or not 0 <= dst < 3 or inst not in g.lanes[src].mine:
        return False
    if "immovable" in inst.d.flags or len(g.lanes[dst].mine) >= g.lanes[dst].capacity:
        return False
    if _flagged(g.lanes[src], "lockdown") or _flagged(g.lanes[dst], "lockdown"):
        return False
    if g.lanes[src].ld.no_move or g.lanes[dst].ld.no_move:
        return False
    ofx = getattr(g, "ofx", None)
    if ofx is not None and ofx.has(src, "no_my_move"):
        return False
    g.lanes[src].mine.remove(inst)
    g.lanes[dst].mine.append(inst)
    g.moves = getattr(g, "moves", 0) + 1
    g.last_move_turn = g.turn
    g.moved_log = getattr(g, "moved_log", ()) + ((g.turn, inst.order, src),)
    if g.lanes[dst].ld.on_move_here:
        g.lanes[dst].ld.on_move_here(g, dst, inst)
    if inst.d.on_move and not inst.silenced:
        inst.d.on_move(g, src, dst, inst)
    for c in list(g.lanes[dst].mine):
        if c is not inst and c.revealed and not c.silenced and c.d.on_card_moved_here:
            c.d.on_card_moved_here(g, dst, c, inst)
    return True


def add_card(g, li, name, power=None, created=True):
    """Put a created card (Rock, DoomBot, ...) on your side of a location, if there's room."""
    lane = g.lanes[li]
    check_time()
    if len(lane.mine) >= lane.capacity or li in getattr(g, "dead", ()):
        return None
    inst = CardInst(name, turn_played=g.turn, created=created)
    if power is not None:
        inst.buff = power - inst.d.power
    lane.mine.append(inst)
    return inst


def add_to_hand(g, name):
    if len(g.hand) < HAND_LIMIT:
        g.hand.append(name)


def restat(name, dcost=0, dpower=0, cost=None, power=None):
    """Name of this card with changed stats (cards in hand and deck are kept as names)."""
    d = get_card(name)
    return with_stats(base_name(name), max(0, d.cost + dcost) if cost is None else max(0, cost),
                      d.power + dpower if power is None else power)


# --- the opponent's side (their cards are only known by power) ---

def opp_afflict(g, li, idx, amount):
    lane = g.lanes[li]
    if 0 <= idx < len(lane.opp_cards) and amount:
        lane.opp_cards[idx] -= amount
        neg = list(getattr(g, "opp_neg", (0, 0, 0)))
        aff = list(getattr(g, "opp_aff", (0, 0, 0)))
        neg[li] += 1
        aff[li] += amount
        g.opp_neg, g.opp_aff = tuple(neg), tuple(aff)
        return True
    return False


class OutOfTime(Exception):
    """The search ran past its hard stop (see advise)."""


_hard_stop = [None]   # time.time() after which a running search gives up


def check_time():
    """Called from the steps every simulated game takes, so a search can always be
    stopped, even if some card's effect were to go round in circles."""
    t = _hard_stop[0]
    if t is not None and time.time() > t:
        raise OutOfTime()


def opp_destroy_all(g, li):
    """Destroy all the opponent's cards at a location, unless something protects them
    (their Armor there): then none go. Returns how many went."""
    n = 0
    while g.lanes[li].opp_cards:
        if opp_destroy(g, li, 0) is None:
            break
        n += 1
    return n


def opp_destroy(g, li, idx):
    check_time()
    lane = g.lanes[li]
    ofx = getattr(g, "ofx", None)
    if ofx is not None and ofx.has(li, "armor"):
        return None
    if 0 <= idx < len(lane.opp_cards):
        pw = lane.opp_cards.pop(idx)
        g.opp_destroyed = getattr(g, "opp_destroyed", 0) + 1
        g.opp_destroyed_power = getattr(g, "opp_destroyed_power", 0) + max(pw, 0)
        g.opp_dead_powers = getattr(g, "opp_dead_powers", ()) + (pw,)
        return pw
    return None


def opp_move(g, src, idx, dst):
    if src == dst or not 0 <= dst < 3 or not 0 <= idx < len(g.lanes[src].opp_cards):
        return False
    if len(g.lanes[dst].opp_cards) >= g.lanes[dst].capacity:
        return False
    pw = g.lanes[src].opp_cards.pop(idx)
    if _flagged(g.lanes[dst], "kingpin"):
        pw -= 2
    g.lanes[dst].opp_cards.append(pw)
    g.moves = getattr(g, "moves", 0) + 1
    g.last_move_turn = g.turn
    return True


def opp_add(g, li, power):
    lane = g.lanes[li]
    if len(lane.opp_cards) < lane.capacity:
        lane.opp_cards.append(power)
        return True
    return False


def opp_future(g, *amounts):
    """Their next cards come out this much weaker (negative: stronger)."""
    g.opp_next = tuple(getattr(g, "opp_next", ())) + tuple(amounts)


def energy_next(g, delta, turn=None):
    g.energy_mods = tuple(getattr(g, "energy_mods", ())) + (((g.turn + 1) if turn is None else turn, delta),)


def opp_hand_size(g):
    played = sum(len(ln.opp_cards) for ln in g.lanes)
    return max(0, min(7, 3 + g.turn - played))


def opp_deck_size(g):
    return max(0, 9 - g.turn)


def card_power_raw(g, li, inst, srcs=None):
    """A card's power from itself, Ongoing cards and its location (no location-wide bonuses)."""
    if srcs is None and not g.lanes[li].ld.card_bonus and not any(
            c.d.has_ongoing for ln in g.lanes for c in ln.mine):
        return inst.d.power + inst.buff
    p = inst.d.power + inst.buff
    ld = g.lanes[li].ld
    if ld.card_bonus:
        p += ld.card_bonus(g, li, inst)
    for sli, src, rep in (_sources(g) if srcs is None else srcs):
        if src.d.ongoing_card:
            p += rep * src.d.ongoing_card(g, sli, src, li, inst)
    return p


def _my_sum_and_mult(g, li, with_offset=True, srcs=None):
    if srcs is None:
        srcs = _sources(g)
    lane = g.lanes[li]
    total = lane.my_offset if with_offset else 0
    for c in lane.mine:
        if c.revealed:
            total += card_power_raw(g, li, c, srcs)
    if lane.ld.lane_bonus:
        total += lane.ld.lane_bonus(g, li)
    mult = 1
    for sli, src, rep in srcs:
        d = src.d
        if d.ongoing_lane:
            total += rep * d.ongoing_lane(g, sli, src, li)
        if d.lane_mult:
            mult *= d.lane_mult(g, sli, src, li) ** rep
    return total, mult


def opp_effects(g, li, srcs=None):
    """Change to the opponent's total at a location caused by your Ongoing cards."""
    total = 0
    for sli, src, rep in (_sources(g) if srcs is None else srcs):
        if src.d.ongoing_opp:
            total += rep * src.d.ongoing_opp(g, sli, src, li)
    return total


def raw_powers(g, li):
    """(yours, theirs) at one location before location-wide bonuses (Baxter Building etc.)."""
    cache = getattr(g, "_raw", None)
    if cache is not None:
        return cache[li]
    s, mult = _my_sum_and_mult(g, li)
    return s * mult, sum(g.lanes[li].opp_cards) + g.lanes[li].opp_offset + opp_effects(g, li)


def _global(g):
    mine, opp = [0, 0, 0], [0, 0, 0]
    for li, lane in enumerate(g.lanes):
        if lane.ld.global_bonus:
            m, o = lane.ld.global_bonus(g, li)
            for j in range(3):
                mine[j] += m[j]
                opp[j] += o[j]
    return mine, opp


def powers(g):
    srcs = _sources(g)
    if not srcs and getattr(g, "ofx", None) is None:
        # Common case: no Ongoing cards and no location that changes Power.
        for lane in g.lanes:
            ld = lane.ld
            if ld.card_bonus or ld.lane_bonus or ld.global_bonus:
                break
        else:
            mine, theirs = [], []
            for lane in g.lanes:
                t = lane.my_offset
                for c in lane.mine:
                    if c.revealed:
                        t += c.d.power + c.buff
                mine.append(t)
                theirs.append(sum(lane.opp_cards) + lane.opp_offset)
            return mine, theirs
    sums, mults, theirs = [], [], []
    for li in range(3):
        s, mult = _my_sum_and_mult(g, li, srcs=srcs)
        sums.append(s)
        mults.append(mult)
        lane = g.lanes[li]
        theirs.append(sum(lane.opp_cards) + lane.opp_offset + (opp_effects(g, li, srcs) if srcs else 0))
    if any(lane.ld.global_bonus for lane in g.lanes):
        # location-wide bonuses look at the raw totals; hand them over instead of recomputing
        g._raw = [(sums[i] * mults[i], theirs[i]) for i in range(3)]
        try:
            gm, go = _global(g)
        finally:
            g._raw = None
        mine = [(sums[i] + gm[i]) * mults[i] for i in range(3)]
        theirs = [theirs[i] + go[i] for i in range(3)]
    else:
        mine = [sums[i] * mults[i] for i in range(3)]
    fx = getattr(g, "ofx", None)
    if fx is not None:
        for i, lane in enumerate(g.lanes):
            n = len(lane.mine)
            if fx.per_my_card[i]:
                theirs[i] += fx.per_my_card[i] * (n - fx.my_count0[i])
            if fx.lizard[i] and n >= lane.capacity and not fx.full0[i]:
                theirs[i] += fx.lizard[i]
            for v, lo, hi in fx.my_each[i]:
                mine[i] += v * sum(1 for c in lane.mine if c.revealed and lo <= c.cost <= hi)
    if srcs and any("tribunal" in src.d.flags for _, src, _ in srcs):
        q, r = divmod(sum(mine), 3)          # The Living Tribunal splits your power evenly
        mine = [q + (1 if i < r else 0) for i in range(3)]
    return mine, theirs


def result(g):
    """1 = win, 0.5 = draw, 0 = loss, by Snap's rules (2 of 3 locations, then total power)."""
    mine, theirs = powers(g)
    won = lost = 0
    sm = st = 0
    for li, (m, t) in enumerate(zip(mine, theirs)):
        if g.lanes[li].ld.no_count:       # Cancun: Power here doesn't count
            continue
        sm += m
        st += t
        if g.lanes[li].ld.reverse_win:
            m, t = t, m
        won += m > t
        lost += t > m
    if won != lost:
        return 1.0 if won > lost else 0.0
    if sm != st:
        return 1.0 if sm > st else 0.0
    return 0.5


def _p2of3(p):
    a, b, c = p
    return a * b + a * c + b * c - 2 * a * b * c


def static_score(g, spread):
    """Quick estimate of P(win 2 of 3) from current margins; used to prune and for future turns."""
    mine, theirs = powers(g)
    return _score_from(mine, theirs, spread)


def _score_from(mine, theirs, spread):
    ps = [1.0 / (1.0 + math.exp(-(m - t) / spread)) for m, t in zip(mine, theirs)]
    return _p2of3(ps) + 1e-4 * (sum(mine) - sum(theirs))


def remaining_opp_energy(g):
    return sum(range(g.turn, g.last_turn + 1))


# ---------------------------------------------------------------------------
# Plays
# ---------------------------------------------------------------------------

def cost_here(g, li, name):
    c = get_card(name).cost
    ld = g.lanes[li].ld
    if ld.cost_delta:
        c += ld.cost_delta(g, li, name)
    d = get_card(name)
    if d.cost_fn:
        c += d.cost_fn(g, name)
    for j, ln in enumerate(g.lanes):        # Elysium, Utopia, Titan...
        if ln.ld.global_cost:
            c += ln.ld.global_cost(g, j, name)
    for ln in g.lanes:                      # Sera, Quinjet...
        for src in ln.mine:
            if src.d.hand_cost and src.revealed and not src.silenced:
                c += src.d.hand_cost(g, src, name)
    return _cost_tail(g, c)


def _cost_tail(g, c):
    if getattr(g, "cost_up_turn", None) == g.turn:  # Sandman
        c = min(6, c + 1) if c < 6 else c
    wave = getattr(g, "wave", None)
    if wave and wave[0] <= g.turn <= wave[1]:
        c = min(c, 4)
    if getattr(g, "swan_until", -1) >= g.turn and c == 1:
        c = 0
    return max(0, c)


def max_plays(g):
    """Electro: only one card a turn."""
    for j, ln in enumerate(g.lanes):                  # Parker Industries: the turn it's revealed
        if "parker" in ln.ld.flags and g.turn == j + 1:
            return 1
    return 1 if any(_flagged(ln, "one_card") for ln in g.lanes) else 99


def closed_lane(g, li):
    """No one can play here now (Professor X, a flooded location)."""
    flooded = getattr(g, "flooded", None)
    if flooded and li in flooded and g.turn > flooded[li]:
        return True
    if li in getattr(g, "dead", ()):
        return True
    fx = getattr(g, "ofx", None)
    if fx is not None and fx.has(li, "lockdown"):
        return True
    return _flagged(g.lanes[li], "lockdown")


def forced_lane(g):
    for li, lane in enumerate(g.lanes):
        if lane.ld.forced_turn == g.turn or (lane.ld.forced_on_reveal and g.turn == li + 1):
            return li
    return None


def can_play_here(g, li, name, extra_used=0):
    lane = g.lanes[li]
    if len(lane.mine) + extra_used >= lane.capacity:
        return False
    f = forced_lane(g)
    if f is not None and f != li:
        return False
    if lane.ld.can_play and not lane.ld.can_play(g, li, name):
        return False
    if closed_lane(g, li) or _flagged(lane, "blocks_my_plays"):
        return False
    if _flagged(lane, "goose") and cost_here(g, li, name) >= 4:
        return False
    d = get_card(name)
    if d.can_play and not d.can_play(g, li):
        return False
    return True


def legal_plays(g, maximal_only=True):
    """All ways to play cards from hand this turn.

    With maximal_only, a play is dropped when another card from hand could
    still be added to it (you would be leaving energy unspent for no reason).
    """
    hand = g.hand
    n = len(hand)
    min_cost = [min(cost_here(g, li, nm) for li in range(3)) for nm in hand]
    plays = []
    for k in range(1, min(n, max_plays(g)) + 1):
        for idxs in itertools.combinations(range(n), k):
            if sum(min_cost[i] for i in idxs) > g.energy:
                continue
            names = [hand[i] for i in idxs]
            for lanes in itertools.product(range(3), repeat=k):
                used = [0, 0, 0]
                spent = 0
                ok = True
                for nm, li in zip(names, lanes):
                    if not can_play_here(g, li, nm, used[li]):
                        ok = False
                        break
                    used[li] += 1
                    spent += cost_here(g, li, nm)
                if not ok or spent > g.energy:
                    continue
                plays.append((tuple(zip(names, lanes)), idxs, used, spent))

    if maximal_only:
        kept = []
        for play, idxs, used, spent in plays:
            left = g.energy - spent
            extendable = any(
                i not in idxs and any(
                    cost_here(g, li, hand[i]) <= left and can_play_here(g, li, hand[i], used[li])
                    for li in range(3))
                for i in range(n))
            if not extendable:
                kept.append(play)
        out = kept
    else:
        out = [p[0] for p in plays]

    if any("morag" in ln.ld.flags for ln in g.lanes):
        out = [p for p in (_morag_order(g, p) for p in out) if p is not None]

    # Order matters when two or more cards have On Reveal abilities.
    expanded = []
    seen_all = set()
    for play in out:
        reveals = sum(1 for nm, _ in play if get_card(nm).on_reveal)
        perms = itertools.permutations(play) if reveals >= 2 else [play]
        for perm in perms:
            if perm not in seen_all:
                seen_all.add(perm)
                expanded.append(perm)
    if any("morag" in ln.ld.flags for ln in g.lanes):
        expanded = [p for p in expanded if not p or "morag" not in g.lanes[p[0][1]].ld.flags]
    return expanded or [()]


def _morag_order(g, play):
    """Morag: your first card each turn can't be played there. Put another card first."""
    if not play or "morag" not in g.lanes[play[0][1]].ld.flags:
        return play
    for k, (nm, li) in enumerate(play):
        if "morag" not in g.lanes[li].ld.flags:
            return (play[k],) + play[:k] + play[k + 1:]
    return None


def play_lines(play):
    """One line per step: moves first ("Move Nightcrawler → Left"), then cards to play."""
    moves = [f"Move {base_name(p[0])} → {LANE_NAMES[p[1]]}" for p in play if len(p) == 3]
    cards = [f"{base_name(p[0])} → {LANE_NAMES[p[1]]}" for p in play if len(p) == 2]
    return moves + cards


def move_options(g, play):
    """Moves you could make this turn alongside a play: ((name, to, from),) each."""
    placing = [0, 0, 0]
    for step in play:
        if len(step) == 2:
            placing[step[1]] += 1
    out = []
    for src, ln in enumerate(g.lanes):
        for c in ln.mine:
            if not (c.revealed and not c.silenced and c.moved < c.d.move_limit and c.turn_played < g.turn):
                continue
            for dst in range(3):
                if dst == src or len(g.lanes[dst].mine) + placing[dst] >= g.lanes[dst].capacity:
                    continue
                gc = g.copy()
                cc = next(x for x in gc.lanes[src].mine if x.name == c.name and x.order == c.order)
                if move(gc, cc, src, dst):
                    out.append(((c.name, dst, src),))
    return out


def describe_play(play):
    if not play:
        return "Pass (play nothing)"
    parts = play_lines(play)
    if len(parts) == 1:
        return parts[0]
    return ", then ".join(parts)


# ---------------------------------------------------------------------------
# Opponent model
# ---------------------------------------------------------------------------

@dataclass
class OpponentModel:
    """A stand-in for an unknown opponent.

    Each turn they spend their energy for roughly `mean_eff` power per energy
    (with spread), sometimes do nothing visible, sometimes pop a big combo, and
    put power where locations are close. Now and then they also knock power
    off one of your locations (destroy, debuff, move effects).
    """
    mean_eff: float = 1.55
    sd_eff: float = 0.45
    p_skip: float = 0.07
    p_burst: float = 0.08
    p_disrupt: float = 0.06
    focus: float = 6.0

    def sample(self, g, rng):
        E = g.turn
        open_slots = [max(0, ln.capacity - len(ln.opp_cards)) for ln in g.lanes]
        f = forced_lane(g)
        if f is not None:
            open_slots = [s if i == f else 0 for i, s in enumerate(open_slots)]
        for i, ln in enumerate(g.lanes):
            if (ln.ld.can_play and not ln.ld.can_play(g, i, None)) or closed_lane(g, i):
                open_slots[i] = 0
            ofx = getattr(g, "ofx", None)
            if ofx is not None and ofx.has(i, "no_opp_play"):
                open_slots[i] = 0
        if getattr(g, "cost_up_turn", None) == g.turn or getattr(g, "opp_cost_up_turn", None) == g.turn:
            E = max(0, E - 1)
        E = max(0, E + sum(d for t, d in getattr(g, "opp_energy_mods", ()) if t == g.turn))
        if sum(open_slots) == 0 or rng.random() < self.p_skip:
            return []
        total = E * max(0.3, rng.gauss(self.mean_eff, self.sd_eff))
        if rng.random() < self.p_burst:
            total += E * rng.uniform(0.5, 1.5)
        ncards = max(1, min(sum(open_slots), E, round(E / rng.uniform(1.7, 3.0))))
        shares = [rng.random() + 0.2 for _ in range(ncards)]
        s = sum(shares)
        mine, theirs = powers(g)
        adds = []
        for share in shares:
            weights = []
            for li in range(3):
                if open_slots[li] <= 0:
                    weights.append(0.0)
                    continue
                d = mine[li] - theirs[li]
                w = 0.2 + math.exp(-abs(d) / self.focus)
                if 0 < d < 12:
                    w *= 1.3
                weights.append(w)
            if sum(weights) == 0:
                break
            li = _pick(rng, weights)
            open_slots[li] -= 1
            pw = round(total * share / s)
            debuff = getattr(g, "opp_debuff", None)     # Scorpion: cards in their hand are weaker
            if debuff and debuff[0] > 0:
                pw -= debuff[1]
                g.opp_debuff = (debuff[0] - 1, debuff[1])
            nxt = getattr(g, "opp_next", ())
            if nxt:
                pw -= nxt[0]
                g.opp_next = nxt[1:]
            adds.append((li, max(pw, 0)))
        if g.turn >= 3 and rng.random() < self.p_disrupt:
            target = max(range(3), key=lambda i: mine[i] - theirs[i])
            hit = round(rng.uniform(3, 9) * g.turn / 5)
            adds.append((target, -hit))  # negative = power taken off your side
        return adds


def _opening_rollout(deck_list, seed, model):
    rng = random.Random(seed)
    d = list(deck_list)
    rng.shuffle(d)
    if "Quicksilver" in d:  # starts in your opening hand
        d.remove("Quicksilver")
        d.insert(0, "Quicksilver")
    for n in [n for n in d if "opening_hand" in get_card(n).flags]:
        d.remove(n)
        d.insert(0, n)
    for n in [n for n in d[:4] if "turn2_draw" in get_card(n).flags]:  # Domino: drawn on turn 2
        d.remove(n)
        d.insert(4, n)
    g = Game(turn=1, energy=1, lanes=[Lane() for _ in range(3)], hand=d[:4], deck=d[4:])
    g.rng = rng
    g.opening = tuple(d[:3])
    for n in deck_list:
        if get_card(n).game_start:
            get_card(n).game_start(g, n)
    g.energy = 1 + getattr(g, "max_bonus", 0)
    return rollout(g, greedy_play(g), seed, model)


def calibrate_opponent(deck_list, n=500, target=0.5):
    """Tune the stand-in opponent to be as strong as your deck.

    Finds the opponent strength at which your deck wins `target` of games from
    an empty board, so win chances later on reflect the board, not the deck.
    """
    lo, hi = 0.8, 4.0
    for _ in range(8):
        mid = (lo + hi) / 2
        model = OpponentModel(mean_eff=mid, sd_eff=0.28 * mid)
        wr = sum(_opening_rollout(deck_list, s, model) for s in range(n)) / n
        if wr > target:
            lo = mid
        else:
            hi = mid
    mid = (lo + hi) / 2
    return OpponentModel(mean_eff=round(mid, 3), sd_eff=round(0.28 * mid, 3))


def _pick(rng, weights):
    r = rng.random() * sum(weights)
    for i, w in enumerate(weights):
        r -= w
        if r <= 0:
            return i
    return len(weights) - 1


# ---------------------------------------------------------------------------
# Turn simulation
# ---------------------------------------------------------------------------

def _winning_lanes(g):
    mine, theirs = powers(g)
    return sum(m > t for m, t in zip(mine, theirs)) - sum(t > m for m, t in zip(mine, theirs)), sum(mine) - sum(theirs)


def _place(g, nm, li):
    """Put a card from your hand face down; returns (location, card) after any instant moves."""
    if nm not in g.hand:  # changed in hand by a card played earlier this turn (Captain Britain...)
        nm = next((h for h in g.hand if base_name(h) == base_name(nm)), None)
        if nm is None:
            return None
    g.energy -= cost_here(g, li, nm)
    g.hand.remove(nm)
    g.n_played = getattr(g, "n_played", 0) + 1
    inst = CardInst(nm, revealed=False, turn_played=g.turn, order=g.n_played)
    g.lanes[li].mine.append(inst)
    nb = getattr(g, "next_bonus", None)          # Forge, Stick: "the next card you play"
    if nb and g.turn > nb[1]:
        inst.buff += nb[0]
        g.next_bonus = None
    zero = getattr(g, "zero", None)              # Zero: the next card loses its abilities
    if zero is not None and g.turn > zero:
        inst.silenced = True
        g.zero = None
    sh = getattr(g, "shuri", None)               # Shuri: double the next card if played there
    if sh is not None and g.turn > sh[1]:
        g.shuri = None
        if sh[0] == li:
            g.shuri_target = inst.order
    fist = getattr(g, "iron_fist", None)         # Iron Fist: next card moves left
    if fist is not None and g.turn > fist:
        g.iron_fist = None
        if li > 0 and move(g, inst, li, li - 1):
            li -= 1
    ar = getattr(g, "arana", None)               # Arana: next card +1 and moves right
    if ar is not None and g.turn > ar:
        g.arana = None
        inst.buff += 1
        if li < 2 and move(g, inst, li, li + 1):
            li += 1
    for j, ln in enumerate(g.lanes):             # "After you play a card..." abilities
        for c in list(ln.mine):
            if c is not inst and c.revealed and not c.silenced and c.d.on_play_other and c in ln.mine:
                c.d.on_play_other(g, j, c, li, inst)
    li = next((j for j, ln in enumerate(g.lanes) if inst in ln.mine), li)
    return li, inst


def _voluntary_moves(g):
    """Moveable cards: move one if it clearly helps (decided on the board as it stands)."""
    if getattr(g, "no_auto_move_turn", None) == g.turn:
        return   # this turn's moves were decided explicitly (the advice weighs them)
    movers = [(li, c) for li, ln in enumerate(g.lanes) for c in ln.mine
              if c.revealed and not c.silenced and c.moved < c.d.move_limit and g.turn > c.turn_played]
    if not movers:
        return
    spread = 2.5 + 0.5 * remaining_opp_energy(g)
    for li, c in movers:
        li = next((j for j, ln in enumerate(g.lanes) if c in ln.mine), None)
        if li is None:
            continue
        base = static_score(g, spread) + 0.002
        best = None
        for dst in range(3):
            if dst == li:
                continue
            gc = g.copy()
            cc = next(x for x in gc.lanes[li].mine if x.order == c.order and x.name == c.name)
            if move(gc, cc, li, dst):
                s = static_score(gc, spread)
                if s > base and (best is None or s > best[0]):
                    best = (s, dst)
        if best and move(g, c, li, best[1]):
            c.moved += 1
            g.vol_move_turn = g.turn


def _reveal_times(g, li, inst):
    ld = g.lanes[li].ld
    n = 2 if ld.reveal_repeat else 1
    for c in g.lanes[li].mine:
        if c is not inst and c.revealed and not c.silenced:
            if "wong" in c.d.flags:
                n *= 2
            elif "torres" in c.d.flags and inst.cost == 1:
                n *= 2
    return n


def play_turn(g, play, opp_rng, model):
    check_time()
    placed = []
    # Moves happen during your turn, before anything is revealed, so they're decided
    # on the board as it stands (in simulated later turns, by a simple rule).
    _voluntary_moves(g)
    for step in play:   # moves you make this turn: (name, to, from)
        if len(step) == 3:
            nm, dst, src = step
            inst = next((c for c in g.lanes[src].mine if c.name == nm and c.revealed
                         and c.moved < c.d.move_limit and c.turn_played < g.turn), None)
            if inst is not None and move(g, inst, src, dst):
                inst.moved += 1
    for step in play:
        if len(step) != 2:
            continue
        nm, li = step
        p = _place(g, nm, li)
        if p is not None:
            placed.append(p)

    adds = model.sample(g, opp_rng) if model else []
    g._adds = adds  # what the opponent plays this turn (Juggernaut, Leader...)
    for ln in g.lanes:
        ln.opp_played_this_turn = 0
    for li, pw in adds:
        if pw >= 0:
            g.lanes[li].opp_played_this_turn += 1

    played_here = [0, 0, 0]
    for li, _ in placed:
        played_here[li] += 1
    g.played_counts = tuple(played_here)

    lanes_diff, power_diff = _winning_lanes(g)
    i_first = lanes_diff > 0 or (lanes_diff == 0 and power_diff >= 0)

    fx = getattr(g, "ofx", None)

    def opp_reveal():
        for li, pw in adds:
            if pw >= 0:
                if fx is not None:
                    pw = max(0, round(fx.adjust_add(li, pw)))
                g.lanes[li].opp_cards.append(pw)
            else:
                g.lanes[li].my_offset += pw

    if not i_first:
        opp_reveal()
    for li, inst in placed:
        # a card can have moved since it was played (Heimdall, Doctor Strange...)
        li = next((j for j, ln in enumerate(g.lanes) if inst in ln.mine), None)
        if li is None:
            continue
        inst.revealed = True
        ld = g.lanes[li].ld
        if ld.on_play:
            ld.on_play(g, li, inst)
        for j, ln in enumerate(g.lanes):     # Asteroid M
            if ln.ld.on_play_any and inst in g.lanes[li].mine:
                ln.ld.on_play_any(g, j, li, inst)
        li = next((j for j, ln in enumerate(g.lanes) if inst in ln.mine), None)
        if li is None:
            continue
        ld = g.lanes[li].ld
        blocked = ld.reveal_disabled or _flagged(g.lanes[li], "blocks_reveals") or inst.silenced \
            or (fx is not None and fx.has(li, "block_reveals"))
        reveal = inst.d.on_reveal
        if reveal and not blocked:
            for _ in range(_reveal_times(g, li, inst)):
                li = next((j for j, ln in enumerate(g.lanes) if inst in ln.mine), None)
                if li is None:
                    break
                reveal(g, li, inst)
        if getattr(g, "shuri_target", None) == inst.order:
            g.shuri_target = None
            inst.buff += inst.d.power + inst.buff
    if i_first:
        opp_reveal()

    g.played_names = tuple(inst.name for _, inst in placed)
    if any(played_here):
        g.lane_turns = tuple(g.turn if played_here[j] else t
                             for j, t in enumerate(getattr(g, "lane_turns", (0, 0, 0))))
    g.reveals_played = getattr(g, "reveals_played", 0) + sum(1 for _, c in placed if c.d.on_reveal)
    for li, lane in enumerate(g.lanes):
        for c in list(lane.mine):
            if c not in lane.mine or not c.revealed or c.silenced:
                continue
            if c.d.after_turn:
                c.d.after_turn(g, li, c, played_here[li])
            # Activate: used on the turn after the card is played
            if c.d.activate and not c.used and g.turn > c.turn_played and c in lane.mine:
                c.used = True
                c.d.activate(g, li, c)
    for li, lane in enumerate(g.lanes):
        if lane.ld.end_of_turn:
            lane.ld.end_of_turn(g, li)
    for nm in list(g.hand):  # Black Cat leaves your hand at the end of each turn; Makkari runs out
        d = get_card(nm)
        if "discard_eot" in d.flags:
            discard(g, nm)
        elif d.in_hand_eot and nm in g.hand:
            d.in_hand_eot(g, nm)
    g.last_played = len(placed)
    unspent = max(0, g.energy)
    g.unspent_last = unspent
    if unspent:
        g.unspent_turns = getattr(g, "unspent_turns", 0) + 1
        g.unspent_streak = getattr(g, "unspent_streak", 0) + 1
    else:
        g.allspent_turns = getattr(g, "allspent_turns", 0) + 1
        g.unspent_streak = 0
    if len(placed) >= 2:
        g.multi_turns = getattr(g, "multi_turns", 0) + 1
    g._adds = None


def start_turn(g, deck_rng):
    check_time()
    g.turn += 1
    if g.turn == 2:  # Domino: always drawn on turn 2
        for n in [n for n in g.deck if "turn2_draw" in get_card(n).flags]:
            g.deck.remove(n)
            g.deck.append(n)
    if g.deck and len(g.hand) < HAND_LIMIT:
        drawn = g.deck.pop()
        for j, ln in enumerate(g.lanes):        # Jubilee Silver Surfer, Namorita...
            for c in ln.mine:
                if c.revealed and not c.silenced and c.d.on_draw:
                    drawn = c.d.on_draw(g, j, c, drawn) or drawn
        g.hand.append(drawn)
    g.energy = g.turn + sum(ln.ld.energy_bonus + (ln.ld.energy_on_turn or {}).get(g.turn, 0)
                            for ln in g.lanes)
    g.energy += getattr(g, "max_bonus", 0) + sum(d for t, d in getattr(g, "energy_mods", ()) if t == g.turn)
    g.energy = max(0, g.energy)
    for j, ln in enumerate(g.lanes):            # locations: Castle Blackstone, Reed's Lab...
        if ln.ld.start_of_turn:
            ln.ld.start_of_turn(g, j)
    for j, ln in enumerate(g.lanes):            # Start of Turn abilities
        for c in list(ln.mine):
            if c.revealed and not c.silenced and c.d.start_of_turn and c in ln.mine:
                c.d.start_of_turn(g, j, c)


def _special(d):
    return bool(d.on_reveal or d.after_turn or d.activate or d.has_ongoing or d.start_of_turn
                or d.on_play_other or d.end_of_game)


def _try(g, nm, li):
    """Board value after playing `nm` at `li` and letting its abilities happen once."""
    gc = g.copy()
    gc.hand = [n for n in gc.hand]
    if nm in gc.hand:
        gc.hand.remove(nm)
    inst = CardInst(nm, turn_played=gc.turn, order=getattr(gc, "n_played", 0) + 1)
    gc.lanes[li].mine.append(inst)
    d = inst.d
    try:
        if d.on_reveal and not _flagged(gc.lanes[li], "blocks_reveals"):
            d.on_reveal(gc, li, inst)
        left = max(1, min(3, gc.last_turn - gc.turn + 1))
        for _ in range(left if d.after_turn else 0):
            j = next((k for k, ln in enumerate(gc.lanes) if inst in ln.mine), None)
            if j is None:
                break
            d.after_turn(gc, j, inst, 1)
        j = next((k for k, ln in enumerate(gc.lanes) if inst in ln.mine), None)
        if d.activate and j is not None and gc.turn < gc.last_turn:
            d.activate(gc, j, inst)
    except Exception:
        pass
    return gc


def _costs_can_change(g):
    """Anything that could make a card cost other than its printed Cost here and now."""
    for ln in g.lanes:
        if ln.ld.cost_delta or ln.ld.global_cost:
            return True
        for c in ln.mine:
            if c.d.hand_cost:
                return True
    if getattr(g, "cost_up_turn", None) == g.turn or getattr(g, "wave", None) or \
            getattr(g, "swan_until", -1) >= g.turn:
        return True
    return any(get_card(nm).cost_fn for nm in g.hand)


def greedy_play(g):
    """Fast stand-in for your own future turns inside a simulation."""
    hand = g.hand
    n = len(hand)
    if not n or g.energy <= 0 and not _costs_can_change(g):
        return ()
    if _costs_can_change(g):
        costs = [min(cost_here(g, li, nm) for li in range(3)) for nm in hand]
    else:
        costs = [get_card(nm).cost for nm in hand]
    # What each card adds. For cards with abilities that depends on the board, so
    # measure it at the best location; otherwise use its Power.
    worth = []
    base = None
    spread = 2.5 + 0.5 * remaining_opp_energy(g)
    tried = {}   # (name, lane) -> static score of the board after playing it there
    for k, nm in enumerate(hand):
        d = get_card(nm)
        if costs[k] > g.energy:
            worth.append(d.power)   # can't play it this turn anyway
            continue
        if _special(d):
            if base is None:
                m, t = powers(g)
                base = sum(m) - sum(t)
            gain = None
            simple = not (d.on_reveal or d.after_turn or d.activate or d.start_of_turn
                          or d.on_play_other or d.end_of_game)
            for li in range(3):
                if not can_play_here(g, li, nm):
                    continue
                if simple:   # Ongoing only: measure in place
                    g.lanes[li].mine.append(CardInst(nm))
                    m, t = powers(g)
                    tried[(nm, li)] = static_score(g, spread)
                    g.lanes[li].mine.pop()
                else:
                    gc = _try(g, nm, li)
                    m, t = powers(gc)
                    tried[(nm, li)] = static_score(gc, spread)
                v = sum(m) - sum(t) - base
                gain = v if gain is None else max(gain, v)
            worth.append(d.power if gain is None else gain)
        else:
            worth.append(d.power)
    limit = max_plays(g)
    best, best_val = (), -1.0
    for mask in range(1, 1 << n):
        if limit < 99 and bin(mask).count("1") > limit:
            continue
        cost = power = 0
        for i in range(n):
            if mask >> i & 1:
                cost += costs[i]
                power += worth[i]
        if cost <= g.energy:
            val = power + 0.6 * cost
            if val > best_val:
                best_val, best = val, tuple(hand[i] for i in range(n) if mask >> i & 1)
    if not best:
        return ()

    play = []
    used = [0, 0, 0]
    energy = g.energy
    for nm in sorted(best, key=lambda x: -get_card(x).power):
        best_li, best_s = None, -1e9
        sp = _special(get_card(nm))
        base = None if sp else powers(g)
        srcs = None if sp else _sources(g)
        for li in range(3):
            if not can_play_here(g, li, nm, used[li]) or cost_here(g, li, nm) > energy:
                continue
            if sp:
                s = tried.get((nm, li))
                if s is None:
                    s = static_score(_try(g, nm, li), spread)
            else:
                # A card with no abilities only adds its own Power where it lands
                inst = CardInst(nm)
                mine = list(base[0])
                mult = 1
                for sli, src, rep in srcs:
                    if src.d.lane_mult:
                        mult *= src.d.lane_mult(g, sli, src, li) ** rep
                mine[li] += card_power_raw(g, li, inst, srcs) * mult
                s = _score_from(mine, base[1], spread)
            if s > best_s:
                best_li, best_s = li, s
        if best_li is not None:
            g.lanes[best_li].mine.append(CardInst(nm))
            used[best_li] += 1
            energy -= cost_here(g, best_li, nm)
            play.append((nm, best_li))
    for nm, li in reversed(play):
        g.lanes[li].mine.pop()
    play = tuple(play)
    if play and any("morag" in ln.ld.flags for ln in g.lanes):
        play = _morag_order(g, play) or tuple(p for p in play if "morag" not in g.lanes[p[1]].ld.flags)
    return play


def rollout(g0, play, seed, model):
    g = g0.copy()
    deck_rng = random.Random(seed)
    opp_rng = random.Random(seed + 7_919_000)
    deck_rng.shuffle(g.deck)
    g.rng = deck_rng  # for abilities with a random target
    g.no_auto_move_turn = g.turn
    play_turn(g, play, opp_rng, model)
    while g.turn < g.last_turn:
        start_turn(g, deck_rng)
        play_turn(g, greedy_play(g), opp_rng, model)
    end_game(g)
    return result(g)


def end_game(g):
    for j, ln in enumerate(g.lanes):            # Yashida Base
        if ln.ld.end_of_game:
            ln.ld.end_of_game(g, j)
    for j, ln in enumerate(g.lanes):            # Captain Marvel, Dracula...
        for c in list(ln.mine):
            if c.revealed and not c.silenced and c.d.end_of_game and c in ln.mine:
                c.d.end_of_game(g, j, c)


# ---------------------------------------------------------------------------
# Advice
# ---------------------------------------------------------------------------

@dataclass
class Option:
    play: tuple
    wins: float = 0.0
    draws: float = 0.0
    n: int = 0

    @property
    def p_win(self):
        return self.wins / self.n if self.n else 0.0

    @property
    def p_draw(self):
        return self.draws / self.n if self.n else 0.0

    @property
    def score(self):
        return self.p_win + 0.5 * self.p_draw


@dataclass
class Advice:
    best: Option
    ranked: list
    cubes: str
    cube_reason: str
    notes: list = field(default_factory=list)
    seconds: float = 0.0
    turn: int = 6
    why: list = field(default_factory=list)

    def shown(self, opt):
        """Win chance to show: the simulation's, pulled toward 50% early on (see honest)."""
        return honest(opt.score, self.turn)

    def short(self):
        """Fits in the bubble (it must stay above the board): the play, the odds and a
        confidence word, and the runner-up only when it's about as good with other cards
        or places. The reasons and the other options are in the details (tap)."""
        p = round(100 * self.shown(self.best))
        play = "\n".join(play_lines(self.best.play)) or "Pass"
        close = None
        if len(self.ranked) > 1:
            alt = self.ranked[1]
            gap = self.shown(self.best) - self.shown(alt)
            if gap < 0.03 and sorted(alt.play) != sorted(self.best.play):
                close = describe_play(alt.play)
                if len(close) > 34:   # first step only
                    close = play_lines(alt.play)[0] + " …"
        conf = "Low" if getattr(self, "doubts", None) else ("Med" if close else "High")
        if self.cubes == "RETREAT":
            out = f"RETREAT · win ~{p}% · {conf}\nIf you stay:\n{play}"
        else:
            out = f"{play}\nWin ~{p}% · {self.cubes} · {conf}"
        if close:
            out += f"\nAs good: {close}"
        return out

    def long(self, top=4):
        lines = [f"Best: {describe_play(self.best.play)}",
                 f"Win chance ~{round(100 * self.shown(self.best))}%",
                 f"Cubes: {self.cubes} ({self.cube_reason})"]
        if self.why:
            lines.append("Why:")
            lines += [f"  {w}" for w in self.why]
        if len(self.ranked) > 1:
            lines.append("Other options:")
            for o in self.ranked[1:top]:
                lines.append(f"  {describe_play(o.play)}: ~{round(100 * self.shown(o))}%")
        lines += [f"Note: {n}" for n in self.notes]
        return "\n".join(lines)


def _run(g, opt, model, start, stop):
    for seed in range(start, stop):
        r = rollout(g, opt.play, seed, model)
        if r == 1.0:
            opt.wins += 1
        elif r == 0.5:
            opt.draws += 1
        opt.n += 1


# How far to trust the simulation's win chance on each turn. Early on the opponent's
# hand is unknown and picking the best of many plays flatters the estimate, so it's
# pulled toward a coin flip; by the last turn little is left to chance.
TRUST = {1: 0.45, 2: 0.55, 3: 0.65, 4: 0.75, 5: 0.85}


def honest(p, turn):
    return 0.5 + TRUST.get(turn, 0.95) * (p - 0.5)


def cube_advice(g, opt):
    """Compare the cube value of playing on, snapping and retreating.

    Retreating now loses the current stake; playing to the end doubles it, and a
    pending opponent snap doubles it again. The win chance is only an estimate
    (the opponent's hand is unknown), so it's pulled toward a coin flip first,
    and retreating is only suggested late (turn 5 on) or after the opponent snaps,
    when there's least left that could turn the game around.
    """
    shrink = TRUST.get(g.turn, 0.95)
    pw = 0.5 + shrink * (opt.p_win - 0.5)
    pl = 0.5 + shrink * ((1.0 - opt.p_win - opt.p_draw) - 0.5)
    score = 0.5 + shrink * (opt.score - 0.5)
    stake = g.stake
    final = stake * 2 * (2 if g.opp_snapped else 1)
    ev_stay = (pw - pl) * final
    ev_retreat = -stake
    late = g.turn >= g.last_turn - 1 or g.opp_snapped
    no_retreat = g.turn > 5 and any("no_late_retreat" in ln.ld.flags for ln in g.lanes)
    if late and not no_retreat and score < 0.25 and ev_retreat > ev_stay + 0.05 * stake:
        return "RETREAT", f"staying averages {ev_stay:+.1f} cubes vs {ev_retreat:+.0f} for retreating"
    if not g.i_snapped and score >= 0.65:
        return "SNAP", "you're a clear favourite"
    if score >= 0.55:
        return "PLAY ON", "slight edge, not enough to snap"
    if score >= 0.45:
        return "PLAY ON", "about even"
    if score >= 0.25 or not late:
        return "PLAY ON", "behind, but there's time to turn it around"
    return "PLAY ON", "behind; retreating saves little at this stake"


def advise(g, model=None, quick=60, deep=400, keep=6, prefilter=40, time_limit=None, notes=None):
    model = model or OpponentModel()
    t0 = time.time()
    notes = list(notes or [])
    for i, ln in enumerate(g.lanes):
        if ln.loc and not is_known(ln.loc):
            if ln.ld.text.startswith("("):
                notes.append(f"{LANE_NAMES[i]} location '{ln.loc}' isn't one I know (misread?); treated as no effect.")
            else:
                notes.append(f"{LANE_NAMES[i]} location '{ln.loc}' ({ln.ld.text}) isn't modelled; treated as no effect.")
    seen = set()
    for nm in list(g.hand) + [c.name for ln in g.lanes for c in ln.mine]:
        d = get_card(nm)
        if nm.startswith("Unknown"):
            continue  # the screen reader already says it didn't recognise this card
        if not d.modelled and base_name(nm) not in seen:
            seen.add(base_name(nm))
            notes.append(f"{base_name(nm)}'s ability isn't modelled ({d.text}); treated as no ability.")

    if g.turn <= 2:
        deep = min(deep, 200)  # early on, plays are close and a lot can still happen
    # Late and already ahead: fewer sims needed
    if g.turn >= 5:
        mine, theirs = powers(g)
        if sum(mine) > sum(theirs) + 8:
            deep = min(deep, 150)
    if time_limit:
        # On the phone time is short: look briefly at fewer plays and spend the
        # rest on the few that matter.
        prefilter, quick = min(prefilter, 25), min(quick, 40)
    # A hard stop well past the time limit: whatever happens in a simulated game, the
    # search ends and the best play found so far is given.
    _hard_stop[0] = t0 + (1.5 * time_limit + 3 if time_limit else 300)
    timed_out = False
    options, alive, dropped = [], [], []
    try:
        plays = legal_plays(g)
        if len(plays) > prefilter or time_limit:
            # Order by a quick look at the board after each play: the most promising first,
            # so if time runs short, it's the least promising that get no games.
            spread = 2.5 + 0.5 * remaining_opp_energy(g)
            scored = []
            for p in plays:
                gc = g.copy()
                play_turn(gc, p, None, None)
                base = static_score(gc, spread)
                # Strong Ongoing synergy bonuses (Spectrum / Blue Marvel / Iron Man / Ka-Zar / Ultron)
                bonus = 0.0
                hand_names = [h if isinstance(h, str) else h.name for h in g.hand]
                ongoing_cards = []
                for ln in gc.lanes:
                    for c in ln.mine:
                        if get_card(c.name).has_ongoing and not c.silenced:
                            ongoing_cards.append(c.name)
                ongoing_on_board = len(ongoing_cards)
                has_ironman = any("Iron Man" in c.name for c in [x for ln in gc.lanes for x in ln.mine])
                has_bluemarvel = any("Blue Marvel" in c.name for c in [x for ln in gc.lanes for x in ln.mine])
                has_kazar = any("Ka-Zar" in c.name for c in [x for ln in gc.lanes for x in ln.mine])

                # Spectrum payoff
                if "Spectrum" in hand_names and ongoing_on_board >= 3 and g.turn >= 5:
                    bonus += 0.35 + 0.06 * min(ongoing_on_board, 8)  # god-tier Spectrum value
                # Blue Marvel + many bodies
                if "Blue Marvel" in hand_names and g.turn == 5:
                    bonus += 0.12
                if has_bluemarvel and ongoing_on_board >= 4:
                    bonus += 0.08
                # Iron Man placement value
                if "Iron Man" in hand_names:
                    empty_or_thin = sum(1 for ln in gc.lanes if len(ln.mine) <= 1)
                    bonus += 0.07 * empty_or_thin
                # Ka-Zar with 1-drops already out
                one_drops = sum(1 for ln in gc.lanes for c in ln.mine if get_card(c.name).cost == 1)
                if has_kazar and one_drops >= 2:
                    bonus += 0.05
                # Ultron as finisher
                if "Ultron" in hand_names and g.turn == 6:
                    bonus += 0.14
                if g.turn <= 3:
                    for li, ln in enumerate(gc.lanes):
                        if len(ln.mine) == 1 and ln.ld.card_bonus:
                            bonus += 0.04   # Atlantis-style solo +5
                        if ln.ld.reveal_repeat and any(get_card(c.name).on_reveal for c in ln.mine):
                            bonus += 0.02   # Wong-style double On Reveal
                        if ln.ld.ongoing_repeat:
                            bonus += 0.02
                scored.append((base + bonus, p))
            scored.sort(key=lambda x: -x[0])
            plays = [p for _, p in scored[:prefilter]]

        # Successive halving: every play gets a short look, the better half gets twice as
        # many games, and so on, so the time goes to the plays that could be best. All plays
        # replay the same simulated games (same seeds), so they're compared on equal luck.
        options = [Option(p) for p in plays]
        n = 16 if time_limit else max(16, quick // 2)
        # On a slow phone the first look alone could take all the time: past half the
        # limit, the rest get fewer games, and the least promising none.
        for k, o in enumerate(options):
            used = time.time() - t0
            if time_limit and used > 0.75 * time_limit and k >= 2:
                break
            _run(g, o, model, 0, n if not time_limit or used < 0.5 * time_limit else max(4, n // 4))
        options = [o for o in options if o.n] or options[:1]
        options.sort(key=lambda o: -o.score)
        # Moving a Moveable card (Nightcrawler...) this turn, with each of the best plays
        extra = []
        for o in options[:4]:
            for mv in move_options(g, o.play):
                extra.append(Option(mv + o.play))
        for o in extra:
            if time_limit and time.time() - t0 > 0.75 * time_limit:
                break
            _run(g, o, model, 0, n)
        options = sorted(options + [o for o in extra if o.n], key=lambda o: -o.score)
        # When that was quick (a last turn's games are short), look again at every play
        # before dropping any: 16 games can't tell apart plays a few percent apart, and the
        # best one could go first. (Moving Nightcrawler to make space for White Tiger's
        # Tiger was dropped this way.)
        if time_limit:
            for o in options:
                if time.time() - t0 > 0.3 * time_limit:
                    break
                if o.n < 48:
                    _run(g, o, model, o.n, 48)
            options.sort(key=lambda o: (-o.score, -o.n))

        def fits_in_time(k):
            """How many of k more games fit before the limit, going by how long games have
            taken so far (a block of 64 early-turn games is half a second on a phone)."""
            if not time_limit:
                return k
            used = time.time() - t0
            per = used / max(1, sum(o.n for o in options))
            return max(0, min(k, int((time_limit - used) / max(per, 1e-5))))

        alive = list(options)
        target = max(o.n for o in alive) if alive else n
        while len(alive) > 1 and target < deep:
            if time_limit and time.time() - t0 > time_limit:
                break
            keep_n = max(2, (len(alive) + 1) // 2)
            dropped += alive[keep_n:]
            alive = alive[:keep_n]
            target = min(deep, target * 2)
            for o in alive:
                if time_limit and time.time() - t0 > time_limit:
                    break
                # in steps, so the time limit is checked often on a slow phone
                while o.n < target and not (time_limit and time.time() - t0 > time_limit):
                    k = fits_in_time(min(64, target - o.n))
                    if k <= 0:
                        break
                    _run(g, o, model, o.n, o.n + k)
            alive.sort(key=lambda o: (-o.score, -o.n))
            lead = alive[0]
            se = math.sqrt(max(lead.score * (1 - lead.score), 0.04) / max(1, lead.n))
            if len(alive) == 2 and lead.score - alive[1].score > 4 * se:
                break   # clear winner
        # Whatever time is left goes to the last two, so the pick between them is sure.
        while time_limit and len(alive) > 1 and time.time() - t0 < time_limit and alive[0].n < 4 * deep:
            k = fits_in_time(100) // 2
            if k < 4:
                break
            for o in alive[:2]:
                _run(g, o, model, o.n, o.n + min(50, k))
            alive.sort(key=lambda o: -o.score)
        if len(alive) == 1 and alive[0].n < min(deep, 200) and not (
                time_limit and time.time() - t0 > time_limit):
            _run(g, alive[0], model, alive[0].n, alive[0].n + fits_in_time(min(deep, 200) - alive[0].n))
    except OutOfTime:
        timed_out = True
        notes.append("Ran out of thinking time; this is the best play found so far.")
    finally:
        _hard_stop[0] = None
    if timed_out:
        seen_opts = {id(o) for o in alive}
        alive = [o for o in alive if o.n] + [o for o in options + dropped if o.n and id(o) not in seen_opts]
        alive.sort(key=lambda o: (-o.score, -o.n))
        dropped = []
        if not alive:
            # Not one game finished: the play that looks best on the board, at even odds.
            first = options[0].play if options else ()
            alive = [Option(first, draws=1.0, n=1)]
    finalists = alive
    finalists.sort(key=lambda o: (-o.score, -o.n))
    dropped.sort(key=lambda o: (-o.n, -o.score))
    ranked = finalists + dropped
    best = ranked[0]
    cubes, why = cube_advice(g, best)
    adv = Advice(best, ranked, cubes, why, notes, time.time() - t0, turn=g.turn)
    try:
        adv.why = explain(g, best.play, ranked)
    except Exception:
        adv.why = []
    return adv


def explain(g, play, ranked=()):
    """Short reasons: what the play does to each location before the opponent's
    cards this turn, the abilities that matter, and how it compares."""
    out = []
    gc = g.copy()
    gc.rng = random.Random(0)
    gc.no_auto_move_turn = gc.turn
    m0, t0 = powers(g)
    play_turn(gc, play, None, None)
    m1, t1 = powers(gc)
    for li in range(3):
        if m1[li] != m0[li] or t1[li] != t0[li]:
            lead = m1[li] - t1[li]
            state = "ahead by %d" % lead if lead > 0 else ("level" if lead == 0 else "behind by %d" % -lead)
            out.append(f"{LANE_NAMES[li]}: you {m0[li]} → {m1[li]} vs their {t1[li]} ({state}, before their cards this turn)")
    won = sum(1 for i in range(3) if m1[i] > t1[i])
    out.append(f"You'd lead {won} of 3 locations before they reveal.")
    for step in play:
        d = get_card(step[0])
        text = (d.text or "").strip()
        if len(step) == 3:
            out.append(f"{base_name(step[0])} moves now; it can't later if it's Moveable once.")
        elif text and any(k in text for k in ("On Reveal", "Ongoing", "End of Turn", "Activate")):
            out.append(f"{base_name(step[0])}: {text if len(text) <= 90 else text[:87] + '...'}")
    others = [o for o in ranked if o.play != play]
    if others:
        best_other = others[0]
        gap = round(100 * (best_other.score - ranked[0].score)) if ranked and ranked[0].play == play else None
        if gap is not None:
            out.append(f"Next best, {describe_play(best_other.play)}, wins about {-gap}% less often in the simulations.")
    return out


# ---------------------------------------------------------------------------
# Building a Game from a board description (what the screen reader produces)
# ---------------------------------------------------------------------------

def game_from_state(s: dict, notes=None) -> Game:
    """Build a Game from a plain dict.

    Keys: turn, energy (default = turn), last_turn (6), stake (1),
    locations [3 names or null], my_cards [[name or {name, power, played_turn}] x3],
    my_power [x3, optional], opp_power [x3], opp_cards [[powers] x3] or opp_count [x3],
    hand [names], hand_stats {name: [cost, power]}, deck_list [12 names],
    i_snapped, opp_snapped.
    """
    notes = notes if notes is not None else []
    turn = s["turn"]
    raw = s.get("my_cards", [[], [], []])
    my_cards = [[c if isinstance(c, str) else c["name"] for c in lane] for lane in raw]
    opp_power = s.get("opp_power", [0, 0, 0])
    if "opp_cards" in s:
        opp_cards = [list(l) for l in s["opp_cards"]]
    else:
        counts = s.get("opp_count", [0, 0, 0])
        opp_cards = [[opp_power[i] // counts[i]] * counts[i] if counts[i] else [] for i in range(3)]

    lanes = []
    for i in range(3):
        mine = []
        for c in raw[i]:
            nm = c if isinstance(c, str) else c["name"]
            inst = CardInst(nm, turn_played=(c.get("played_turn") or 0) if isinstance(c, dict) else 0,
                            moved=(c.get("moved") or 0) if isinstance(c, dict) else 0)
            mine.append(inst)
        lanes.append(Lane(loc=s.get("locations", [None] * 3)[i], mine=mine, opp_cards=opp_cards[i]))

    hand = list(s.get("hand", []))
    stats = s.get("hand_stats", {})
    hand = [with_stats(nm, *stats[nm]) if nm in stats and None not in stats[nm] else nm for nm in hand]

    on_board = [nm for lane in my_cards for nm in lane]
    remaining = Counter(s.get("deck_list", [])) - Counter(base_name(h) for h in hand) - Counter(on_board)
    deck = sorted(remaining.elements())

    last_turn = s.get("last_turn", 6)
    for lane in lanes:
        if lane.ld.last_turn == 7:
            last_turn = max(last_turn, 7)
        elif lane.ld.last_turn:
            last_turn = min(last_turn, max(turn, lane.ld.last_turn))
    g = Game(turn=turn, energy=s.get("energy", turn), lanes=lanes, hand=hand, deck=deck,
             last_turn=last_turn, stake=s.get("stake", 1),
             i_snapped=s.get("i_snapped", False), opp_snapped=s.get("opp_snapped", False))

    # Power shown on a card beyond what the model explains is a permanent buff.
    for i, lane in enumerate(g.lanes):
        for inst, c in zip(lane.mine, raw[i]):
            if isinstance(c, dict) and c.get("power") is not None:
                inst.buff = c["power"] - card_power_raw(g, i, inst)
            # Hawkeye waiting for a card next turn: shown at base power and played last turn.
            if inst.d.after_turn and inst.name == "Hawkeye" and inst.buff == 0 and turn > 1:
                played = isinstance(c, dict) and c.get("played_turn")
                if played == turn - 1 or not played:
                    inst.turn_played = turn - 1
                    inst.pending = 1
                    if not played:
                        notes.append(f"Assumed the Hawkeye at {LANE_NAMES[i]} was played last turn.")

    # The opponent's recognised cards: their Ongoing effects become rules.
    from .opponent import build, describe, known_deck_note
    g.ofx = build(s.get("opp_named"), g.lanes)
    if g.ofx is not None:
        for line in (describe(g.ofx), known_deck_note(g.ofx)):
            if line:
                notes.append(line)

    # Line the model up with what the screen shows. Anything it can't explain
    # (opponent effects, unknown locations) becomes a fixed offset. A few
    # passes because location-wide bonuses depend on the totals.
    # A total 50 or more below what the cards and the location add up to is a misread
    # (a digit lost: Mojoworld's "112" read as "11" would otherwise cancel its +100), not
    # an unknown effect: the cards stand. (A total far above them is believed: an effect
    # the model doesn't know can add a lot.)
    shown_mine = s.get("my_power")
    ignored = set()
    for _ in range(3):
        mine, theirs = powers(g)
        for i, lane in enumerate(g.lanes):
            if opp_power[i] is not None:
                if opp_power[i] <= theirs[i] - 50:
                    ignored.add(("their", i))
                else:
                    lane.opp_offset += opp_power[i] - theirs[i]
            if shown_mine is not None and shown_mine[i] is not None:
                if shown_mine[i] <= mine[i] - 50:
                    ignored.add(("your", i))
                    continue
                _, mult = _my_sum_and_mult(g, i)
                lane.my_offset += round((shown_mine[i] - mine[i]) / (mult or 1))
    for who, i in sorted(ignored):
        notes.append(f"{who.capitalize()} total at {LANE_NAMES[i]} on screen is far from what the cards "
                     "and the location add up to; went by the cards.")

    # Their cards kept face down (Lemuria's turn, Dark Dimension) aren't in the totals on
    # screen yet, so they're added after lining up with them: cards about to be revealed,
    # each guessed from the Energy they had (3 face-down cards on turn 4 were played with
    # 3 Energy: about 2 Power each).
    # Your own face-down cards (Lemuria): where you played them, at their own Power.
    for i, names in enumerate(s.get("my_face_down") or []):
        for nm in names:
            if len(g.lanes[i].mine) < g.lanes[i].capacity:
                g.lanes[i].mine.append(CardInst(nm, turn_played=max(0, turn - 1)))
                notes.append(f"Your face-down {nm} counted at {LANE_NAMES[i]}.")
    down = s.get("opp_face_down") or [0, 0, 0]
    n = sum(down)
    if n:
        each = max(2, round(1.3 * min(max(turn - 1, 1), 6) / n))
        for i, k in enumerate(down):
            g.lanes[i].opp_cards.extend([each] * k)
        where = ", ".join(f"{k} at {LANE_NAMES[i]}" for i, k in enumerate(down) if k)
        notes.append(f"Their face-down cards ({where}) counted as about {each} Power each.")
    return g
