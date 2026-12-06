"""Abilities written card by card, for cards whose text is too specific for the
general patterns in abilities.py (mostly Series 3-5).

Each entry gives the hooks for one card. `approx` says how the ability was
simplified; the opponent is only known as card powers, so anything that looks
at their hand, deck or card text is estimated.
"""
from statistics import mean

from . import engine as E
from .cards import CARDS, card, get_card, base_name

EXTRA: dict = {}


def reg(name, approx="", **hooks):
    if approx:
        hooks["approx"] = approx
    EXTRA[name] = hooks


NO_EFFECT = "its ability doesn't change Power, so it's played as a plain card"

# Cards that use other cards' abilities can chain into each other (two Prodigies,
# two Jocastas...). Stop after a few levels.
_DEPTH = [0]


def guarded(fn, default=None):
    def wrapper(*a):
        if _DEPTH[0] >= 3:
            return default
        _DEPTH[0] += 1
        try:
            return fn(*a)
        finally:
            _DEPTH[0] -= 1
    wrapper.__name__ = fn.__name__
    return wrapper



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_AVG = {}


def avg_power(cost):
    if not _AVG:
        from . import carddb
        by = {}
        for n in carddb.card_names(released_only=True):
            r = carddb.card(n)
            if r.get("source") in (None, "", "None"):
                continue
            by.setdefault(min(max(r["cost"], 0), 6), []).append(r["power"])
        for c, ps in by.items():
            _AVG[c] = round(mean(ps))
    return _AVG.get(min(max(cost, 0), 6), cost + 2)


def token(cost):
    """A random card of this cost, with average Power."""
    name = f"Random {cost}-Cost card"
    if name not in CARDS:
        card(name, cost, avg_power(cost), "(a random card)", verified=True, flags=frozenset({"created"}))
    return name


def plain(name, cost, power):
    if name not in CARDS:
        from . import carddb
        if carddb.card(name) is None:
            card(name, cost, power, "(created card)", verified=True, flags=frozenset({"created"}))
    return name


def is_created(name):
    d = get_card(name)
    if "created" in d.flags:
        return True
    from . import carddb
    r = carddb.card(base_name(name))
    return r is not None and r.get("source") in (None, "", "None")


def rng(g):
    return E.rng_of(g)


def raw(g, li, c):
    return E.card_power_raw(g, li, c)


def here(g, li, inst):
    return [c for c in g.lanes[li].mine if c is not inst and c.revealed]


def allies(g, inst=None):
    return [(j, c) for j, ln in enumerate(g.lanes) for c in ln.mine if c is not inst and c.revealed]


def where(g, inst):
    return next((j for j, ln in enumerate(g.lanes) if inst in ln.mine), None)


def prev_played(g, inst):
    """The card you played just before this one."""
    best = (None, None)
    for j, ln in enumerate(g.lanes):
        for c in ln.mine:
            if 0 < c.order < inst.order and (best[1] is None or c.order > best[1].order):
                best = (j, c)
    return best


def winning(g, li):
    m, t = E.powers(g)
    return m[li] > t[li]


def losing(g, li):
    m, t = E.powers(g)
    return m[li] < t[li]


def open_lanes(g, exclude=()):
    return [j for j in range(3) if j not in exclude and len(g.lanes[j].mine) < g.lanes[j].capacity
            and j not in getattr(g, "dead", ())]


def hand_buff(g, idx, dcost=0, dpower=0):
    g.hand[idx] = E.restat(g.hand[idx], dcost=dcost, dpower=dpower)


def front_row(lane_list):
    return lane_list[:2]


def is_char(name):
    return "created" not in get_card(name).flags or name.startswith("Random")


def horde(g, n):
    """Horde +N: your Zombie Horde gets +N, or one appears at a random location."""
    for ln in g.lanes:
        for c in ln.mine:
            if base_name(c.name) == "Zombie Horde":
                c.buff += n
                return c
    spots = open_lanes(g)
    if spots:
        return E.add_card(g, rng(g).choice(spots), "Zombie Horde", n)
    return None


def horde_power(g):
    for j, ln in enumerate(g.lanes):
        for c in ln.mine:
            if base_name(c.name) == "Zombie Horde":
                return raw(g, j, c)
    return 0


def copy_text(inst, other, reveal=False):
    """Give `inst` the abilities of card definition `other` (Mystique, Iron Lad...)."""
    from dataclasses import replace
    alias = f"{inst.d.name} {{{other.name}}}"
    if alias not in CARDS:
        CARDS[alias] = replace(inst.d, name=alias, flags=inst.d.flags | other.flags,
                               ongoing_card=other.ongoing_card,
                               ongoing_lane=other.ongoing_lane, ongoing_opp=other.ongoing_opp,
                               lane_mult=other.lane_mult, after_turn=other.after_turn or inst.d.after_turn,
                               on_reveal=None)
    inst.d = CARDS[alias]


def biggest_enemy(g, li, below=None):
    opp = g.lanes[li].opp_cards
    idxs = [i for i, p in enumerate(opp) if below is None or p < below]
    return max(idxs, key=lambda i: opp[i]) if idxs else None


def smallest_enemy(g, li):
    opp = g.lanes[li].opp_cards
    return min(range(len(opp)), key=lambda i: opp[i]) if opp else None


def opp_this_turn(g, li):
    """Powers the opponent plays at a location this turn (revealed or not)."""
    return [pw for j, pw in (getattr(g, "_adds", None) or []) if j == li and pw >= 0]


def add_from(g, li, pile, pred, power_bonus=0):
    """Take the first card matching pred from a list of names and put it on the board."""
    for n in pile:
        if pred(n):
            pile.remove(n)
            c = E.add_card(g, li, n, created=False)
            if c is not None:
                c.buff += power_bonus
            return c
    return None


# ---------------------------------------------------------------------------
# Series 1-2 leftovers
# ---------------------------------------------------------------------------

reg("Korg", "the Rock in their deck is treated as a slightly weaker card for them later",
    on_reveal=lambda g, li, i: E.opp_future(g, 0, 0, 1))
reg("Yondu", "banishing their cheapest card is treated as a slightly weaker card for them later",
    on_reveal=lambda g, li, i: E.opp_future(g, 0, 1))
reg("Leech", "their late, expensive cards are treated as a bit weaker",
    on_reveal=lambda g, li, i: E.opp_future(g, 0, 2, 2))
reg("Morph", "becomes an average 4-Cost card (their hand is unknown)",
    on_reveal=lambda g, li, i: setattr(i, "buff", i.buff + avg_power(4)))
reg("Scarlet Witch", "the new location is unknown, so this is a plain card")
reg("Uatu the Watcher", NO_EFFECT)
reg("Cloak", NO_EFFECT)


# ---------------------------------------------------------------------------
# Series 3
# ---------------------------------------------------------------------------

@guarded
def _absorbing(g, li, inst):
    j, p = prev_played(g, inst)
    if p is not None and p.d.on_reveal and p is not inst:
        p.d.on_reveal(g, li, inst)


reg("Absorbing Man", on_reveal=_absorbing)


def _aero(g, li, inst):
    for j in sorted(range(3), key=lambda k: -g.lanes[k].opp_played_this_turn):
        if j != li and g.lanes[j].opp_cards:
            E.opp_move(g, j, len(g.lanes[j].opp_cards) - 1, li)
            return


reg("Aero", "moves their most recent card elsewhere to here", on_reveal=_aero)
reg("Agatha Harkness", "starts in your hand; her control of your even turns isn't modelled",
    flags=frozenset({"opening_hand"}))
reg("Agent Coulson", "adds average 4- and 5-Cost cards",
    on_reveal=lambda g, li, i: (E.add_to_hand(g, token(4)), E.add_to_hand(g, token(5))))


def _zola(g, li, inst):
    others = here(g, li, inst)
    if not others:
        return
    t = max(others, key=lambda c: raw(g, li, c))
    pw = raw(g, li, t)
    if E.destroy(g, li, t):
        for j in range(3):
            if j != li:
                E.add_card(g, j, t.name, pw)


reg("Arnim Zola", on_reveal=_zola)


def _attuma(g, li, inst, n):
    me = raw(g, li, inst)
    weaker = [c for c in here(g, li, inst) if raw(g, li, c) < me]
    if weaker:
        E.destroy(g, li, rng(g).choice(weaker))


reg("Attuma", after_turn=_attuma)
reg("Baron Mordo", "their top card being stuck at 6 Cost is treated as a weaker card for them",
    on_reveal=lambda g, li, i: E.opp_future(g, 2))
reg("Bast", on_reveal=lambda g, li, i: setattr(g, "hand", [E.restat(n, power=3) for n in g.hand]))


def _beast(g, li, inst):
    for c in here(g, li, inst):
        g.lanes[li].mine.remove(c)
        E.add_to_hand(g, E.restat(base_name(c.name), dcost=-1))


reg("Beast", "returned cards stay 1 cheaper", on_reveal=_beast)
reg("Black Bolt", "discarding their cheapest card is treated as a weaker card for them",
    on_reveal=lambda g, li, i: E.opp_future(g, 1))
reg("Black Widow", "Widow's Bite is treated as making their next cards weaker",
    activate=lambda g, li, i: E.opp_future(g, 1, 1))


def _capmarvel(g, li, inst):
    if E.result(g) > 0:
        return
    for j in range(3):
        if j != li and E.move(g, inst, li, j):
            if E.result(g) > 0:
                return
            E.move(g, inst, j, li)
            g.moves -= 2


reg("Captain Marvel", end_of_game=_capmarvel)


def _cerebro(g, sli, src, tli, tgt):
    if tgt is src:
        return 0
    top = max((c.d.power + c.buff for _, c in allies(g, src)), default=None)
    return 3 if top is not None and tgt.d.power + tgt.buff == top else 0


reg("Cerebro", ongoing_card=_cerebro)
reg("Crossbones", can_play=lambda g, li: (lambda m, t: m[li] > t[li])(*E.powers(g)))


def _draw(g, n=1):
    for _ in range(n):
        if g.deck and len(g.hand) < E.HAND_LIMIT:
            g.hand.append(g.deck.pop())


reg("Crystal", "their extra card is treated as a slightly stronger card for them",
    on_reveal=lambda g, li, i: (_draw(g), E.opp_future(g, -1)))
reg("Dagger", on_move=lambda g, s, d, i: setattr(i, "buff", i.buff + 2 * len(g.lanes[d].opp_cards)))
reg("Daredevil", NO_EFFECT)
reg("Dazzler", ongoing_card=lambda g, sli, src, tli, tgt:
    2 * sum(1 for ln in g.lanes if len(ln.mine) >= ln.capacity) if tgt is src else 0)
reg("Deadpool", on_destroy=lambda g, li, i: E.add_to_hand(
    g, E.restat(base_name(i.name), power=2 * (i.d.power + i.buff))))
reg("Death", cost_fn=lambda g, n: -(getattr(g, "destroyed", 0) + getattr(g, "opp_destroyed", 0)))
reg("Debrii", on_reveal=lambda g, li, i: [E.add_card(g, j, "Rock") for j in range(3) if j != li])
reg("Destroyer", on_reveal=lambda g, li, i: [E.destroy(g, j, c) for j in range(3) if j != li
                                               for c in list(g.lanes[j].mine) if c.revealed])
reg("Doctor Octopus", "pulls an average 2-Power card onto their side",
    on_reveal=lambda g, li, i: E.opp_add(g, li, 2))


def _dracula(g, li, inst):
    if g.hand:
        n = rng(g).choice(g.hand)
        inst.buff += get_card(n).power
        E.discard(g, n)


reg("Dracula", end_of_game=_dracula)
reg("Echo", "their Ongoing cards are unknown, so this is a plain card")


def _electro(g, li, inst):
    g.max_bonus = getattr(g, "max_bonus", 0) + 1


reg("Electro", on_reveal=_electro, flags=frozenset({"one_card"}))


def _falcon(g, li, inst):
    for j, c in allies(g, inst):
        if c.cost == 1:
            g.lanes[j].mine.remove(c)
            E.add_to_hand(g, base_name(c.name))


reg("Falcon", on_reveal=_falcon)


def _gambit(g, li, inst):
    if not g.hand:
        return
    E.discard(g, rng(g).choice(g.hand))
    targets = [(j, k) for j in range(3) for k in range(len(g.lanes[j].opp_cards))]
    if targets:
        j, k = rng(g).choice(targets)
        E.opp_destroy(g, j, k)


