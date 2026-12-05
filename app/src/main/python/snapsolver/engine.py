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
    __slots__ = ("name", "d", "buff", "revealed", "turn_played", "pending", "silenced")

    def __init__(self, name, buff=0, revealed=True, d=None, turn_played=0, pending=0, silenced=False):
        self.name = name
        self.d = d or get_card(name)
        self.buff = buff
        self.revealed = revealed
        self.turn_played = turn_played
        self.pending = pending
        self.silenced = silenced   # its abilities were removed (Enchantress)

    @property
    def cost(self):
        return self.d.cost

    def copy(self):
        return CardInst(self.name, self.buff, self.revealed, self.d, self.turn_played, self.pending,
                        self.silenced)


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
    return any(c.revealed and not c.silenced and flag in c.d.flags for c in lane.mine)


def destroy(g, li, inst):
    """Destroy one of your cards (unless something protects it). Returns True if it went."""
    lane = g.lanes[li]
    if inst not in lane.mine or "indestructible" in inst.d.flags or _flagged(lane, "armor"):
        return False
    if getattr(lane.ld, "no_destroy", False):
        return False
    lane.mine.remove(inst)
    g.destroyed = getattr(g, "destroyed", 0) + 1
    if inst.d.on_destroy and not inst.silenced:
        inst.d.on_destroy(g, li, inst)
    # Angel flies out of your hand or deck to replace a destroyed ally
    for pile in (g.hand, g.deck):
        angel = next((n for n in pile if "angel" in get_card(n).flags), None)
        if angel and len(lane.mine) < lane.capacity:
            pile.remove(angel)
            add_card(g, li, angel)
            break
    return True


def discard(g, name):
    if name not in g.hand:
        return False
    g.hand.remove(name)
    g.discards = getattr(g, "discards", 0) + 1
    d = get_card(name)
    if d.on_discard:
        d.on_discard(g, name)
    return True


def move(g, inst, src, dst):
    """Move one of your cards between locations, if there's room and nothing forbids it."""
    if src == dst or not 0 <= dst < 3 or inst not in g.lanes[src].mine:
        return False
    if "immovable" in inst.d.flags or len(g.lanes[dst].mine) >= g.lanes[dst].capacity:
        return False
    if _flagged(g.lanes[src], "lockdown") or _flagged(g.lanes[dst], "lockdown"):
        return False
    g.lanes[src].mine.remove(inst)
    g.lanes[dst].mine.append(inst)
    if inst.d.on_move and not inst.silenced:
        inst.d.on_move(g, src, dst, inst)
    for c in list(g.lanes[dst].mine):
        if c is not inst and c.revealed and not c.silenced and c.d.on_card_moved_here:
            c.d.on_card_moved_here(g, dst, c, inst)
    return True


def add_card(g, li, name, power=None):
    """Put a created card (Rock, DoomBot, ...) on your side of a location, if there's room."""
    lane = g.lanes[li]
    if len(lane.mine) >= lane.capacity:
        return None
    inst = CardInst(name, turn_played=g.turn)
    if power is not None:
        inst.buff = power - inst.d.power
    lane.mine.append(inst)
    return inst


def add_to_hand(g, name):
    if len(g.hand) < HAND_LIMIT:
        g.hand.append(name)


def restat(name, dcost=0, dpower=0, cost=None):
    """Name of this card with changed stats (cards in hand and deck are kept as names)."""
    d = get_card(name)
    return with_stats(base_name(name), d.cost + dcost if cost is None else cost, d.power + dpower)


def card_power_raw(g, li, inst, srcs=None):
    """A card's power from itself, Ongoing cards and its location (no location-wide bonuses)."""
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
    return mine, theirs


def result(g):
    """1 = win, 0.5 = draw, 0 = loss, by Snap's rules (2 of 3 locations, then total power)."""
    mine, theirs = powers(g)
    won = lost = 0
    for li, (m, t) in enumerate(zip(mine, theirs)):
        if g.lanes[li].ld.reverse_win:
            m, t = t, m
        won += m > t
        lost += t > m
    if won != lost:
        return 1.0 if won > lost else 0.0
    sm, st = sum(mine), sum(theirs)
    if sm != st:
        return 1.0 if sm > st else 0.0
    return 0.5


def _p2of3(p):
    a, b, c = p
    return a * b + a * c + b * c - 2 * a * b * c


def static_score(g, spread):
    """Quick estimate of P(win 2 of 3) from current margins; used to prune and for future turns."""
    mine, theirs = powers(g)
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
    if getattr(g, "cost_up_turn", None) == g.turn:  # Sandman
        c = min(6, c + 1) if c < 6 else c
    return max(0, c)


def closed_lane(g, li):
    """No one can play here now (Professor X, a flooded location)."""
    flooded = getattr(g, "flooded", None)
    if flooded and li in flooded and g.turn > flooded[li]:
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
    for k in range(1, n + 1):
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
    return expanded or [()]