reg("Gambit", on_reveal=_gambit)
reg("Ghost", on_reveal=lambda g, li, i: [setattr(c, "silenced", True) for c in here(g, li, i)
                                          if "End of Turn" in c.d.text])


def _ghost_rider(g, li, inst):
    pile = list(getattr(g, "discarded", ()))
    if pile:
        n = pile[-1]
        if E.add_card(g, li, n, created=False):
            pile.remove(n)
            g.discarded = tuple(pile)


reg("Ghost Rider", on_reveal=_ghost_rider)


def _ghost_spider(g, li, inst):
    j, p = prev_played(g, inst)
    if p is not None and j != li:
        E.move(g, p, j, li)


reg("Ghost-Spider", on_reveal=_ghost_spider)
reg("Giganto", can_play=lambda g, li: li == 0)
reg("Goose", "only your own expensive plays are blocked here", flags=frozenset({"goose"}))


def _havok(g, li, inst, n):
    inst.buff += 3
    g.max_bonus = getattr(g, "max_bonus", 0) - 1


reg("Havok", after_turn=_havok)


def _hela(g, li, inst):
    pile = list(getattr(g, "discarded", ()))
    seen = set()
    for n in list(pile):
        c = get_card(n).cost
        if c in seen:
            continue
        spots = open_lanes(g)
        if not spots:
            break
        seen.add(c)
        pile.remove(n)
        E.add_card(g, rng(g).choice(spots), n, created=False)
    g.discarded = tuple(pile)


reg("Hela", on_reveal=_hela)


def _helicarrier(g, name):
    while len(g.hand) < E.HAND_LIMIT:
        g.hand.append(token(rng(g).randint(1, 6)))


reg("Helicarrier", "fills your hand with average cards", on_discard=_helicarrier)
reg("Hellcow", activate=lambda g, li, i: g.hand and E.discard(g, rng(g).choice(g.hand)))
reg("Hercules", NO_EFFECT)
reg("Howard the Duck", NO_EFFECT)
reg("Human Torch", on_move=lambda g, s, d, i: setattr(i, "buff", i.buff + i.d.power + i.buff))
reg("Invisible Woman", NO_EFFECT)


def _jane(g, li, inst):
    for n in [n for n in g.deck if get_card(n).cost == 0]:
        if len(g.hand) < E.HAND_LIMIT:
            g.deck.remove(n)
            g.hand.append(n)


reg("Jane Foster Mighty Thor", on_reveal=_jane)
reg("Jean Grey", NO_EFFECT)


def _juggernaut(g, li, inst):
    adds = getattr(g, "_adds", None)
    others = [j for j in range(3) if j != li]
    if adds:
        for k, (j, pw) in enumerate(adds):
            if j == li and pw >= 0:
                adds[k] = (rng(g).choice(others), pw)
    lane = g.lanes[li]
    for _ in range(lane.opp_played_this_turn):
        if lane.opp_cards:
            E.opp_move(g, li, len(lane.opp_cards) - 1, rng(g).choice(others))


reg("Juggernaut", on_reveal=_juggernaut)
reg("Kingpin", flags=frozenset({"kingpin"}))


def _kitty(g, li, inst):
    g.lanes[li].mine.remove(inst)
    E.add_to_hand(g, E.restat(base_name(inst.name), power=inst.d.power + inst.buff + 1))


reg("Kitty Pryde", start_of_turn=_kitty)
reg("Knull", ongoing_card=lambda g, sli, src, tli, tgt:
    getattr(g, "destroyed_power", 0) + getattr(g, "opp_destroyed_power", 0) if tgt is src else 0)


def _leader(g, li, inst):
    best = None
    for j, pw in (getattr(g, "_adds", None) or []):
        if pw >= 0 and (best is None or pw > best[1]):
            best = (j, pw)
    if best:
        E.add_card(g, best[0], plain("Copied card", 4, 0), best[1])


reg("Leader", "copies their strongest card played this turn by Power only", on_reveal=_leader)
reg("Lockjaw", "the swap with your deck isn't modelled")
reg("Luke Cage", NO_EFFECT)
reg("M.O.D.O.K.", on_reveal=lambda g, li, i: [E.discard(g, n) for n in list(g.hand)])


def _magik(g, li, inst):
    if g.turn <= 5:
        from .locations import get_location
        lane = g.lanes[li]
        lane.loc, lane.ld = "Limbo", get_location("Limbo")
        g.last_turn = max(g.last_turn, 7)


reg("Magik", on_reveal=_magik)


def _magneto(g, li, inst):
    for j in range(3):
        if j == li:
            continue
        for k in sorted(range(len(g.lanes[j].opp_cards)), reverse=True):
            if 3 <= g.lanes[j].opp_cards[k] <= 7:
                E.opp_move(g, j, k, li)


reg("Magneto", "their 3- and 4-Cost cards are guessed from Power (3 to 7)", on_reveal=_magneto)
reg("Maria Hill", "adds an average 2-Cost card", on_reveal=lambda g, li, i: E.add_to_hand(g, token(2)))
reg("Master Mold", "their Sentinels are treated as weaker cards for them",
    on_reveal=lambda g, li, i: E.opp_future(g, 1, 1))
reg("Maximus", "their 2 extra cards are treated as slightly stronger cards for them",
    on_reveal=lambda g, li, i: E.opp_future(g, -1, -1))
reg("Miles Morales Spider-Man",
    cost_fn=lambda g, n: (1 - get_card(n).cost) if getattr(g, "last_move_turn", -9) == g.turn - 1 else 0)
reg("Mirage", "copies an average 2-Cost card",
    on_reveal=lambda g, li, i: E.add_to_hand(g, E.restat(token(2), dpower=2)))


def _negative(g, li, inst):
    g.deck = [E.restat(n, cost=max(0, get_card(n).power), power=get_card(n).cost) for n in g.deck]


reg("Mister Negative", on_reveal=_negative)
reg("Mobius M. Mobius", NO_EFFECT)


def _moon_knight(g, li, inst):
    even = [n for n in g.hand if get_card(n).cost % 2 == 0]
    if even:
        E.discard(g, rng(g).choice(even))
    E.opp_future(g, 1)


reg("Moon Knight", "their discard is treated as a weaker card for them", on_reveal=_moon_knight)


def _mysterio(g, li, inst):
    spots = open_lanes(g, exclude=(li,))
    if spots:
        E.add_card(g, rng(g).choice(spots), "Illusion")


reg("Mysterio", "the Activate swap isn't used", on_reveal=_mysterio)


@guarded
def _mystique(g, li, inst):
    j, p = prev_played(g, inst)
    if p is not None and p.d.has_ongoing:
        copy_text(inst, p.d)


reg("Mystique", on_reveal=_mystique)
reg("Nick Fury", "adds average 6-Cost cards",
    on_reveal=lambda g, li, i: [E.add_to_hand(g, token(6)) for _ in range(3)])
reg("Nimrod", on_destroy=lambda g, li, i: [E.add_card(g, j, "Nimrod") for j in range(3) if j != li])


def _omega_red(g, sli, src, tli):
    if tli == sli:
        return 0
    ln = g.lanes[sli]
    mine = sum(c.d.power + c.buff for c in ln.mine if c.revealed)
    return 3 if mine > sum(ln.opp_cards) else 0


reg("Omega Red", ongoing_lane=_omega_red)


def _polaris(g, li, inst):
    best = None
    for j in range(3):
        if j == li:
            continue
        for k, pw in enumerate(g.lanes[j].opp_cards):
            if pw <= 3 and (best is None or pw < best[2]):
                best = (j, k, pw)
    if best:
        E.opp_move(g, best[0], best[1], li)


reg("Polaris", "their 1- and 2-Cost cards are guessed from Power (3 or less)", on_reveal=_polaris)
reg("Psylocke", on_reveal=lambda g, li, i: E.energy_next(g, 1))


def _quake(g, li, inst):
    a, b = [j for j in range(3) if j != li]
    g.lanes[a], g.lanes[b] = g.lanes[b], g.lanes[a]


reg("Quake", on_reveal=_quake)
reg("Quinjet", hand_cost=lambda g, src, n: -1 if is_created(n) and get_card(n).cost > 1 else 0)
reg("Rockslide", "the Rocks in their deck are treated as weaker cards for them later",
    on_reveal=lambda g, li, i: E.opp_future(g, 0, 1, 1))
reg("Rogue", "their Ongoing cards are unknown, so this is a plain card")
reg("Ronan the Accuser", "their hand size is estimated",
    ongoing_card=lambda g, sli, src, tli, tgt: 2 * E.opp_hand_size(g) if tgt is src else 0)


def _sauron(g, li, inst):
    from dataclasses import replace
    out = []
    for n in g.deck:
        d = get_card(n)
        if d.has_ongoing:
            alias = f"{n} {{no text}}"
            if alias not in CARDS:
                CARDS[alias] = replace(d, name=alias, ongoing_card=None, ongoing_lane=None,
                                       ongoing_opp=None, lane_mult=None, text="")
            n = alias
        out.append(n)
    g.deck = out


reg("Sauron", on_reveal=_sauron)


def _selene(g, li, inst):
    if g.hand:
        k = min(range(len(g.hand)), key=lambda i: get_card(g.hand[i]).power)
        hand_buff(g, k, dpower=-3)
    E.opp_future(g, 0, 2)


reg("Selene", "the -3 on their hand is treated as a weaker card for them", on_reveal=_selene)
reg("Sentry", can_play=lambda g, li: li != 2,
    on_reveal=lambda g, li, i: E.add_card(g, 2, "The Void"))
reg("Sera", hand_cost=lambda g, src, n: -1 if get_card(n).cost > 1 else 0)
reg("Shadow King", "only your own cards' changes are reset",
    on_reveal=lambda g, li, i: [setattr(c, "buff", 0) for c in g.lanes[li].mine])
reg("Shanna", "adds average 1-Cost cards",
    on_reveal=lambda g, li, i: [E.add_card(g, j, token(1)) for j in range(3)])
reg("She-Hulk", cost_fn=lambda g, n: -getattr(g, "unspent_last", 0))
reg("Shuri", on_reveal=lambda g, li, i: setattr(g, "shuri", (li, g.turn)))


def _samurai(g, li, inst):
    chars = [n for n in g.hand]
    if chars:
        E.discard(g, min(chars, key=lambda n: get_card(n).power))
    E.opp_future(g, 1)


reg("Silver Samurai", "their discard is treated as a weaker card for them", on_reveal=_samurai)
reg("Snowguard", "the auroras are played as plain cards",
    on_reveal=lambda g, li, i: (E.add_to_hand(g, plain("Snowguard Hawk", 3, 3)),
                                E.add_to_hand(g, plain("Snowguard Bear", 3, 4))))
reg("Spider-Ham", "the 'oink' card is treated as a weaker card for them",
    activate=lambda g, li, i: E.opp_future(g, 2))


def _spiderman(g, li, inst):
    best = None
    base = E.static_score(g, 4.0)
    for dst in range(3):
        if dst == li or len(g.lanes[dst].mine) >= g.lanes[dst].capacity:
            continue
        for k in range(len(g.lanes[li].opp_cards)):
            gc = g.copy()
            c = next(c for c in gc.lanes[li].mine if c.order == inst.order)
            if E.move(gc, c, li, dst):
                E.opp_move(gc, li, k, dst)
                s = E.static_score(gc, 4.0)
                if best is None or s > best[0]:
                    best = (s, dst, k)
    if best and best[0] >= base:
        E.move(g, inst, li, best[1])
        E.opp_move(g, li, best[2], best[1])


reg("Spider-Man", on_reveal=_spiderman)
reg("Spider-Man 2099", on_move=lambda g, s, d, i: (lambda k: k is not None and E.opp_afflict(g, d, k, 3))(
    biggest_enemy(g, d)))
reg("Stature", "assumes your opponent hasn't discarded, so it costs 5", flags=frozenset())


def _stegron(g, li, inst):
    if li < 2:
        k = biggest_enemy(g, li)
        if k is not None:
            E.opp_move(g, li, k, li + 1)


reg("Stegron", on_reveal=_stegron)
reg("Super-Skrull", "their Ongoing cards are unknown, so this is a plain card")


def _taskmaster(g, li, inst):
    j, p = prev_played(g, inst)
    if p is not None:
        inst.buff += raw(g, j, p) - inst.d.power - inst.buff


reg("Taskmaster", on_reveal=_taskmaster)


def _shuffle_in(g, name, n=1):
    for _ in range(n):
        g.deck.insert(rng(g).randint(0, len(g.deck)), name)


reg("Thor", on_reveal=lambda g, li, i: _shuffle_in(g, "Mjolnir"))


def _titania(g, li, inst, played_li, played):
    if played_li == li and inst in g.lanes[li].mine and E.opp_add(g, li, raw(g, li, inst)):
        g.lanes[li].mine.remove(inst)


def _titania_eot(g, li, inst, n):
    if g.lanes[li].opp_played_this_turn and inst in g.lanes[li].mine and E.opp_add(g, li, raw(g, li, inst)):
        g.lanes[li].mine.remove(inst)


reg("Titania", "switches to their side when anyone plays a card there; it doesn't come back",
    on_play_other=_titania, after_turn=_titania_eot)


def _ultron(g, li, inst):
    others = [j for j in range(3) if j != li]
    for k in range(4):
        E.add_card(g, others[k % 2], "Drone")


reg("Ultron", on_reveal=_ultron)


def _viper(g, li, inst):
    others = here(g, li, inst)
    if others:
        c = min(others, key=lambda c: raw(g, li, c))
        if E.opp_add(g, li, raw(g, li, c)):
            g.lanes[li].mine.remove(c)


reg("Viper", on_reveal=_viper)
reg("Wave", "only your own costs are capped", on_reveal=lambda g, li, i: setattr(g, "wave", (g.turn, g.turn + 1)))
reg("Wong", flags=frozenset({"wong"}))
reg("Zabu", on_reveal=lambda g, li, i: setattr(
    g, "deck", [E.restat(n, dcost=-1) if get_card(n).cost == 4 else n for n in g.deck]))
reg("Zero", on_reveal=lambda g, li, i: setattr(g, "zero", g.turn))


# ---------------------------------------------------------------------------
# Series 4
# ---------------------------------------------------------------------------

def _agony(g, li, inst, played_li, played):
    if played_li == li and inst in g.lanes[li].mine:
        played.buff += raw(g, li, inst)
        g.lanes[li].mine.remove(inst)


reg("Agony", on_play_other=_agony)


def _replace_from(cost, bonus=0):
    def on_destroy(g, li, inst):
        for pile in (g.hand, g.deck):
            n = next((n for n in pile if get_card(n).cost == cost), None)
            if n:
                pile.remove(n)
                c = E.add_card(g, li, n, created=False)
                if c is not None:
                    c.buff += bonus
                return
    return on_destroy


reg("Air-Walker", on_destroy=_replace_from(4))


def _annihilus(g, li, inst):
    for j, c in allies(g, inst):
        pw = raw(g, j, c)
        if pw < 0:
            if E.opp_add(g, j, pw):
                g.lanes[j].mine.remove(c)
            else:
                E.destroy(g, j, c)


reg("Annihilus", on_reveal=_annihilus)
reg("Askani'son", "creates one average 1-Cost card",
    activate=lambda g, li, i: (lambda s: s and E.add_card(g, rng(g).choice(s), token(1)))(open_lanes(g, (li,))))


@guarded
def _astral(g, li, inst):
    for n in g.hand:
        d = get_card(n)
        if d.on_reveal:
            d.on_reveal(g, li, inst)
            return


reg("Astral Projection", on_reveal=_astral)


def _andy(g, li, inst):
    for j in range(3):
        if j != li:
            cs = [c for c in g.lanes[j].mine if c.revealed]
            if cs:
                rng(g).choice(cs).buff += 2


reg("Awesome Andy", activate=_andy)
reg("Beta Ray Bill", on_reveal=lambda g, li, i: _shuffle_in(g, "Stormbreaker"))


def _blob(g, li, inst):
    gained = 0
    while gained < 13 and g.deck:
        n = g.deck.pop()
        gained += get_card(n).power
    inst.buff += gained


reg("Blob", on_reveal=_blob)


def _cannonball(g, li, inst):
    k = biggest_enemy(g, li)
    if k is None:
        return
    for j in range(3):
        if j != li and E.opp_move(g, li, k, j):
            return
    E.opp_destroy(g, li, k)


reg("Cannonball", on_reveal=_cannonball)


@guarded
def _chameleon(g, li, inst):
    for c in here(g, li, inst):
        if c.turn_played == g.turn and c.order < inst.order:
            if c.d.on_reveal:
                c.d.on_reveal(g, li, inst)
            if c.d.has_ongoing:
                copy_text(inst, c.d)
            return


reg("Chameleon", on_reveal=_chameleon)
reg("Cobra", "their created cards are unknown, so this is a plain card")


def _corvus(g, li, inst):
    if len(g.hand) >= 2:
        for n in rng(g).sample(g.hand, 2):
            E.discard(g, n)
        g.max_bonus = getattr(g, "max_bonus", 0) + 1


reg("Corvus Glaive", on_reveal=_corvus)
reg("Cull Obsidian", can_play=lambda g, li: any(c.cost == 1 for c in g.lanes[li].mine))
reg("Daken", "the Muramasa Shard is played as a plain 1/1 card",
    on_reveal=lambda g, li, i: E.add_to_hand(g, plain("Muramasa Shard", 1, 1)))


def _danger(g, li, inst):
    k = biggest_enemy(g, li, below=raw(g, li, inst))
    if k is not None:
        E.opp_destroy(g, li, k)


reg("Danger", activate=_danger)
reg("Darkhawk", "their deck size is estimated",
    ongoing_card=lambda g, sli, src, tli, tgt: 2 * E.opp_deck_size(g) if tgt is src else 0)
reg("Deafening Chord", "their card text is unknown, so this is a plain card")


def _ock_ff(g, li, inst):
    if g.hand:
        n = g.hand.pop(0)
        g.deck.append(E.restat(n, dpower=3))
        E.add_to_hand(g, E.restat(token(rng(g).randint(1, 6)), dpower=3))


reg("Doctor Octopus Fractured Frontier", "the random character is an average card", on_reveal=_ock_ff)


def _dragon_lord(g, li, inst):
    if g.hand and len(g.lanes[li].mine) < g.lanes[li].capacity:
        n = max(g.hand, key=lambda n: get_card(n).power)
        g.hand.remove(n)
        E.add_card(g, li, n, created=False)


reg("Dragon Lord", on_reveal=_dragon_lord)


def _elsa(g, li, inst, played_li, played):
    ln = g.lanes[played_li]
    if len(ln.mine) >= ln.capacity:
        played.buff += 2


reg("Elsa Bloodstone", on_play_other=_elsa)
reg("Entropic Havok", "their bonus Energy is unknown, so this is a plain card")


def _fan_fei(g, li, inst):
    for c in here(g, li, inst):
        c.buff += 1
        if li < 2:
            E.move(g, c, li, li + 1)


reg("Fan Fei", activate=_fan_fei)
reg("Fantasticar", activate=lambda g, li, i: [setattr(c, "buff", c.buff + 2) for _, c in allies(g, i)
                                              if "End of Turn" in c.d.text])


def _fastball(g, li, inst):
    others = here(g, li, inst)
    if not others:
        return
    t = max(others, key=lambda c: raw(g, li, c))
    pw = raw(g, li, t)
    if E.destroy(g, li, t):
        k = biggest_enemy(g, li)
        if k is not None:
            E.opp_afflict(g, li, k, pw)


reg("Fastball Special", on_reveal=_fastball)


def _firelord(g, li, inst):
    names = list(getattr(g, "discarded", ())) + [d[0] for d in getattr(g, "destroyed_cards", ())]
    for n in names:
        if get_card(n).cost == 3:
            E.add_card(g, li, base_name(n), created=False)
            return


reg("Firelord", on_reveal=_firelord)


def _gladiator(g, li, inst):
    pw = avg_power(rng(g).randint(1, 6)) + rng(g).randint(-2, 2)
    if pw >= raw(g, li, inst):
        E.opp_add(g, li, pw)


reg("Gladiator", "their card is a random average card", on_reveal=_gladiator)
reg("Gorgon", "their created cards are unknown, so this is a plain card")


@guarded
def _grandmaster(g, li, inst):
    if li == 1:
        return
    for c in here(g, li, inst):
        if c.d.on_reveal and E.move(g, c, li, 1):
            c.d.on_reveal(g, 1, c)
            return


reg("Grand Master", on_reveal=_grandmaster)


def _hellcow_ff(g, li, inst, n):
    ln = g.lanes[li]
    for c in here(g, li, inst):
        c.buff -= 1
    for k in range(len(ln.opp_cards)):
        E.opp_afflict(g, li, k, 1)
    for c in here(g, li, inst):
        if raw(g, li, c) <= 0:
            E.destroy(g, li, c)


reg("Hellcow Fractured Frontier", after_turn=_hellcow_ff)
reg("Hellion", NO_EFFECT)
reg("Hydro-Man", "their cheaper top card is treated as a slightly stronger card for them",
    on_reveal=lambda g, li, i: (g.deck and g.deck.__setitem__(-1, E.restat(g.deck[-1], cost=1)),
                                E.opp_future(g, -1)))
reg("Ikari", can_play=lambda g, li: getattr(g, "opp_neg", (0, 0, 0))[li] > 0)


@guarded
def _iron_lad(g, li, inst):
    if g.deck:
        d = get_card(g.deck[-1])
        if d.on_reveal:
            d.on_reveal(g, li, inst)
        if d.has_ongoing:
            copy_text(inst, d)


reg("Iron Lad", on_reveal=_iron_lad)
reg("J. Jonah Jameson", NO_EFFECT)
reg("Jennifer Kale", activate=lambda g, li, i: E.energy_next(g, 1))


def _eitri(g, li, inst):
    for n in g.deck:
        if is_created(n) and len(g.hand) < E.HAND_LIMIT:
            g.deck.remove(n)
            g.hand.append(n)
            return


reg("King Eitri", activate=_eitri)


def _knights_vow(g, li, inst):
    big = [k for k, n in enumerate(g.hand) if get_card(n).cost >= 4]
    small = [k for k, n in enumerate(g.hand) if get_card(n).cost <= 3]
    if big:
        hand_buff(g, rng(g).choice(big), dcost=-1)
    if small:
        hand_buff(g, rng(g).choice(small), dpower=3)


reg("Knight's Vow", on_reveal=_knights_vow)
reg("Lasher", activate=lambda g, li, i: (lambda k: k is not None and E.opp_afflict(g, li, k, raw(g, li, i)))(
    biggest_enemy(g, li)))


def _legion(g, li, inst):
    for j in range(3):
        if j != li:
            g.lanes[j].loc, g.lanes[j].ld = g.lanes[li].loc, g.lanes[li].ld


reg("Legion", on_reveal=_legion)
reg("Loki", "their starting deck is unknown, so your deck becomes average cards (1 cheaper)",
    on_reveal=lambda g, li, i: setattr(g, "deck", [E.restat(token(rng(g).randint(1, 6)), dcost=-1)
                                                   for _ in g.deck]))
reg("Mad Thinker", start_of_turn=lambda g, li, i: len(g.hand) >= E.HAND_LIMIT and setattr(i, "buff", i.buff + 2))


def _wingbeat(g, li, inst):
    if g.hand:
        hand_buff(g, 0, dcost=-1 if get_card(g.hand[0]).cost >= 5 else 0, dpower=3)


reg("Majestic Wingbeat", on_reveal=_wingbeat)

GUARDIANS = ["Drax - Guardians of the Galaxy", "Gamora - Guardians of the Galaxy",
             "Groot - Guardians of the Galaxy", "Mantis - Guardians of the Galaxy",
             "Rocket Raccoon - Guardians of the Galaxy", "Starlord - Guardians of the Galaxy"]
reg("Major Victory", on_reveal=lambda g, li, i: [E.add_to_hand(g, n) for n in rng(g).sample(GUARDIANS, 2)])


def _split_minus(total):
    def fx(g, *a):
        targets = [(j, k) for j in range(3) for k in range(len(g.lanes[j].opp_cards))]
        for _ in range(total if targets else 0):
            j, k = rng(g).choice(targets)
            E.opp_afflict(g, j, k, 1)
    return fx