def describe_play(play):
    if not play:
        return "Pass (play nothing)"
    parts = [f"{base_name(nm)} → {LANE_NAMES[li]}" for nm, li in play]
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
        if getattr(g, "cost_up_turn", None) == g.turn or getattr(g, "opp_cost_up_turn", None) == g.turn:
            E = max(0, E - 1)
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
    for n in [n for n in d[:4] if "turn2_draw" in get_card(n).flags]:  # Domino: drawn on turn 2
        d.remove(n)
        d.insert(4, n)
    g = Game(turn=1, energy=1, lanes=[Lane() for _ in range(3)], hand=d[:4], deck=d[4:])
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


def play_turn(g, play, opp_rng, model):
    placed = []
    for nm, li in play:
        g.energy -= cost_here(g, li, nm)
        g.hand.remove(nm)
        inst = CardInst(nm, revealed=False, turn_played=g.turn)
        g.lanes[li].mine.append(inst)
        nb = getattr(g, "next_bonus", None)          # Forge: "the next card you play"
        if nb and g.turn > nb[1]:
            inst.buff += nb[0]
            g.next_bonus = None
        fist = getattr(g, "iron_fist", None)         # Iron Fist: next card moves left
        if fist is not None and g.turn > fist:
            g.iron_fist = None
            if li > 0 and move(g, inst, li, li - 1):
                li -= 1
        placed.append((li, inst))

    adds = model.sample(g, opp_rng) if model else []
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

    def opp_reveal():
        for li, pw in adds:
            if pw >= 0:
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
        blocked = ld.reveal_disabled or _flagged(g.lanes[li], "blocks_reveals")
        if inst.d.on_reveal and not blocked:
            for _ in range(2 if ld.reveal_repeat else 1):
                if inst in g.lanes[li].mine:
                    inst.d.on_reveal(g, li, inst)
    if i_first:
        opp_reveal()

    for li, lane in enumerate(g.lanes):
        for c in list(lane.mine):
            if c.revealed and c.d.after_turn and not c.silenced:
                c.d.after_turn(g, li, c, played_here[li])
    for li, lane in enumerate(g.lanes):
        if lane.ld.end_of_turn:
            lane.ld.end_of_turn(g, li)
    for nm in list(g.hand):  # Black Cat leaves your hand at the end of each turn
        if "discard_eot" in get_card(nm).flags:
            discard(g, nm)
    g.last_played = len(placed)


def start_turn(g, deck_rng):
    g.turn += 1
    if g.turn == 2:  # Domino: always drawn on turn 2
        for n in [n for n in g.deck if "turn2_draw" in get_card(n).flags]:
            g.deck.remove(n)
            g.deck.append(n)
    if g.deck and len(g.hand) < HAND_LIMIT:
        g.hand.append(g.deck.pop())
    g.energy = g.turn + sum(ln.ld.energy_bonus + (ln.ld.energy_on_turn or {}).get(g.turn, 0)
                            for ln in g.lanes)


def greedy_play(g):
    """Fast stand-in for your own future turns inside a simulation."""
    hand = g.hand
    n = len(hand)
    # What each card adds. For Ongoing cards (Iron Man, Ka-Zar...) that depends on
    # the board, so measure it at the best location; otherwise use its Power.
    worth = []
    for nm in hand:
        d = get_card(nm)
        if d.has_ongoing:
            base = sum(powers(g)[0])
            gain = None
            for li in range(3):
                if not can_play_here(g, li, nm):
                    continue
                inst = CardInst(nm)
                g.lanes[li].mine.append(inst)
                after = sum(powers(g)[0])
                g.lanes[li].mine.pop()
                gain = after - base if gain is None else max(gain, after - base)
            worth.append(d.power if gain is None else gain)
        else:
            worth.append(d.power)
    best, best_val = (), -1.0
    for mask in range(1, 1 << n):
        cost = power = 0
        for i in range(n):
            if mask >> i & 1:
                cost += get_card(hand[i]).cost
                power += worth[i]
        if cost <= g.energy:
            val = power + 0.6 * cost
            if val > best_val:
                best_val, best = val, tuple(hand[i] for i in range(n) if mask >> i & 1)
    if not best:
        return ()

    spread = 2.5 + 0.5 * remaining_opp_energy(g)
    play = []
    used = [0, 0, 0]
    energy = g.energy
    for nm in sorted(best, key=lambda x: -get_card(x).power):
        best_li, best_s = None, -1e9
        for li in range(3):
            if not can_play_here(g, li, nm, used[li]) or cost_here(g, li, nm) > energy:
                continue
            inst = CardInst(nm)
            g.lanes[li].mine.append(inst)
            s = static_score(g, spread)
            g.lanes[li].mine.pop()
            if s > best_s:
                best_li, best_s = li, s
        if best_li is not None:
            g.lanes[best_li].mine.append(CardInst(nm))
            used[best_li] += 1
            energy -= cost_here(g, best_li, nm)
            play.append((nm, best_li))
    for nm, li in reversed(play):
        g.lanes[li].mine.pop()
    return tuple(play)