reg("Marrow", on_destroy=_split_minus(7), on_discard=_split_minus(7))
reg("Mercury", "the 'enemies here can't move' part isn't needed", flags=frozenset())
reg("Miek", on_ally_discard=lambda g, li, i, n: setattr(i, "buff", i.buff + 1))


def _mole_man(g, li, inst):
    if g.deck:
        c = get_card(g.deck.pop()).cost
        for _ in range(2):
            E.add_to_hand(g, E.restat("Rock", power=c))


reg("Mole Man", on_reveal=_mole_man)


def _mordred(g, sli, src, tli, tgt):
    if tgt is not src:
        return 0
    ln = g.lanes[sli]
    n = sum(1 for c in ln.mine if c.revealed and c.cost > src.cost)
    n += sum(1 for p in ln.opp_cards if p >= 6)
    return 2 * n


reg("Mordred", "their costs are guessed from Power (6+ counts as higher)", ongoing_card=_mordred)
reg("Mother Askani", on_reveal=lambda g, li, i: g.hand and E.add_to_hand(g, E.restat(g.hand[0], dcost=-1, dpower=2)))


def _ms_marvel(g, sli, src, tli):
    if abs(tli - sli) != 1:
        return 0
    cs = [c for c in g.lanes[tli].mine if c.revealed]
    costs = [c.cost for c in cs]
    return 6 if len(cs) >= 2 and len(set(costs)) == len(costs) else 0


reg("Ms. Marvel", ongoing_lane=_ms_marvel)
reg("Nicholas Scratch", "skills aren't modelled, so this is a plain card")


def _omega_sentinel(g, li, inst):
    best = None
    for j in range(3):
        k = biggest_enemy(g, j)
        if k is not None and (best is None or g.lanes[j].opp_cards[k] > best[2]):
            best = (j, k, g.lanes[j].opp_cards[k])
    if best:
        E.opp_afflict(g, best[0], best[1], 7)


reg("Omega Sentinel", activate=_omega_sentinel)
reg("Ozymandias", ongoing_card=lambda g, sli, src, tli, tgt: 3 if base_name(tgt.name) == "Rock" else 0)
reg("Phastos", on_reveal=lambda g, li, i: setattr(g, "deck", [
    E.restat(n, dcost=-1) if rng(g).random() < 0.5 else E.restat(n, dpower=2) for n in g.deck]))


def _phoenix(g, li, inst):
    dead = getattr(g, "destroyed_cards", ())
    if dead:
        n, pw, _, _ = max(dead, key=lambda d: d[1])
        g.lanes[li].mine.remove(inst)
        c = E.add_card(g, li, base_name(n), created=False)
        if c is not None:
            c.buff += raw(g, li, inst)


reg("Phoenix Force", on_reveal=_phoenix)


def _pixie(g, li, inst):
    costs = [get_card(n).cost for n in g.deck]
    rng(g).shuffle(costs)
    g.deck = [E.restat(n, cost=c) for n, c in zip(g.deck, costs)]


reg("Pixie", on_reveal=_pixie)
reg("Quicksand", "their bonus Energy is unknown, so this is a plain card")
reg("Ravonna Renslayer", hand_cost=lambda g, src, n: -1 if get_card(n).power <= 1 and get_card(n).cost > 1 else 0)


def _red_shift(g, li, inst):
    if g.hand:
        n = g.hand[0]
        E.discard(g, n)
        E.add_to_hand(g, token(get_card(n).cost))


reg("Red Shift", on_reveal=_red_shift)


def _sandstorm(g, li, inst):
    front = sum(1 for ln in g.lanes for c in ln.mine[:2] if c.revealed)
    for _ in range(2):
        E.add_to_hand(g, E.restat("Rock", dpower=front))


reg("Sandstorm", on_reveal=_sandstorm)
reg("Sasquatch", cost_fn=lambda g, n: -getattr(g, "last_played", 0))
reg("Sebastian Shaw", "Empower isn't modelled, so this is a plain card")
reg("Silver Surfer First Steps", NO_EFFECT)
reg("Skaar", cost_fn=lambda g, n: -2 * sum(1 for j, c in allies(g) if raw(g, j, c) >= 10))
reg("Spider Sense", "the cost reduction for Moveable cards isn't modelled",
    on_reveal=lambda g, li, i: [setattr(c, "buff", c.buff + 3) for c in here(g, li, i)])
reg("Starhawk", on_reveal=lambda g, li, i: [setattr(c, "buff", c.buff + 1)
                                            for c in g.lanes[0 if g.turn % 2 else 2].mine if c is not i])
reg("Stick", on_reveal=lambda g, li, i: setattr(g, "next_bonus", (raw(g, li, i), g.turn)))
reg("Super-Adaptoid", "their Activate cards are unknown, so this is a plain card")
reg("Supergiant", NO_EFFECT)


def _terrax(g, li, inst):
    m, t = E.powers(g)
    for j in range(3):
        if t[j] < m[j]:
            E.opp_future(g, 0, 1)
        elif m[j] < t[j]:
            _shuffle_in(g, "Rock")


reg("Terrax the Tamer", "a Rock in their deck is treated as a weaker card for them", on_reveal=_terrax)


def _first_ghost_rider(g, li, inst):
    if g.hand:
        n = min(g.hand, key=lambda n: get_card(n).power)
        inst.buff -= get_card(n).power
        E.discard(g, n)


reg("The First Ghost Rider", on_reveal=_first_ghost_rider)
reg("The Hunger", on_reveal=lambda g, li, i: horde(g, 3))


def _inversion(g, li, inst):
    ln = g.lanes[li]
    vals = [raw(g, li, c) for c in ln.mine if c is not inst and c.revealed] + list(ln.opp_cards)
    if not vals:
        return
    low = min(vals)
    for c in ln.mine:
        if c is not inst and c.revealed and raw(g, li, c) == low:
            c.buff -= 2 * low
    ln.opp_cards = [-p if p == low else p for p in ln.opp_cards]


reg("The Inversion", on_reveal=_inversion)
reg("The Living Tribunal", flags=frozenset({"tribunal"}), ongoing_lane=lambda g, sli, src, tli: 0)


def _tombstone(g, li, inst):
    for j in range(3):
        if j != li:
            cs = [c for c in g.lanes[j].mine if c.revealed]
            if cs:
                E.destroy(g, j, min(cs, key=lambda c: raw(g, j, c)))


reg("Tombstone", on_reveal=_tombstone)
reg("Topaz", on_play_other=lambda g, li, i, pl, p: pl == li and li != 1 and E.move(g, p, li, 1))


def _toxie(g, li, inst):
    for k in rng(g).sample(range(len(g.hand)), min(2, len(g.hand))):
        hand_buff(g, k, dpower=2)


reg("Toxie Doxie", "the 'can't play them next turn' part isn't modelled", on_reveal=_toxie)


def _triton(g, li, inst):
    last = None
    for j, c in allies(g, inst):
        if c.turn_played == g.turn - 1 and (last is None or c.order > last.order):
            last = c
    if last is not None:
        last.buff += 3
    j = rng(g).randrange(3)
    if g.lanes[j].opp_cards:
        g.lanes[j].opp_cards[-1] += 3


reg("Triton", "their last card is guessed", on_reveal=_triton)
reg("Valentina", "adds an average 6-Cost card",
    on_reveal=lambda g, li, i: E.add_to_hand(g, E.restat(token(6), dcost=-2, dpower=-2)))


def _vamp_chavez(g, li, inst):
    m, t = E.powers(g)
    n = sum(1 for j in range(3) if m[j] > t[j])
    inst.buff += n
    if n:
        E.opp_future(g, n)


reg("Vampire America Chavez", on_reveal=_vamp_chavez)
reg("Wade Wilson", on_destroy=_replace_from(1, bonus=2))
reg("Web Sling", "the move is treated as +1 Power on an ally here",
    on_reveal=lambda g, li, i: (lambda cs: cs and setattr(cs[0], "buff", cs[0].buff + 1))(here(g, li, i)))


def _werewolf(g, li, inst, played_li, played):
    if played.d.on_reveal and inst in g.lanes[li].mine and (played_li == li or E.move(g, inst, li, played_li)):
        inst.buff += 2


reg("Werewolf By Night", on_play_other=_werewolf)
reg("Wild Child", ongoing_card=lambda g, sli, src, tli, tgt:
    (4 * bool(getattr(g, "discards", 0)) + 4 * bool(getattr(g, "destroyed", 0))) if tgt is src else 0)


def _x23(g, *a):
    spots = open_lanes(g)
    if spots:
        E.add_card(g, rng(g).choice(spots), "X-23", created=False)
    E.energy_next(g, 1)


reg("X-23", on_destroy=_x23, on_discard=_x23)


def _giant_man(g, li, inst):
    horde(g, 2)
    inst.buff += horde_power(g)


reg("Zombie Giant-Man", "the Zombie Horde appears at a random location", on_reveal=_giant_man)
reg("Zombie Nova", "the Zombie Horde appears at a random location",
    on_reveal=lambda g, li, i: horde(g, 3), on_destroy=lambda g, li, i: horde(g, 3))
reg("Zombie Power Man", after_turn=lambda g, li, i, n: winning(g, li) and g.hand and E.discard(g, g.hand[0]))
reg("Zombie Sentry", on_reveal=lambda g, li, i: horde(g, sum(1 for c in g.lanes[2].mine if c is not i and c.revealed)))


# ---------------------------------------------------------------------------
# Series 5
# ---------------------------------------------------------------------------

def _adamantium(g, li, inst):
    dead = getattr(g, "destroyed_cards", ())
    if dead:
        n, pw, _, _ = max(dead, key=lambda d: d[1])
        g.lanes[li].mine.remove(inst)
        E.add_card(g, li, base_name(n), 2 * pw, created=False)


reg("Adamantium Infusion", on_reveal=_adamantium)
reg("Agamotto", "the Ancient Arcana aren't modelled, so this is a plain card")
reg("Agent Venom", on_reveal=lambda g, li, i: setattr(g, "deck", [E.restat(n, power=3) for n in g.deck]))
reg("Ajax", ongoing_card=lambda g, sli, src, tli, tgt: (
    sum(1 for _, c in allies(g) if c.buff < 0) + sum(getattr(g, "opp_neg", (0, 0, 0)))) if tgt is src else 0)
reg("Alioth", "their cards played here this turn lose 2 Power each",
    on_reveal=lambda g, li, i: (lambda a: a is not None and [a.__setitem__(k, (j, max(0, pw - 2)))
                                                         for k, (j, pw) in enumerate(a) if j == li and pw >= 0])(
        getattr(g, "_adds", None)))


def _anti_polar(g, li, inst):
    for j in range(3):
        if j == li:
            continue
        cands = [n for n in g.hand if get_card(n).cost in (3, 4)]
        if cands:
            n = max(cands, key=lambda n: get_card(n).power)
            if E.add_card(g, j, n, created=False):
                g.hand.remove(n)


reg("Anti-Polar Magneto", on_reveal=_anti_polar)
reg("Anti-Venom", on_reveal=lambda g, li, i: g.deck and g.deck.__setitem__(-1, E.restat(g.deck[-1], cost=0, power=0)))
reg("Araña", activate=lambda g, li, i: setattr(g, "arana", g.turn))


def _archangel(g, li, inst, n):
    if not inst.used and getattr(g, "destroyed", 0) >= 4:
        inst.used = True
        dead = getattr(g, "destroyed_cards", ())
        if dead:
            name, pw, _, _ = max(dead, key=lambda d: d[1])
            E.add_card(g, li, base_name(name), pw + 5, created=False)


reg("Archangel Horseman of Death", "counts all your destroyed cards this game", after_turn=_archangel)


def _ares(g, li, inst):
    mine = sum(get_card(n).power for n in g.deck[-3:])
    theirs = sum(avg_power(rng(g).randint(1, 6)) for _ in range(3))
    if mine > theirs:
        inst.buff += 6


reg("Ares", "their top cards are random average cards", on_reveal=_ares)


def _arishem_start(g, name):
    for _ in range(12):
        g.deck.insert(rng(g).randint(0, len(g.deck)), token(rng(g).randint(1, 6)))
    E.energy_next(g, 0)
    g.energy_mods = tuple(getattr(g, "energy_mods", ())) + tuple((t, 1) for t in range(3, 8))


reg("Arishem", "the 12 new cards are average random cards", game_start=_arishem_start)


def _aurora(g, li, inst):
    for j in range(3):
        cs = [c for c in g.lanes[j].mine if c is not inst and c.revealed]
        for key in ("On Reveal", "Ongoing", "Activate", "End of Turn"):
            hit = [c for c in cs if key in c.d.text]
            if hit:
                rng(g).choice(hit).buff += 2


reg("Aurora", on_reveal=_aurora)
reg("Baron Zemo", "recruits an average 1-Cost card",
    on_reveal=lambda g, li, i: (E.add_card(g, li, token(1)), E.opp_future(g, 0, 0, 1)))
reg("Bastion", on_reveal=lambda g, li, i: [E.add_to_hand(g, E.restat(base_name(c.name), cost=2, power=3))
                                           for c in here(g, li, i)])
reg("Black Swan", activate=lambda g, li, i: setattr(g, "swan_until", g.turn + 1))


def _blink(g, li, inst):
    j, p = prev_played(g, inst)
    if p is None:
        return
    cands = [n for n in g.deck if get_card(n).cost >= p.cost]
    if cands:
        n = rng(g).choice(cands)
        g.deck.remove(n)
        g.lanes[j].mine.remove(p)
        g.deck.insert(rng(g).randint(0, len(g.deck)), base_name(p.name))
        E.add_card(g, j, n, created=False)


reg("Blink", on_reveal=_blink)


def _boomerang(g, li, inst):
    g.lanes[li].mine.remove(inst)
    E.add_to_hand(g, E.restat(base_name(inst.name), power=inst.d.power + inst.buff + 4))
    E.opp_future(g, 2, 2)


reg("Boomerang", "the stolen Power is treated as weaker cards for them", activate=_boomerang)


def _banner(g, li, inst, n):
    if not inst.used and g.energy > 0 and rng(g).random() < 0.33:
        inst.used = True
        inst.buff += 10


reg("Bruce Banner", "Hulking out is treated as +10 Power", after_turn=_banner)


def _bullseye(g, li, inst):
    cheap = [n for n in g.hand if get_card(n).cost <= 1]
    for n in cheap:
        E.discard(g, n)
    targets = [(j, k) for j in range(3) for k in range(len(g.lanes[j].opp_cards))]
    for j, k in rng(g).sample(targets, min(len(cheap), len(targets))):
        E.opp_afflict(g, j, k, 2)


reg("Bullseye", activate=_bullseye)
reg("Caiera", flags=frozenset({"caiera"}))


def _caliban(g, li, inst, n):
    if not inst.used and sum(1 for _, c in allies(g, inst) if c.cost >= 4) >= 3:
        inst.used = True
        best = max(((j, k) for j in range(3) for k in range(len(g.lanes[j].opp_cards))),
                   key=lambda jk: g.lanes[jk[0]].opp_cards[jk[1]], default=None)
        if best:
            E.opp_afflict(g, best[0], best[1], 6)


reg("Caliban Horseman of Pestilence", "their highest-Cost card is guessed as their strongest", after_turn=_caliban)


def _cap_britain(g, li, inst, played_li, played):
    if played.cost >= 4:
        played.buff += 1
        if g.hand:
            hand_buff(g, rng(g).randrange(len(g.hand)), dcost=-1)


reg("Captain Britain", on_play_other=_cap_britain)


def _carter(g, sli, src, tli, tgt):
    if tli != sli or tgt is src:
        return 0
    mine = g.lanes[sli].mine
    return src.d.power + src.buff if tgt in mine and mine.index(tgt) >= 2 else 0


reg("Captain Carter", ongoing_card=_carter)


def _cassandra(g, li, inst):
    n = E.opp_deck_size(g)
    inst.buff += n
    E.opp_future(g, *([1] * min(n, 4)))


reg("Cassandra Nova", "their deck size is estimated", on_reveal=_cassandra)
reg("Chamber", activate=lambda g, li, i: setattr(i, "buff", i.buff + 2 * (
    sum(1 for c in g.lanes[li].mine if c.cost >= 5) + sum(1 for n in g.hand if get_card(n).cost >= 5))))
reg("Clea", "Empower isn't modelled, so this is a plain card")
reg("Colonel America", ongoing_card=lambda g, sli, src, tli, tgt:
    getattr(g, "discard_turns", 0) if tli == sli and tgt is not src else 0)
reg("Copycat", "the opponent's deck is unknown, so this is a plain card")
reg("Cosmic Ghost Rider", "their card text is unknown, so this is a plain card")


def _death_ff(g, li, inst):
    for n, pw, _, _ in getattr(g, "destroyed_cards", ()):
        spots = open_lanes(g)
        if not spots:
            break
        E.add_card(g, rng(g).choice(spots), base_name(n), created=False)
    g.destroyed_cards = ()


reg("Death Fractured Frontier", on_reveal=_death_ff)
reg("Diamondback", ongoing_opp=lambda g, sli, src, tli: -2 * getattr(g, "opp_neg", (0, 0, 0))[tli] if tli == sli else 0)


def _doom2099(g, li, inst, n):
    if len(getattr(g, "played_names", ())) == 1:
        spots = open_lanes(g)
        if spots:
            E.add_card(g, rng(g).choice(spots), "DoomBot 2099")


reg("Doctor Doom 2099", after_turn=_doom2099)
reg("Dormammu", "the Summoning Ritual isn't modelled, so this is a plain card")


def _dragon_moon(g, li, inst):
    n = 0
    for k, nm in enumerate(g.hand):
        if get_card(nm).cost % 2 == 0:
            hand_buff(g, k, dpower=-1)
            n += 1
    inst.buff += n + 2
    E.opp_future(g, 1, 1)


reg("Dragon of the Moon", "their hand is guessed to have 2 even-Cost cards", on_reveal=_dragon_moon)


def _drax_life(g, li, inst, n):
    me = raw(g, li, inst)
    if any(pw > me for j, pw in (getattr(g, "_adds", None) or []) if pw >= 0):
        inst.buff += 3


reg("Drax, Avatar Of Life", "the move isn't modelled", after_turn=_drax_life)
reg("Elder Dragon of the Moon", cost_fn=lambda g, n: -sum(1 for _, c in allies(g) if c.buff > 0))


def _elixir(g, li, inst):
    for n, pw, t, _ in getattr(g, "destroyed_cards", ()):
        if t == g.turn - 1:
            E.add_card(g, li, base_name(n), created=False)
            return


reg("Elixir", on_reveal=_elixir)
reg("Emperor Hulkling", "the copied 6-Cost text is random, so this is a plain card")
reg("Esme Cuckoo", on_reveal=lambda g, li, i: g.deck and E.add_to_hand(
    g, E.restat(rng(g).choice(g.deck), cost=3, power=4)))


def _eson(g, li, inst, n):
    for nm in g.hand:
        if is_created(nm) and len(g.lanes[li].mine) < g.lanes[li].capacity:
            g.hand.remove(nm)
            E.add_card(g, li, nm)
            return


reg("Eson", after_turn=_eson)


def _ezekiel(g, li, inst, played_li, played):
    if played_li == li and played.d.power + played.buff > raw(g, li, inst):
        inst.buff += 2
        spots = open_lanes(g, (li,))
        if spots:
            E.move(g, inst, li, rng(g).choice(spots))


reg("Ezekiel Sims", on_play_other=_ezekiel)


def _fantomex(g, li, inst):
    if getattr(g, "discards", 0) and getattr(g, "destroyed", 0):
        for j in range(3):
            for k in range(min(2, len(g.lanes[j].opp_cards))):
                E.opp_afflict(g, j, k, 2)


reg("Fantomex", activate=_fantomex)


def _fenris(g, li, inst):
    dead = getattr(g, "opp_dead_powers", ())
    if dead:
        E.add_card(g, li, plain("Resurrected enemy", 4, 0), max(dead))


reg("Fenris Wolf", "their destroyed card is known by Power only", activate=_fenris)
reg("Fin Fang Foom", on_reveal=lambda g, li, i: setattr(
    i, "buff", i.buff + max(g.lanes[li].opp_cards[:2], default=0)))


@guarded
def _firehair(g, li, inst, dead_li, dead):
    if dead.d.on_reveal and inst in g.lanes[li].mine:
        dead.d.on_reveal(g, li, inst)


reg("Firehair", on_ally_destroyed=_firehair)


@guarded
def _fn_carnage(g, li, inst):
    if li < 2:
        for c in here(g, li, inst):
            if E.move(g, c, li, li + 1):
                inst.buff += 2


reg("Friendly Neighborhood Carnage", on_reveal=_fn_carnage)
reg("Frigga", on_reveal=lambda g, li, i: (lambda jp: jp[1] is not None and E.add_to_hand(g, base_name(jp[1].name)))(
    prev_played(g, i)))


def _galacta(g, li, inst, played_li, played):
    if played_li != li and getattr(g, "galacta_turn", None) != g.turn:
        g.galacta_turn = g.turn
        played.buff += 2


reg("Galacta", on_play_other=_galacta)


def _galactus(g, li, inst):
    if len(g.lanes[li].mine) == 1 and winning(g, li):
        for j in range(3):
            if j == li:
                continue
            for c in list(g.lanes[j].mine):
                E.destroy(g, j, c)
            g.lanes[j].mine = []
            E.opp_destroy_all(g, j)
            g.lanes[j].opp_cards = []   # the location itself is gone, Armor or not
            g.lanes[j].opp_offset = g.lanes[j].my_offset = 0
        g.dead = tuple(j for j in range(3) if j != li)


reg("Galactus", on_reveal=_galactus)
reg("Galactus First Steps", "his Herald is treated as his own location",
    after_turn=lambda g, li, i, n: winning(g, li) and setattr(i, "buff", i.buff + 2))
reg("Gambit Horseman of Death", "the Objective isn't modelled, so this is a plain card")
reg("Gilgamesh", on_reveal=lambda g, li, i: setattr(i, "buff", i.buff + sum(1 for _, c in allies(g, i) if c.buff > 0)))
reg("Gorr the God Butcher", "their On Reveal cards are estimated",
    ongoing_card=lambda g, sli, src, tli, tgt: 2 * (
        sum(1 for _, c in allies(g) if "On Reveal" in c.d.text)
        + round(0.4 * sum(len(ln.opp_cards) for ln in g.lanes))) if tgt is src else 0)


def _gwenpool(g, li, inst):
    for _ in range(3):
        if g.hand:
            hand_buff(g, rng(g).randrange(len(g.hand)), dpower=2)


reg("Gwenpool", on_reveal=_gwenpool)
reg("H.E.R.B.I.E.", "its changing Activate isn't modelled, so this is a plain card")
ARROWS = ["Basic Arrow", "Acid Arrow", "Grapple Arrow", "PymParticle Arrow"]
reg("Hawkeye Kate Bishop", on_reveal=lambda g, li, i: [E.add_to_hand(g, rng(g).choice(ARROWS)) for _ in range(2)])


def _headpool(g, li, inst):
    E.add_to_hand(g, base_name(inst.name))
    g.hand = [E.restat(n, dpower=1) for n in g.hand]


reg("Headpool", on_destroy=_headpool)
reg("High Evolutionary", "the evolved abilities aren't modelled, so this is a plain card")
reg("Hope Summers", on_play_other=lambda g, li, i, pl, p: pl == li and E.energy_next(g, 1))


def _torch_fs(g, li, inst, n):
    ln = g.lanes[li]
    if not inst.used and len(ln.mine) >= ln.capacity:
        inst.used = True
        inst.buff += inst.d.power + inst.buff
    else:
        inst.buff += 1


reg("Human Torch First Steps", after_turn=_torch_fs)
reg("Hydra Bob", NO_EFFECT)
reg("Hydra Stomper", ongoing_card=lambda g, sli, src, tli, tgt: getattr(g, "moves", 0) if tgt is src else 0)
ULTRON_STONES = ["Ultron Mind Stone", "Ultron Power Stone", "Ultron Reality Stone", "Ultron Soul Stone",
                 "Ultron Space Stone", "Ultron Time Stone"]
reg("Infinity Ultron", on_reveal=lambda g, li, i: [E.add_to_hand(g, n) for n in rng(g).sample(ULTRON_STONES, 2)])


@guarded
def _iwfs(g, li, inst):
    for j, c in allies(g, inst):
        if c.d.after_turn and "End of Turn" in c.d.text:
            c.d.after_turn(g, j, c, 0)