def rollout(g0, play, seed, model):
    g = g0.copy()
    deck_rng = random.Random(seed)
    opp_rng = random.Random(seed + 7_919_000)
    deck_rng.shuffle(g.deck)
    g.rng = deck_rng  # for abilities with a random target
    play_turn(g, play, opp_rng, model)
    while g.turn < g.last_turn:
        start_turn(g, deck_rng)
        play_turn(g, greedy_play(g), opp_rng, model)
    return result(g)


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

    def short(self):
        """Fits in a phone notification."""
        p = round(100 * self.best.score)
        play = "\n".join(f"{base_name(nm)} → {LANE_NAMES[li]}" for nm, li in self.best.play) or "Pass"
        if self.cubes == "RETREAT":
            return f"RETREAT · win ~{p}%\nIf you stay:\n{play}"
        return f"{play}\nWin ~{p}% · {self.cubes}"

    def long(self, top=4):
        lines = [f"Best: {describe_play(self.best.play)}",
                 f"Win chance ~{round(100 * self.best.score)}%",
                 f"Cubes: {self.cubes} ({self.cube_reason})"]
        if len(self.ranked) > 1:
            lines.append("Other options:")
            for o in self.ranked[1:top]:
                lines.append(f"  {describe_play(o.play)}: ~{round(100 * o.score)}%")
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


def cube_advice(g, opt):
    """Compare the cube value of playing on, snapping and retreating.

    Retreating now loses the current stake; playing to the end doubles it, and a
    pending opponent snap doubles it again. The win chance is only an estimate
    (the opponent's hand is unknown), so it's pulled toward a coin flip first,
    and retreating is only suggested late (turn 5 on) or after the opponent snaps,
    when there's least left that could turn the game around.
    """
    shrink = 0.75
    pw = 0.5 + shrink * (opt.p_win - 0.5)
    pl = 0.5 + shrink * ((1.0 - opt.p_win - opt.p_draw) - 0.5)
    score = 0.5 + shrink * (opt.score - 0.5)
    stake = g.stake
    final = stake * 2 * (2 if g.opp_snapped else 1)
    ev_stay = (pw - pl) * final
    ev_retreat = -stake
    late = g.turn >= g.last_turn - 1 or g.opp_snapped
    if late and score < 0.25 and ev_retreat > ev_stay + 0.05 * stake:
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
    plays = legal_plays(g)
    if len(plays) > prefilter:
        spread = 2.5 + 0.5 * remaining_opp_energy(g)
        scored = []
        for p in plays:
            gc = g.copy()
            play_turn(gc, p, None, None)
            scored.append((static_score(gc, spread), p))
        scored.sort(key=lambda x: -x[0])
        plays = [p for _, p in scored[:prefilter]]

    options = [Option(p) for p in plays]
    for o in options:
        _run(g, o, model, 0, quick)
    options.sort(key=lambda o: -o.score)

    # The best few get more games, in rounds; a play that's clearly behind the
    # leader stops early, so obvious decisions finish fast.
    finalists = options[:keep]
    dropped = []
    done = quick
    while done < deep and len(finalists) > 1:
        if time_limit and time.time() - t0 > time_limit:
            break
        step = min(100, deep - done)
        for o in finalists:
            _run(g, o, model, done, done + step)
        done += step
        finalists.sort(key=lambda o: -o.score)
        lead = finalists[0]
        se = math.sqrt(max(lead.score * (1 - lead.score), 0.04) / lead.n)
        keep_now = [lead] + [o for o in finalists[1:] if lead.score - o.score <= 3.5 * se]
        dropped += [o for o in finalists if o not in keep_now]
        finalists = keep_now
    if len(finalists) == 1 and finalists[0].n < min(deep, 200):
        _run(g, finalists[0], model, finalists[0].n, min(deep, 200))
    finalists.sort(key=lambda o: (-o.score, -o.n))
    dropped.sort(key=lambda o: -o.score)
    ranked = finalists + dropped + options[keep:]
    best = ranked[0]
    cubes, why = cube_advice(g, best)
    return Advice(best, ranked, cubes, why, notes, time.time() - t0)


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
            inst = CardInst(nm, turn_played=(c.get("played_turn") or 0) if isinstance(c, dict) else 0)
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

    # Line the model up with what the screen shows. Anything it can't explain
    # (opponent effects, unknown locations) becomes a fixed offset. A few
    # passes because location-wide bonuses depend on the totals.
    shown_mine = s.get("my_power")
    for _ in range(3):
        mine, theirs = powers(g)
        for i, lane in enumerate(g.lanes):
            if opp_power[i] is not None:
                lane.opp_offset += opp_power[i] - theirs[i]
            if shown_mine is not None and shown_mine[i] is not None:
                _, mult = _my_sum_and_mult(g, i)
                lane.my_offset += round((shown_mine[i] - mine[i]) / (mult or 1))
    return g