reg("Invisible Woman First Steps", activate=_iwfs)
reg("Iron Patriot", "adds an average 5-Cost card; the -3 Cost isn't modelled",
    on_reveal=lambda g, li, i: E.add_to_hand(g, token(5)))
reg("Isca the Unbeaten", after_turn=lambda g, li, i, n: losing(g, li) and setattr(i, "buff", i.buff + i.d.power + i.buff))
reg("Jack Flag", ongoing_card=lambda g, sli, src, tli, tgt: 2 if tli == sli and tgt is not src and tgt.buff > 0 else 0)


def _jane_ff(g, li, inst):
    pool = [("me", j, c) for j, c in allies(g, inst)] + [
        ("opp", j, k) for j in range(3) for k in range(len(g.lanes[j].opp_cards))]
    for side, j, x in rng(g).sample(pool, min(4, len(pool))):
        if side == "me":
            x.buff += 1
        else:
            E.opp_afflict(g, j, x, 1)


reg("Jane Foster Fractured Frontier", "Quickdraw isn't modelled", on_reveal=_jane_ff)
reg("Jeff the Baby Dolphin!?", on_play_other=lambda g, li, i, pl, p: pl == li and setattr(p, "buff", p.buff + 1))
reg("Jeff the Baby Land Shark", "its play-anywhere part isn't modelled", flags=frozenset())
reg("Jim Hammond Human Torch", start_of_turn=lambda g, li, i: setattr(i, "buff", i.buff + max(0, g.energy - g.turn)))
reg("Joaquin Torres Falcon II", flags=frozenset({"torres"}))


@guarded
def _jocasta(g, li, inst):
    for c in here(g, li, inst):
        if c.d.activate:
            c.d.activate(g, li, c)


reg("Jocasta", activate=_jocasta)
reg("Jubilee Silver Surfer", on_draw=lambda g, li, i, n: E.restat(n, dpower=raw(g, li, i)))


def _jugg_war(g, li, inst, n):
    if not inst.used and len({raw(g, j, c) for j, c in allies(g, inst)}) >= 6:
        inst.used = True
        inst.buff += 6


reg("Juggernaut Horseman of War", after_turn=_jugg_war)


def _kahhori(g, li, inst):
    others = allies(g, inst)
    for _ in g.hand:
        if others:
            rng(g).choice(others)[1].buff += 1


reg("Kahhori", on_reveal=_kahhori)
reg("Kang", "the four Kangs with random text aren't modelled, so this is a plain card")


def _karen(g, li, inst):
    for cost in (1, 2, 3):
        cs = [c for _, c in allies(g, inst) if c.cost == cost]
        if cs:
            rng(g).choice(cs).buff += 2


reg("Karen Page", on_reveal=_karen)


def _khonshu_reveal(g, li, inst):
    pile = [n for n in getattr(g, "discarded", ()) if base_name(n) != "Khonshu"]
    spots = open_lanes(g, (li,))
    if pile and spots:
        E.add_card(g, rng(g).choice(spots), base_name(pile[-1]), 5, created=False)


reg("Khonshu", "its phases are simplified: discarding it puts it back in your hand",
    on_reveal=_khonshu_reveal, on_discard=lambda g, n: E.add_to_hand(g, n))
reg("Kid Omega", "its same-turn Activate isn't modelled, so this is a plain card")


def _kluh(g, li, inst):
    n = len({c.cost for _, c in allies(g)})
    if g.hand and n:
        hand_buff(g, rng(g).randrange(len(g.hand)), dcost=-n)
    E.opp_future(g, -2)


reg("Kluh", "their cheaper card is treated as a stronger card for them", on_reveal=_kluh)


def _kraglin(g, li, inst):
    if g.deck:
        if get_card(g.deck.pop()).cost >= 4:
            E.energy_next(g, 2)
        else:
            inst.buff += 4


reg("Kraglin", on_reveal=_kraglin)


def _lady_bullseye(g, li, inst):
    targets = [(j, k) for j in range(3) for k in range(len(g.lanes[j].opp_cards))]
    for j, k in rng(g).sample(targets, min(len(targets), 1 + max(0, g.energy))):
        E.opp_afflict(g, j, k, 2)


reg("Lady Bullseye", on_reveal=_lady_bullseye)
reg("Lancelot", ongoing_card=lambda g, sli, src, tli, tgt: 1 if tgt is not src and tgt.buff > 0 else 0)
reg("Lin Lie Iron Fist", on_reveal=lambda g, li, i: (lambda s: s and E.add_card(g, rng(g).choice(s), "Sword of Fu Xi"))(
    open_lanes(g, (li,))))


def _lockheed(g, li, inst, n):
    if any(get_card(nm).cost == 1 for nm in getattr(g, "played_names", ())):
        k = biggest_enemy(g, li)
        if k is not None:
            E.opp_afflict(g, li, k, 2)


reg("Lockheed", after_turn=_lockheed)


def _luna(g, li, inst):
    E.add_card(g, li, "Ice Cube")
    E.opp_add(g, li, 0)


reg("Luna Snow", on_reveal=_luna)
reg("Madame Web", NO_EFFECT)
reg("Magus", "its copied text is random, so this is a plain card")


def _makkari(g, name):
    spots = open_lanes(g)
    if spots and name in g.hand:
        g.hand.remove(name)
        E.add_card(g, rng(g).choice(spots), name, created=False)


reg("Makkari", in_hand_eot=_makkari)


def _malekith(g, li, inst):
    cands = [n for n in g.deck if get_card(n).cost <= 3]
    if cands and len(g.lanes[li].mine) < g.lanes[li].capacity:
        n = rng(g).choice(cands)
        g.deck.remove(n)
        E.add_card(g, li, n, created=False)


reg("Malekith", on_reveal=_malekith)


def _man_spider(g, li, inst):
    j, p = prev_played(g, inst)
    if p is not None:
        inst.buff += raw(g, j, p)
        g.lanes[j].mine.remove(p)
        inst.buff += inst.d.power + inst.buff


reg("Man-Spider", on_reveal=_man_spider)


def _marvel_boy(g, li, inst, n):
    ones = [c for _, c in allies(g, inst) if c.cost == 1]
    for c in rng(g).sample(ones, min(3, len(ones))):
        c.buff += 1


reg("Marvel Boy", after_turn=_marvel_boy)
reg("Maverick", activate=lambda g, li, i: setattr(g, "next_bonus", (raw(g, li, i), g.turn)))
reg("Merlin", "Incantations aren't modelled, so this is a plain card")
reg("Merlin of Avalon", on_reveal=lambda g, li, i: E.add_to_hand(g, "The Grand Design"))


@guarded
def _misery(g, li, inst):
    for c in here(g, li, inst):
        if c.d.on_reveal:
            c.d.on_reveal(g, li, c)
    for c in here(g, li, inst):
        E.destroy(g, li, c)


reg("Misery", on_reveal=_misery)


def _mr_fantastic_fs(g, li, inst, n):
    if g.hand:
        k = rng(g).randrange(len(g.hand))
        if get_card(g.hand[k]).cost >= 4:
            hand_buff(g, k, dcost=-1)
        else:
            hand_buff(g, k, dpower=3)


reg("Mister Fantastic First Steps", after_turn=_mr_fantastic_fs)
reg("Mockingbird", cost_fn=lambda g, n: -sum(1 for _, c in allies(g) if c.created))
reg("Moira X", "only works in simulated whole games, where the opening hand is known",
    on_destroy=lambda g, li, i: [E.add_to_hand(g, n) for n in getattr(g, "opening", ())])
reg("Monstro", cost_fn=lambda g, n: -get_card(g.deck[-1]).cost if g.deck else 0)
reg("Moondragon", after_turn=lambda g, li, i, n: len(getattr(g, "played_names", ())) == 1 and g.energy <= 0
    and setattr(i, "buff", i.buff + 2))


@lambda f: guarded(f, 0)
def _moonstone_card(g, sli, src, tli, tgt):
    return sum(c.d.ongoing_card(g, sli, src, tli, tgt) for c in g.lanes[sli].mine
               if c is not src and c.revealed and not c.silenced and c.cost <= 3 and c.d.ongoing_card
               and "moonstone" not in c.d.flags)


@lambda f: guarded(f, 0)
def _moonstone_lane(g, sli, src, tli):
    return sum(c.d.ongoing_lane(g, sli, src, tli) for c in g.lanes[sli].mine
               if c is not src and c.revealed and not c.silenced and c.cost <= 3 and c.d.ongoing_lane
               and "moonstone" not in c.d.flags)


@lambda f: guarded(f, 0)
def _moonstone_opp(g, sli, src, tli):
    return sum(c.d.ongoing_opp(g, sli, src, tli) for c in g.lanes[sli].mine
               if c is not src and c.revealed and not c.silenced and c.cost <= 3 and c.d.ongoing_opp
               and "moonstone" not in c.d.flags)


@lambda f: guarded(f, 1)
def _moonstone_mult(g, sli, src, tli):
    m = 1
    for c in g.lanes[sli].mine:
        if (c is not src and c.revealed and not c.silenced and c.cost <= 3 and c.d.lane_mult
                and "moonstone" not in c.d.flags):
            m *= c.d.lane_mult(g, sli, src, tli)
    return m


reg("Moonstone", ongoing_card=_moonstone_card, ongoing_lane=_moonstone_lane, ongoing_opp=_moonstone_opp,
    lane_mult=_moonstone_mult, flags=frozenset({"moonstone"}))


def _morgan(g, li, inst):
    names = list(getattr(g, "discarded", ())) + [d[0] for d in getattr(g, "destroyed_cards", ())]
    for n in names:
        E.add_to_hand(g, E.restat(base_name(n), dpower=3))
    g.discarded, g.destroyed_cards = (), ()


reg("Morgan le Fay", on_reveal=_morgan)
reg("Muse", ongoing_card=lambda g, sli, src, tli, tgt: 3 * len(getattr(g, "destroyed_at", ())) if tgt is src else 0)


def _namora(g, li, inst):
    for j in range(3):
        cs = [c for c in g.lanes[j].mine if c.revealed]
        if j != li and len(g.lanes[j].mine) == 1 and cs:
            cs[0].buff += 5


reg("Namora", on_reveal=_namora)
reg("Namorita", on_draw=lambda g, li, i, n: E.restat(n, dcost=-1) if len(g.lanes[li].mine) == 1 else n)
reg("Nico Minoru", "the changing spells aren't modelled, so this is a plain card")
reg("Nightmare", "the random new text isn't modelled, so this is a plain card")
reg("Nocturne", "the new location after it moves is unknown", flags=frozenset())


def _frankie(g, li, inst, played_li, played):
    if played.cost == 6 and not inst.used:
        inst.used = True
        inst.buff += inst.d.power + inst.buff


reg("Nova Frankie Raye", on_play_other=_frankie)
reg("Peni Parker", "the extra Energy from merging isn't modelled",
    on_reveal=lambda g, li, i: E.add_to_hand(g, "SP//dr"))


@guarded
def _prodigy(g, li, inst):
    mine = g.lanes[li].mine
    if inst not in mine:
        return
    k = mine.index(inst)
    if k >= 2:
        front = mine[k - 2]
        if front.d.on_reveal:
            front.d.on_reveal(g, li, inst)
        if front.d.has_ongoing:
            copy_text(inst, front.d)


reg("Prodigy", on_reveal=_prodigy)
reg("Prowler", "Thief's Tools aren't modelled, so this is a plain card")


def _proxima(g, name):
    m, _ = E.powers(g)
    spots = open_lanes(g)
    if spots:
        E.add_card(g, min(spots, key=lambda j: m[j]), name, created=False)


reg("Proxima Midnight", on_discard=_proxima)
reg("Psylocke Fractured Frontier", "Quickdraw isn't modelled", on_reveal=lambda g, li, i: setattr(
    g, "hand", [E.restat(n, dcost=-1) if get_card(n).cost >= 5 else n for n in g.hand]))
reg("Punisher War Machine", "the Objective isn't modelled, so this is a plain card")


_RAMA = []


@guarded
def _rama(g, li, inst):
    if not _RAMA:
        from . import carddb
        for n in carddb.card_names(released_only=True):
            r = carddb.card(n)
            if r.get("source") in ("Starter Card", "Series 1", "Series 2", "Collection Level 1-14"):
                if get_card(n).on_reveal and get_card(n).modelled:
                    _RAMA.append(n)
    for n in rng(g).sample(_RAMA, min(3, len(_RAMA))):
        if inst in g.lanes[li].mine:
            get_card(n).on_reveal(g, li, inst)


reg("Rama-Tut", "uses 3 random On Reveals from early cards", on_reveal=_rama)
reg("Red Guardian", on_reveal=lambda g, li, i: (lambda k: k is not None and E.opp_afflict(g, li, k, 2))(
    smallest_enemy(g, li)))


def _red_hulk(g, li, inst, n):
    if sum(ln.opp_played_this_turn for ln in g.lanes) == 0:
        inst.buff += 3


def _red_hulk_hand(g, name):
    if sum(ln.opp_played_this_turn for ln in g.lanes) == 0 and name in g.hand:
        g.hand[g.hand.index(name)] = E.restat(name, dpower=3)


reg("Red Hulk", "their unspent Energy is guessed from turns where they play nothing",
    after_turn=_red_hulk, in_hand_eot=_red_hulk_hand)
reg("Red Hulk Fractured Frontier", "Quickdraw isn't modelled",
    on_reveal=lambda g, li, i: setattr(i, "buff", i.buff - len(g.lanes[li].opp_cards)))
reg("Red Onslaught", "its random Ongoing abilities aren't modelled, so this is a plain card")
reg("Red Wolf Fractured Frontier", "Quickdraw isn't modelled",
    on_reveal=lambda g, li, i: setattr(i, "buff", i.buff + len(g.hand)))


def _rocket_groot(g, li, inst, n):
    ln = g.lanes[li]
    for k in range(len(ln.opp_cards) - ln.opp_played_this_turn, len(ln.opp_cards)):
        if k >= 0 and E.opp_afflict(g, li, k, 1):
            inst.buff += 1


reg("Rocket and Groot", after_turn=_rocket_groot)
reg("Rogue Scion of Division", "their hand is unknown, so this is a plain card")
reg("Sage", on_reveal=lambda g, li, i: setattr(i, "buff", i.buff + 2 * len(
    {raw(g, li, c) for c in here(g, li, i)} | set(g.lanes[li].opp_cards))))
reg("Sam Wilson Captain America", on_reveal=lambda g, li, i: (lambda s: s and E.add_card(
    g, rng(g).choice(s), "Cap's Shield"))(open_lanes(g, (li,))))
reg("Scarlet Spider", activate=lambda g, li, i: (lambda s: s and E.add_card(
    g, rng(g).choice(s), base_name(i.name), raw(g, li, i)))(open_lanes(g, (li,))))
reg("Scarlet Witch Queen of Chaos", "the random skills aren't modelled, so this is a plain card")


def _scorn(g, name):
    E.add_to_hand(g, E.restat(name, dpower=2))
    cs = allies(g)
    if cs:
        rng(g).choice(cs)[1].buff += 2


reg("Scorn", on_discard=_scorn)
reg("Scorpion Brand New Day", ongoing_opp=lambda g, sli, src, tli: -getattr(g, "opp_aff", (0, 0, 0))[tli])


def _sersi(g, li, inst):
    ln = g.lanes[li]
    for k, c in enumerate(ln.mine):
        if c is not inst and c.revealed:
            ln.mine[k] = E.CardInst(token(min(6, c.cost + 1)), turn_played=c.turn_played, order=c.order)


reg("Sersi", "transformed cards become average cards", on_reveal=_sersi)
reg("Shadowlands Daredevil", on_reveal=lambda g, li, i: _shuffle_in(g, "Demon", 3),
    on_draw=lambda g, li, i, n: (setattr(i, "buff", i.buff + 2) if get_card(n).power >= 6 else None) or n)
reg("Shang-Chi, Master of the Rings", "The Ten Rings starts in your hand; unlocking them isn't modelled",
    game_start=lambda g, name: E.add_to_hand(g, "The Ten Rings"))
reg("Shou-Lao the Undying", on_reveal=lambda g, li, i: (lambda jp: jp[1] is not None and setattr(
    jp[1], "buff", jp[1].buff + 2 * getattr(g, "multi_turns", 0)))(prev_played(g, i)))
reg("Silver Sable", on_reveal=lambda g, li, i: (setattr(i, "buff", i.buff + 2), E.opp_future(g, 2)))
reg("Sinister Six", "the EVIL cards aren't modelled, so this is a plain card")
reg("Sir Percy Black Knight", cost_fn=lambda g, n: -max(0, sum(1 for m in g.hand if get_card(m).cost >= 4) - 1))
reg("Speed", ongoing_card=lambda g, sli, src, tli, tgt: getattr(g, "allspent_turns", 0) if tgt is src else 0)


def _noir(g, li, inst):
    for k in range(len(g.deck) - 1, -1, -1):
        g.deck[k] = E.restat(g.deck[k], power=8)
        if sum(c.cost for _, c in allies(g, inst)) == 8 and len(g.lanes[li].mine) < g.lanes[li].capacity:
            E.add_card(g, li, g.deck.pop(k), created=False)
        return


reg("Spider-Man Noir", on_reveal=_noir)
reg("Star-Lord, Master of the Sun", on_reveal=lambda g, li, i: E.energy_next(g, getattr(g, "unspent_turns", 0)))
reg("Stardust", NO_EFFECT)


def _storm_famine(g, li, inst, n):
    if not inst.used and getattr(g, "unspent_streak", 0) + (1 if g.energy > 0 else 0) >= 2:
        inst.used = True
        for c in here(g, li, inst):
            c.buff += 2
        g.hand = [E.restat(m, dpower=2) for m in g.hand]


reg("Storm Horseman of Famine", after_turn=_storm_famine)


def _strange_supreme(g, li, inst, n):
    for j, c in allies(g, inst):
        if c.created:
            inst.buff += raw(g, j, c) + 2
            g.lanes[j].mine.remove(c)
            return


reg("Strange Supreme", after_turn=_strange_supreme)
reg("Sub-Mariner", "Empower isn't modelled, so this is a plain card")
reg("Superior Iron Man", "only the Power doubling is modelled",
    ongoing_card=lambda g, sli, src, tli, tgt: max(0, src.buff) if tgt is src else 0)
reg("Superior Spider-Man", start_of_turn=lambda g, li, i: any(c.buff > 0 for _, c in allies(g)) and setattr(
    g, "energy", g.energy + 1))
reg("Surge", "the repeat after you play it isn't modelled",
    on_reveal=lambda g, li, i: g.deck and g.deck.__setitem__(-1, E.restat(g.deck[-1], dcost=-1, dpower=1)))
reg("Surtur", on_play_other=lambda g, li, i, pl, p: p.d.power + p.buff >= 10 and setattr(i, "buff", i.buff + 2))


@guarded
def _symbiote(g, li, inst):
    others = here(g, li, inst)
    if others:
        c = min(others, key=lambda c: c.cost)
        inst.buff += raw(g, li, c)
        g.lanes[li].mine.remove(c)
        if c.d.on_reveal:
            c.d.on_reveal(g, li, inst)


reg("Symbiote Spider-Man", activate=_symbiote)


def _tarantula(g, li, inst, n):
    mine = max((raw(g, j, c) for j, c in allies(g)), default=-99)
    theirs = max((p for ln in g.lanes for p in ln.opp_cards), default=-99)
    if mine > theirs:
        inst.buff += 1
        for k in rng(g).sample(range(len(g.hand)), min(2, len(g.hand))):
            hand_buff(g, k, dpower=1)


reg("Tarantula", after_turn=_tarantula)
reg("Techno-Organic Virus", "infected cards just lose their abilities",
    on_reveal=lambda g, li, i: ([setattr(c, "silenced", True) for c in here(g, li, i)],
                                E.add_to_hand(g, "Techno-Organic Virus")))


def _ross(g, li, inst, n):
    if sum(ln.opp_played_this_turn for ln in g.lanes) == 0:
        for m in g.deck:
            if get_card(m).power >= 10 and len(g.hand) < E.HAND_LIMIT:
                g.deck.remove(m)
                g.hand.append(m)
                return


reg("Thaddeus Ross", "their unspent Energy is guessed from turns where they play nothing", after_turn=_ross)
THANOS_STONES = ["Mind Stone", "Space Stone", "Time Stone", "Power Stone", "Reality Stone", "Soul Stone"]
reg("Thanos", game_start=lambda g, name: [g.deck.insert(rng(g).randint(0, len(g.deck)), s) for s in THANOS_STONES])
reg("Thanos Fractured Frontier", "Infinity Shots aren't modelled, so this is a plain card")
reg("The Ancient One", "Tao Mandala is played as a plain card",
    on_reveal=lambda g, li, i: E.add_to_hand(g, "Tao Mandala"))
reg("The Fallen One", on_reveal=lambda g, li, i: setattr(g, "max_bonus", raw(g, li, i) - g.turn))


def _thing_fs(g, li, inst, n):
    inst.buff += 2
    ln = g.lanes[li]
    if not inst.used and len(ln.mine) >= ln.capacity:
        k = biggest_enemy(g, li, below=raw(g, li, inst))
        if k is not None:
            inst.used = True
            E.opp_destroy(g, li, k)


reg("The Thing First Steps", after_turn=_thing_fs)


def _toxin(g, li, inst):
    for c in here(g, li, inst):
        g.lanes[li].mine.remove(c)
        E.add_to_hand(g, base_name(c.name))
        inst.buff += 2


reg("Toxin", on_reveal=_toxin)
reg("Vampire Deacon Frost", "the Objective isn't modelled, so this is a plain card")


def _vamp_enchantress(g, li, inst):
    n = len({c.cost for _, c in allies(g)})
    for _ in range(n):
        k = biggest_enemy(g, li)
        if k is None:
            break
        E.opp_afflict(g, li, k, 1)
        inst.buff += 1


reg("Vampire Enchantress", on_reveal=_vamp_enchantress)
reg("Vampire Killmonger", after_turn=lambda g, li, i, n: g.energy <= 0 and E.add_to_hand(g, "Vampiric Spear"))
reg("Venus", "Empower isn't modelled, so this is a plain card")
reg("Victoria Hand", ongoing_card=lambda g, sli, src, tli, tgt: 2 if tgt is not src and tgt.created is False
    and is_created(tgt.name) else 0)


def _viv(g, li, inst):
    if winning(g, li):
        g.hand = [E.restat(n, dpower=1) for n in g.hand]
    else:
        spots = open_lanes(g, (li,))
        if spots:
            E.move(g, inst, li, rng(g).choice(spots))


reg("Viv Vision", start_of_turn=_viv)
reg("War Machine", NO_EFFECT)


def _warlock(g, li, inst):
    for _ in range(max(0, g.energy)):
        if g.hand:
            hand_buff(g, rng(g).randrange(len(g.hand)), dcost=-1)


reg("Warlock", activate=_warlock)
reg("Weapon H", on_discard=lambda g, n: E.add_to_hand(g, E.restat(n, dcost=-2)))
reg("White Widow", on_reveal=lambda g, li, i: E.opp_add(g, li, -4))
reg("Wiccan", on_reveal=lambda g, li, i: getattr(g, "allspent_turns", 0) >= g.turn - 1 and setattr(
    g, "max_bonus", getattr(g, "max_bonus", 0) + 2))
reg("Wilson Fisk", cost_fn=lambda g, n: (3 - get_card(n).cost) if (
    max((raw(g, j, c) for j, c in allies(g)), default=-99)
    > max((p for ln in g.lanes for p in ln.opp_cards), default=-99)) else 0)


def _wolverine_war(g, li, inst, n):
    if not inst.used and raw(g, li, inst) >= 6:
        inst.used = True
        for j in range(3):
            cs = [c for c in g.lanes[j].mine if c.revealed]
            if cs:
                rng(g).choice(cs).buff += 4


reg("Wolverine Horseman of War", after_turn=_wolverine_war)


def _zombie_black_cat(g, name):
    spots = open_lanes(g)
    if spots:
        E.add_card(g, min(spots, key=lambda j: len(g.lanes[j].mine)), name, created=False)


reg("Zombie Black Cat", "the extra discard isn't modelled", on_discard=_zombie_black_cat)
reg("Zombie Blade", after_turn=lambda g, li, i, n: any(get_card(m).on_reveal for m in getattr(g, "played_names", ()))
    and (horde(g, 1), E.opp_future(g, 1)))


def _zombie_marvel(g, li, inst):
    for c in here(g, li, inst):
        if E.destroy(g, li, c):
            inst.buff += 3
    m, t = E.powers(g)
    for j in range(3):
        if j != li and m[j] < t[j] and E.move(g, inst, li, j):
            return


reg("Zombie Captain Marvel", activate=_zombie_marvel)
reg("Zombie Galacti", "the transformation isn't modelled, so this is a plain card")
reg("Zombie Mister Fantastic", on_reveal=lambda g, li, i: horde(g, 2),
    activate=lambda g, li, i: [setattr(c, "buff", c.buff + 1) for _, c in
                               [x for x in allies(g) if x[1].created][:4]])
reg("Zombie Scarlet Witch", on_play_other=lambda g, li, i, pl, p: pl == li and horde(g, 2))


def _zombie_venom(g, li, inst):
    first = next((c for c in g.lanes[li].mine if c is not inst and c.revealed), None)
    if first is not None:
        E.destroy(g, li, first)


reg("Zombie Venom", on_reveal=_zombie_venom, on_ally_destroyed=lambda g, li, i, dl, d: horde(g, 3))


# ---------------------------------------------------------------------------
# Created cards the abilities above make
# ---------------------------------------------------------------------------

def _named(g, name):
    return [(j, c) for j, ln in enumerate(g.lanes) for c in ln.mine if base_name(c.name) == name]


reg("Mjolnir", on_reveal=lambda g, li, i: [setattr(c, "buff", c.buff + 7) for _, c in _named(g, "Thor")])
reg("Stormbreaker", on_reveal=lambda g, li, i: [setattr(c, "buff", c.buff + c.d.power + c.buff)
                                                for _, c in _named(g, "Beta Ray Bill")])
reg("Sword of Fu Xi", ongoing_card=lambda g, sli, src, tli, tgt:
    8 if tli == sli and base_name(tgt.name) == "Lin Lie Iron Fist" else 0)
reg("Cap's Shield", flags=frozenset({"indestructible", "created"}))
reg("Ice Cube", start_of_turn=lambda g, li, i: (setattr(g, "energy", g.energy + 1),
                                                len(g.lanes[li].mine) >= g.lanes[li].capacity and E.destroy(g, li, i)))
reg("Flames of the Faltine", on_reveal=lambda g, li, i: (lambda k: k is not None and E.opp_afflict(g, li, k, 3))(
    biggest_enemy(g, li)))
reg("The Ten Rings", on_reveal=lambda g, li, i: (lambda cs: cs and setattr(cs[0], "buff", cs[0].buff + 1))(here(g, li, i)))
reg("Vampiric Spear", on_reveal=lambda g, li, i: ([setattr(c, "buff", c.buff + 2) for _, c in _named(g, "Vampire Killmonger")],
                                                  E.opp_future(g, 2)))
reg("DoomBot 2099", ongoing_card=lambda g, sli, src, tli, tgt:
    1 if tgt is not src and (base_name(tgt.name).startswith("DoomBot") or base_name(tgt.name).startswith("Doctor Doom"))
    else 0)
reg("Tao Mandala", "its text copying isn't modelled")
reg("The Grand Design", "its cost reduction isn't modelled", on_reveal=lambda g, li, i: [
    setattr(cs[0], "buff", cs[0].buff + 5) for j in range(3) if j != li
    for cs in [[c for c in g.lanes[j].mine if c.revealed]] if cs])


def _merge_here(g, li, inst):
    others = here(g, li, inst)
    if others:
        t = rng(g).choice(others)
        t.buff += raw(g, li, inst)
        g.lanes[li].mine.remove(inst)


reg("SP//dr", on_reveal=_merge_here)
reg("Ultron Mind Stone", flags=frozenset({"wong"}))
reg("Ultron Power Stone", on_reveal=lambda g, li, i: [setattr(c, "buff", c.buff + c.d.power + c.buff)
                                                      for _, c in _named(g, "Infinity Ultron")])
reg("Ultron Reality Stone", on_reveal=lambda g, li, i: [E.add_card(g, li, "Drone", raw(g, j, c))
                                                        for j, c in _named(g, "Infinity Ultron")[:1]])


def _soul_stone(g, li, inst):
    for j in range(3):
        ln = g.lanes[j]
        if len(ln.mine) >= ln.capacity:
            rng(g).choice(ln.mine).buff += 3


reg("Ultron Soul Stone", on_reveal=_soul_stone)
reg("Ultron Space Stone", on_reveal=lambda g, li, i: [E.opp_move(g, li, smallest_enemy(g, li), j)
                                                      for j, _ in _named(g, "Infinity Ultron")[:1]
                                                      if g.lanes[li].opp_cards])
reg("Ultron Time Stone", on_reveal=_dragon_lord)


def _draw_named(g, pred, n=1):
    for _ in range(n):
        m = next((x for x in reversed(g.deck) if pred(x)), None)
        if m is None or len(g.hand) >= E.HAND_LIMIT:
            return
        g.deck.remove(m)
        g.hand.append(m)


reg("Mind Stone", on_reveal=lambda g, li, i: _draw_named(g, lambda x: x in THANOS_STONES, 2))
reg("Space Stone", on_reveal=lambda g, li, i: _draw_named(g, lambda x: base_name(x) == "Thanos"))
reg("Time Stone", on_reveal=lambda g, li, i: (_draw(g), setattr(g, "hand", [
    E.restat(n, dcost=-1) if base_name(n) == "Thanos" else n for n in g.hand])))


def _power_stone(g, sli, src, tli, tgt):
    played = {base_name(c.name) for _, c in allies(g)}
    return 10 if base_name(tgt.name) == "Thanos" and all(s in played for s in THANOS_STONES) else 0


reg("Power Stone", ongoing_card=_power_stone)
reg("Reality Stone", "the new location is unknown")
reg("Soul Stone", on_reveal=lambda g, li, i: _draw(g))


def _if_opp_here(fn):
    def on_reveal(g, li, inst):
        if g.lanes[li].opp_played_this_turn or opp_this_turn(g, li):
            fn(g, li, inst)
    return on_reveal


reg("Drax - Guardians of the Galaxy", on_reveal=_if_opp_here(lambda g, li, i: setattr(i, "buff", i.buff + i.d.power + i.buff)))
reg("Gamora - Guardians of the Galaxy", on_reveal=_if_opp_here(
    lambda g, li, i: (lambda k: k is not None and E.opp_destroy(g, li, k))(smallest_enemy(g, li))))
reg("Groot - Guardians of the Galaxy", on_reveal=lambda g, li, i: (
    not (g.lanes[li].opp_played_this_turn or opp_this_turn(g, li)) and g.hand
    and E.discard(g, rng(g).choice(g.hand))))
reg("Mantis - Guardians of the Galaxy", on_reveal=_if_opp_here(lambda g, li, i: setattr(g, "hand", [
    E.restat(n, dcost=-2) if base_name(n) in GUARDIANS else n for n in g.hand])))
reg("Rocket Raccoon - Guardians of the Galaxy", on_reveal=_if_opp_here(
    lambda g, li, i: E.add_to_hand(g, E.restat(rng(g).choice(GUARDIANS), dpower=2))))
reg("Starlord - Guardians of the Galaxy", on_reveal=_if_opp_here(lambda g, li, i: (
    setattr(g, "hand", [E.restat(n, dpower=1) if base_name(n) in GUARDIANS else n for n in g.hand]),
    [setattr(c, "buff", c.buff + 1) for _, c in allies(g, i) if base_name(c.name) in GUARDIANS])))
reg("Grapple Arrow", "the move isn't modelled")
reg("Snowguard Hawk", NO_EFFECT)
reg("Snowguard Bear", NO_EFFECT)


# ---------------------------------------------------------------------------
# Moving cards (Moveable cards are moved when the move clearly helps)
# ---------------------------------------------------------------------------

def _mary_jane(g, li, inst, n):
    orders = {o for t, o, _ in getattr(g, "moved_log", ()) if t == g.turn}
    for _, c in allies(g, inst):
        if c.order in orders:
            c.buff += 1


reg("Mary Jane", after_turn=_mary_jane)


def _silk_play(g, li, inst, played_li, played):
    if played_li == li:
        spots = open_lanes(g, (li,))
        if spots:
            E.move(g, inst, li, rng(g).choice(spots))


def _silk_eot(g, li, inst, n):
    if g.lanes[li].opp_played_this_turn:
        _silk_play(g, li, inst, li, None)


reg("Silk", on_play_other=_silk_play, after_turn=_silk_eot)


def _xorn_play(g, li, inst, played_li, played):
    if played_li == li and played.cost in (3, 4):
        spots = open_lanes(g, (li,))
        if spots:
            E.move(g, played, li, rng(g).choice(spots))


def _xorn_eot(g, li, inst, n):
    ln = g.lanes[li]
    for k in range(len(ln.opp_cards) - 1, len(ln.opp_cards) - 1 - ln.opp_played_this_turn, -1):
        if k >= 0 and 3 <= ln.opp_cards[k] <= 7:
            E.opp_move(g, li, k, rng(g).choice([j for j in range(3) if j != li]))


reg("Xorn", "their 3- and 4-Cost cards are guessed from Power (3 to 7)",
    on_play_other=_xorn_play, after_turn=_xorn_eot)


def _selene_famine(g, li, inst, n):
    if not inst.used and sum(1 for _, c in allies(g, inst) if not c.d.text.strip()) >= 3:
        inst.used = True
        k = biggest_enemy(g, li)
        if k is not None:
            E.opp_afflict(g, li, k, 5)
            inst.buff += 5


reg("Selene Horseman of Famine", after_turn=_selene_famine)


def _polaris_pest(g, li, inst, n):
    total = sum(getattr(g, "opp_aff", (0, 0, 0))) + sum(-c.buff for _, c in allies(g) if c.buff < 0)
    if not inst.used and total >= 5:
        inst.used = True
        _dragon_lord(g, li, inst)


reg("Polaris Horseman of Pestilence", after_turn=_polaris_pest)


@guarded
def _stryfe(g, li, inst, n):
    if not inst.used and getattr(g, "reveals_played", 0) >= 3:
        inst.used = True
        cands = [m for m in g.hand if get_card(m).on_reveal]
        if cands:
            get_card(max(cands, key=lambda m: get_card(m).cost)).on_reveal(g, li, inst)


reg("Stryfe", "counts every On Reveal card you play this game", after_turn=_stryfe)


def _sabah_nur(g, li, inst, n):
    if not inst.used and all(len([c for c in ln.mine if c.revealed]) >= 2 for ln in g.lanes):
        inst.used = True
        inst.buff += 3


reg("En Sabah Nur", "becomes an 8-Power card when the Objective is met", after_turn=_sabah_nur)


def _punk(g, s, d, inst):
    k = biggest_enemy(g, d)
    if k is not None:
        E.opp_afflict(g, d, k, 2)
        inst.buff += 2


reg("Spider-Punk", on_move=_punk)
reg("Spider-Man Brand New Day", on_move=lambda g, s, d, i: (lambda cs: cs and setattr(cs[0], "buff", cs[0].buff + 1))(
    [c for c in g.lanes[d].mine if c is not i]))


def _redwing(g, s, d, inst):
    if not inst.used:
        inst.used = True
        if g.hand and len(g.lanes[s].mine) < g.lanes[s].capacity:
            m = max(g.hand, key=lambda x: get_card(x).power)
            g.hand.remove(m)
            E.add_card(g, s, m, created=False)


reg("Redwing", "moves the turn after it's played, when that helps", on_move=_redwing,
    flags=frozenset({"moveable_once"}))


def _sparky(g, li, inst):
    log = getattr(g, "moved_log", ())
    if log:
        _, order, src = log[-1]
        for j, c in allies(g):
            if c.order == order:
                c.buff += 2
                E.move(g, c, j, src)
                return


reg("Sparky", activate=_sparky)


def _aunt_may(g, li, inst, n):
    if getattr(g, "vol_move_turn", None) == g.turn:
        for k, m in enumerate(g.hand):
            if get_card(m).move_limit:
                hand_buff(g, k, dcost=-1, dpower=2)
                return


reg("Aunt May", after_turn=_aunt_may)
reg("Vibranium", flags=frozenset({"indestructible"}))
reg("Djinn", on_reveal=lambda g, li, i: E.energy_next(g, 2))
