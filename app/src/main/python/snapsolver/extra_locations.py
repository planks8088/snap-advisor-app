"""Location effects written one by one, for locations whose text is too specific
for the patterns in abilities.parse_location.

The opponent is only known as card powers, so their side is handled where it
can be (destroying, moving, adding Power) and estimated otherwise; `approx`
says how a location was simplified.
"""
from . import engine as E
from .cards import get_card, base_name

LOC_EXTRA: dict = {}
NO_EFFECT = "its effect doesn't change Power, so it's treated as a blank location"


def loc(name, approx="", **hooks):
    if approx:
        hooks["approx"] = approx
    LOC_EXTRA[name] = hooks


def rng(g):
    return E.rng_of(g)


def raw(g, li, c):
    return E.card_power_raw(g, li, c)


def mine(g, li):
    return [c for c in g.lanes[li].mine if c.revealed]


def after_turn(n, fn):
    """'After turn N' effects."""
    def end_of_turn(g, li):
        if g.turn == n:
            fn(g, li)
    return end_of_turn


def reveal_turn(fn):
    """'After this turn': the turn this location is revealed (left 1, middle 2, right 3)."""
    def end_of_turn(g, li):
        if g.turn == li + 1:
            fn(g, li)
    return end_of_turn


def once(key, fn):
    """Effects on 'the next card you play here' or 'the first to...'."""
    def hook(g, li, *a):
        done = getattr(g, "loc_done", frozenset())
        if (key, li) in done:
            return None
        g.loc_done = done | {(key, li)}
        return fn(g, li, *a)
    return hook


def done(g, key, li):
    return (key, li) in getattr(g, "loc_done", frozenset())


def winning(g, li):
    m, t = E.powers(g)
    return m[li] > t[li]


def losing(g, li):
    m, t = E.powers(g)
    return m[li] < t[li]


def open_lanes(g, exclude=()):
    return [j for j in range(3) if j not in exclude and len(g.lanes[j].mine) < g.lanes[j].capacity
            and j not in getattr(g, "dead", ())]


def opp_energy(g, turn, delta):
    g.opp_energy_mods = tuple(getattr(g, "opp_energy_mods", ())) + ((turn, delta),)


def token(cost):
    from .extra import token as t
    return t(cost)


def horde(g, n):
    from .extra import horde as h
    return h(g, n)


def _draw(g, n=1):
    for _ in range(n):
        if g.deck and len(g.hand) < E.HAND_LIMIT:
            g.hand.append(g.deck.pop())


def _shuffle_in(g, name, n):
    for _ in range(n):
        g.deck.insert(rng(g).randint(0, len(g.deck)), name)


def _is_created(name):
    from .extra import is_created
    return is_created(name)


# ---------------------------------------------------------------------------
# After you play a card here
# ---------------------------------------------------------------------------

def _altar(g, li, inst):
    if E.destroy(g, li, inst):
        E.energy_next(g, 2)


loc("Altar of Death", on_play=_altar)
loc("Death's Domain", on_play=lambda g, li, i: E.destroy(g, li, i))
loc("Danger Room", on_play=lambda g, li, i: rng(g).random() < 0.25 and E.destroy(g, li, i))
loc("Cloning Vats", on_play=lambda g, li, i: E.add_to_hand(g, base_name(i.name)))


def _lukes_bar(g, li, inst):
    if inst in g.lanes[li].mine:
        g.lanes[li].mine.remove(inst)
        E.add_to_hand(g, base_name(inst.name))


loc("Luke's Bar", "the card returns before its On Reveal happens", on_play=_lukes_bar)
loc("Machineworld", "the copy in their hand is treated as a slightly stronger card for them",
    on_play=lambda g, li, i: E.opp_future(g, -1))
loc("Noor Dimension", on_play=lambda g, li, i: E.add_to_hand(g, "Djinn"))
loc("Orchis Forge", on_play=lambda g, li, i: E.add_to_hand(g, "Sentinel"))
loc("Lechuguilla", on_play=lambda g, li, i: _shuffle_in(g, "Rock", 3))
loc("Vibranium Mines", on_play=lambda g, li, i: _shuffle_in(g, "Vibranium", 3))
loc("Hotel Inferno", "banishing their top card is treated as a slightly weaker card for them",
    on_play=lambda g, li, i: E.opp_future(g, 0, 1))


def _bar_sinister(g, li, inst):
    while len(g.lanes[li].mine) < g.lanes[li].capacity:
        if E.add_card(g, li, base_name(inst.name)) is None:
            break


loc("Bar Sinister", on_play=_bar_sinister)


def _sinister_london(g, li, inst):
    spots = open_lanes(g, (li,))
    if spots:
        E.add_card(g, rng(g).choice(spots), base_name(inst.name))


loc("Sinister London", on_play=_sinister_london)


def _spider_island(g, li, inst):
    spots = open_lanes(g, (li,))
    if spots:
        E.move(g, inst, li, rng(g).choice(spots))


loc("Spider Island", on_play=_spider_island)


def _quantum_tunnel(g, li, inst):
    if g.deck and inst in g.lanes[li].mine:
        n = g.deck.pop(rng(g).randrange(len(g.deck)))
        g.lanes[li].mine.remove(inst)
        g.deck.insert(rng(g).randint(0, len(g.deck)), base_name(inst.name))
        E.add_card(g, li, n, created=False)


loc("Quantum Tunnel", "the swapped-in card doesn't use its On Reveal", on_play=_quantum_tunnel)


def _tarnax(g, li, inst):
    k = g.lanes[li].mine.index(inst)
    g.lanes[li].mine[k] = E.CardInst(token(inst.cost), turn_played=inst.turn_played, order=inst.order)


loc("Tarnax IV", "cards transform into an average card of the same Cost", on_play=_tarnax)
loc("Undead Metropolis", "the Zombie Horde appears at a random location", on_play=lambda g, li, i: horde(g, 1))


def _feast(g, li, inst):
    E.energy_next(g, 1)
    opp_energy(g, g.turn + 1, 1)


loc("F.E.A.S.T.", on_play=_feast)
loc("Josie's", on_play=lambda g, li, i: getattr(g, "played_counts", (0, 0, 0))[li] >= 2 and setattr(i, "buff", i.buff + 2))


# "The next card you play here..."

def _aunt_mays(g, li, inst):
    inst.buff += 3
    spots = open_lanes(g, (li,))
    if spots:
        E.move(g, inst, li, rng(g).choice(spots))


loc("Aunt May's", on_play=once("aunt", _aunt_mays))


def _castle_zemo(g, li, inst):
    if E.opp_add(g, li, raw(g, li, inst)):
        g.lanes[li].mine.remove(inst)


loc("Castle Zemo", "only your own next card is switched", on_play=once("zemo", _castle_zemo))
loc("Vormir", "only your own next card is destroyed", on_play=once("vormir", lambda g, li, i: E.destroy(g, li, i)))


def _black_vortex(g, li, inst):
    k = g.lanes[li].mine.index(inst)
    g.lanes[li].mine[k] = E.CardInst(token(6), turn_played=inst.turn_played, order=inst.order)


loc("Black Vortex", "the random 6-Cost card is an average one", on_play=once("vortex", _black_vortex))


def _krakoa(g, li, inst):
    if g.deck:
        g.deck[-1] = E.restat(g.deck[-1], dpower=max(0, raw(g, li, inst)))


loc("Krakoa", on_play=once("krakoa", _krakoa))
loc("Otto's Lab", "the pulled card is an average 2-Power card",
    on_play=once("otto", lambda g, li, i: E.opp_add(g, li, 2)))


def _asteroid_m(g, li, played_li, inst):
    if played_li != li and inst.cost in (3, 4):
        E.move(g, inst, played_li, li)


loc("Asteroid M", on_play_any=_asteroid_m)


# ---------------------------------------------------------------------------
# Rules while the location is in play
# ---------------------------------------------------------------------------

loc("Wakanda", no_destroy=True)
loc("Island Prison", no_move=True)
loc("Tokyo 2099", no_discard=True)
loc("Cancun", no_count=True)
loc("Mount Vesuvius", flags=frozenset({"no_late_retreat"}))
loc("Morag", flags=frozenset({"morag"}))
loc("Brooklyn Bridge", "only your own plays are limited",
    can_play=lambda g, li, nm: nm is None or getattr(g, "lane_turns", (0, 0, 0))[li] != g.turn - 1)
loc("Fisk Tower", on_move_here=lambda g, li, i: setattr(i, "buff", i.buff - 4))
loc("K'un-Lun", on_move_here=lambda g, li, i: setattr(i, "buff", i.buff + 2))
loc("Panoptichron", "only your created cards get the bonus",
    card_bonus=lambda g, li, i: 2 if i.created or _is_created(i.name) else 0)
loc("Washington D.C.", "Cards here with no abilities have +3 Power",
    card_bonus=lambda g, li, i: 3 if not (i.d.text or "").strip() else 0)
loc("Smithsonian Museum", card_bonus=lambda g, li, i: sum(1 for c in mine(g, li) if "Ongoing" in (c.d.text or "")))
loc("Hospice", "only your own cards' changes are doubled", card_bonus=lambda g, li, i: i.buff)


def _nexus(g, li):
    m, t = E.raw_powers(g, li)
    return [m if j != li else 0 for j in range(3)], [t if j != li else 0 for j in range(3)]


loc("The Nexus", global_bonus=_nexus)


def _clubhouse(g, li):
    me, them = [0, 0, 0], [0, 0, 0]
    ln = g.lanes[li]
    if len(ln.mine) >= ln.capacity:
        me = [len(mine(g, j)) if j != li else 0 for j in range(3)]
    if len(ln.opp_cards) >= ln.capacity:
        them = [len(g.lanes[j].opp_cards) if j != li else 0 for j in range(3)]
    return me, them


loc("Clubhouse", global_bonus=_clubhouse)


# Costs and Energy

loc("Elysium", global_cost=lambda g, li, nm: -1,
    start_of_turn=lambda g, li: opp_energy(g, g.turn, 1))
loc("Titan", "only your own 6-Cost cards", global_cost=lambda g, li, nm: -1 if get_card(nm).cost == 6 else 0)
loc("Utopia", "only your own cards", global_cost=lambda g, li, nm: -1 if get_card(nm).cost in (3, 4) else 0)
loc("The Sandbar", "only your own created cards",
    global_cost=lambda g, li, nm: 1 if _is_created(nm) and get_card(nm).cost < 6 else 0)
loc("Dream Dimension", global_cost=lambda g, li, nm: 1 if g.turn == 5 and get_card(nm).cost < 6 else 0,
    start_of_turn=lambda g, li: g.turn == 5 and opp_energy(g, 5, -1))
loc("Fractured Frontier", global_cost=lambda g, li, nm: -2 if g.hand and nm == g.hand[-1] else 0,
    start_of_turn=lambda g, li: opp_energy(g, g.turn, 1))


def _energy_if(cond):
    def start(g, li):
        if cond(g, li):
            g.energy += 1
    return start


loc("Reed's Lab", "only your side is checked",
    start_of_turn=_energy_if(lambda g, li: len(g.lanes[li].mine) >= g.lanes[li].capacity))
loc("Star Brand Crater", "only your side is checked",
    start_of_turn=_energy_if(lambda g, li: E.powers(g)[0][li] >= 10))
loc("The Superflow", "only your side is checked", start_of_turn=_energy_if(lambda g, li: not g.lanes[li].mine))


def _castle_blackstone(g, li):
    m, t = E.powers(g)
    if m[li] > t[li]:
        g.energy += 1
    elif t[li] > m[li]:
        opp_energy(g, g.turn, 1)


loc("Castle Blackstone", start_of_turn=_castle_blackstone)


def _parker(g, li):
    if g.turn == li + 1:
        g.energy += 2


loc("Parker Industries", start_of_turn=_parker, flags=frozenset({"parker"}))


def _sakaar_gp(g, li):
    m, t = E.powers(g)
    if m[li] > t[li]:
        g.max_bonus = getattr(g, "max_bonus", 0) + 1
    elif t[li] > m[li]:
        for turn in range(g.turn + 1, g.last_turn + 1):
            opp_energy(g, turn, 1)


loc("Sakaar Grand Prix", end_of_turn=after_turn(4, _sakaar_gp))


def _white_hot_room(g, li):
    ln = g.lanes[li]
    if done(g, "whr", li):
        return
    if len(ln.mine) >= ln.capacity:
        g.loc_done = getattr(g, "loc_done", frozenset()) | {("whr", li)}
        g.max_bonus = getattr(g, "max_bonus", 0) + 3
    elif len(ln.opp_cards) >= ln.capacity:
        g.loc_done = getattr(g, "loc_done", frozenset()) | {("whr", li)}
        for turn in range(g.turn + 1, g.last_turn + 1):
            opp_energy(g, turn, 3)


loc("White Hot Room", end_of_turn=_white_hot_room)


# ---------------------------------------------------------------------------
# End of Turn / After turn N
# ---------------------------------------------------------------------------

def _lowest_here(g, li, bonus):
    vals = [(raw(g, li, c), "me", c) for c in mine(g, li)] + [
        (p, "opp", k) for k, p in enumerate(g.lanes[li].opp_cards)]
    if not vals:
        return
    low = min(v[0] for v in vals)
    for v, side, x in vals:
        if v == low:
            if side == "me":
                x.buff += bonus
            else:
                g.lanes[li].opp_cards[x] += bonus


loc("Boardwalk", end_of_turn=lambda g, li: _lowest_here(g, li, 1))


def _madripoor(g, li):
    cs = mine(g, li)
    if cs:
        top = max(c.cost for c in cs)
        for c in cs:
            if c.cost == top:
                c.buff += 2
    opp = g.lanes[li].opp_cards
    if opp:
        opp[opp.index(max(opp))] += 2


loc("Madripoor", "their highest-Cost card is guessed as their strongest", end_of_turn=_madripoor)


def _mosh_pit(g, li):
    for c in g.lanes[li].mine[:2]:
        c.buff += 1
    opp = g.lanes[li].opp_cards
    for k in range(min(2, len(opp))):
        opp[k] += 1


loc("Mosh Pit", end_of_turn=_mosh_pit)


def _yggdrasil(g, li):
    j = rng(g).choice([k for k in range(3) if k != li])
    for c in mine(g, j):
        c.buff += 1
    g.lanes[j].opp_cards = [p + 1 for p in g.lanes[j].opp_cards]


loc("Yggdrasil", end_of_turn=_yggdrasil)


def _ta_lo(g, li):
    if g.hand:
        k = rng(g).randrange(len(g.hand))
        g.hand[k] = E.restat(g.hand[k], dpower=1)
    E.opp_future(g, -1)


loc("Ta Lo", "their buffed card is treated as a slightly stronger card for them", end_of_turn=_ta_lo)


def _stark_island(g, li):
    if g.hand:
        k = rng(g).randrange(len(g.hand))
        g.hand[k] = E.restat(g.hand[k], dcost=-1)
    E.opp_future(g, -1)


loc("Stark Island", "their cheaper card is treated as a slightly stronger card for them", end_of_turn=_stark_island)
loc("Pyramid of Rama-Tut", "only your side gets Rocks",
    end_of_turn=lambda g, li: not g.lanes[li].mine and E.add_to_hand(g, E.restat("Rock", power=3)))
loc("The Deadlands", "only your Zombie Horde grows", end_of_turn=lambda g, li: horde(g, 1))


def _warrior_falls(g, li):
    vals = [(raw(g, li, c), "me", c) for c in mine(g, li)] + [
        (p, "opp", k) for k, p in enumerate(g.lanes[li].opp_cards)]
    if len(vals) < 2:
        return
    low = min(v[0] for v in vals)
    for v, side, x in vals:
        if v == low and side == "me":
            E.destroy(g, li, x)
    for k in range(len(g.lanes[li].opp_cards) - 1, -1, -1):
        if g.lanes[li].opp_cards[k] == low:
            E.opp_destroy(g, li, k)


loc("Warrior Falls", end_of_turn=_warrior_falls)


def _rickety(g, li):
    ln = g.lanes[li]
    if len(ln.mine) + len(ln.opp_cards) > 1:
        for c in list(ln.mine):
            E.destroy(g, li, c)
        E.opp_destroy_all(g, li)


loc("Rickety Bridge", end_of_turn=_rickety)


def _collapsed_mine_fill(g, li):
    if g.turn == li + 1:   # the turn it's revealed
        while len(g.lanes[li].mine) < g.lanes[li].capacity:
            if E.add_card(g, li, "Rock") is None:
                break
        while len(g.lanes[li].opp_cards) < g.lanes[li].capacity:
            g.lanes[li].opp_cards.append(0)


def _collapsed_mine(g, li):
    if sum(getattr(g, "played_counts", (1, 1, 1))) == 0:   # you skipped a turn
        for c in [c for c in g.lanes[li].mine if base_name(c.name) == "Rock"]:
            E.destroy(g, li, c)


loc("Collapsed Mine", "their Rocks stay", start_of_turn=_collapsed_mine_fill, end_of_turn=_collapsed_mine)


def _stark_industries(g, li):
    targets = [("me", c) for c in mine(g, li)] + [("opp", k) for k in range(len(g.lanes[li].opp_cards))]
    for _ in range(8 if targets else 0):
        side, x = rng(g).choice(targets)
        if side == "me":
            x.buff += 1
        else:
            g.lanes[li].opp_cards[x] += 1


loc("Stark Industries", end_of_turn=after_turn(4, _stark_industries))


def _rocket_pad(g, li):
    m, t = E.powers(g)
    if m[li] > t[li]:
        for c in mine(g, li):
            c.buff += 1
    elif t[li] > m[li]:
        g.lanes[li].opp_cards = [p + 1 for p in g.lanes[li].opp_cards]


loc("Rocket Pad", end_of_turn=after_turn(4, _rocket_pad))


def _hala(g, li):
    m, t = E.powers(g)
    if m[li] < t[li]:
        for c in list(g.lanes[li].mine):
            E.destroy(g, li, c)
    elif t[li] < m[li]:
        E.opp_destroy_all(g, li)


loc("Hala", end_of_turn=after_turn(4, _hala))


def _genosha(g, li):
    cs = mine(g, li)
    if cs:
        keep = max(cs, key=lambda c: c.cost)
        for c in cs:
            if c is not keep:
                E.destroy(g, li, c)
    opp = g.lanes[li].opp_cards
    if opp:
        top = opp.index(max(opp))
        for k in range(len(opp) - 1, -1, -1):
            if k != top:
                E.opp_destroy(g, li, k)


loc("Genosha", "their highest-Cost card is guessed as their strongest", end_of_turn=after_turn(5, _genosha))


def _essex(g, li):
    cs = mine(g, li)
    if len(cs) >= 2:
        victim = rng(g).choice(cs)
        pw = raw(g, li, victim)
        if E.destroy(g, li, victim):
            rest = [c for c in mine(g, li)]
            for k, c in enumerate(rest):
                c.buff += pw // len(rest) + (1 if k < pw % len(rest) else 0)
    opp = g.lanes[li].opp_cards
    if len(opp) >= 2:
        pw = E.opp_destroy(g, li, rng(g).randrange(len(opp)))
        for k in range(len(opp)):
            opp[k] += pw // len(opp) + (1 if k < pw % len(opp) else 0)


loc("Essex's Lab", end_of_turn=after_turn(4, _essex))


def _eternals_ark(g, li):
    g.flooded = dict(getattr(g, "flooded", None) or {})
    for j in range(3):
        if j != li:
            g.flooded[j] = g.turn + 1


loc("Eternals' Ark", end_of_turn=after_turn(5, _eternals_ark))


def _eternity_range(g, li):
    m, t = E.powers(g)
    if m[li] < t[li]:
        E.add_card(g, li, "Rock")
    elif t[li] < m[li]:
        E.opp_add(g, li, 0)


loc("Eternity Range", end_of_turn=after_turn(3, _eternity_range))


def _oscorp(g, li):
    ln = g.lanes[li]
    theirs = [raw(g, li, c) for c in mine(g, li)]
    ours = list(ln.opp_cards)
    ln.mine = []
    ln.opp_cards = theirs
    for pw in ours:
        E.add_card(g, li, token(3), pw)


loc("Oscorp Tower", "their cards come over as plain cards", end_of_turn=after_turn(3, _oscorp))


def _gamma_lab(g, li):
    ln = g.lanes[li]
    ln.mine = [E.CardInst("Hulk", turn_played=c.turn_played, order=c.order) for c in ln.mine]
    hulk = get_card("Hulk").power
    ln.opp_cards = [hulk for _ in ln.opp_cards]


loc("Gamma Lab", end_of_turn=after_turn(3, _gamma_lab))


def _merge_all(g, li):
    ln = g.lanes[li]
    cs = mine(g, li)
    if len(cs) >= 2:
        total = sum(raw(g, li, c) for c in cs)
        ln.mine = [c for c in ln.mine if c not in cs]
        E.add_card(g, li, "Symbiote", total)
    if len(ln.opp_cards) >= 2:
        ln.opp_cards = [sum(ln.opp_cards)]


loc("Klyntar", "After turn 4, merge allies here into a Symbiote", end_of_turn=after_turn(4, _merge_all))


def _our_lady(g, li):
    ln = g.lanes[li]
    if len(mine(g, li)) >= ln.capacity:
        total = sum(raw(g, li, c) for c in mine(g, li))
        ln.mine = []
        E.add_card(g, li, "Symbiote", total)
    if len(ln.opp_cards) >= ln.capacity:
        ln.opp_cards = [sum(ln.opp_cards)]


loc("Our Lady of Saints", end_of_turn=_our_lady)


def _asgard(g, li):
    m, t = E.powers(g)
    if m[li] > t[li]:
        _draw(g, 2)
    elif t[li] > m[li]:
        E.opp_future(g, -1, -1)


loc("Asgard", "their extra cards are treated as slightly stronger cards for them", end_of_turn=after_turn(4, _asgard))


def _asgard_besieged(g, li):
    m, t = E.powers(g)
    if m[li] > t[li]:
        E.add_card(g, li, "Destroyer")
    elif t[li] > m[li]:
        E.opp_add(g, li, get_card("Destroyer").power)


loc("Asgard Besieged", end_of_turn=after_turn(3, _asgard_besieged))


def _attilan(g, li):
    g.deck = g.deck + g.hand
    g.hand = []
    rng(g).shuffle(g.deck)
    _draw(g, 3)


loc("Attilan", end_of_turn=after_turn(3, _attilan))


def _cave_dragon(g, li):
    E.add_card(g, li, token(rng(g).choice((5, 6))))
    E.opp_add(g, li, get_card(token(rng(g).choice((5, 6)))).power)


loc("Cave of The Dragon", "the random cards are average 5- and 6-Cost cards", end_of_turn=after_turn(4, _cave_dragon))


def _x_mansion(g, li):
    E.add_card(g, li, token(rng(g).randint(1, 6)))
    E.opp_add(g, li, get_card(token(rng(g).randint(1, 6))).power)


loc("X-Mansion", "the random cards are average cards", end_of_turn=after_turn(3, _x_mansion))
loc("Celestial Circuit", end_of_turn=after_turn(4, lambda g, li: E.powers(g)[0][li] >= 12 and setattr(
    g, "hand", [E.restat(n, dcost=-1) for n in g.hand])))


def _put_from_hand(g, li):
    if g.hand and len(g.lanes[li].mine) < g.lanes[li].capacity:
        n = rng(g).choice(g.hand)
        g.hand.remove(n)
        E.add_card(g, li, n, created=False)
    E.opp_add(g, li, get_card(token(rng(g).randint(2, 5))).power)


loc("Grand Central", "their card is an average card", end_of_turn=after_turn(5, _put_from_hand))
loc("Sakaar", "their card is an average card", end_of_turn=reveal_turn(_put_from_hand))


def _astral_plane(g, li):
    if g.hand:
        E.add_card(g, li, base_name(rng(g).choice(g.hand)), 0)
    E.opp_add(g, li, 0)


loc("Astral Plane", end_of_turn=reveal_turn(_astral_plane))


def _strange_academy(g, li):
    others = [j for j in range(3) if j != li]
    for c in list(g.lanes[li].mine):
        E.move(g, c, li, rng(g).choice(others))
    for k in range(len(g.lanes[li].opp_cards) - 1, -1, -1):
        E.opp_move(g, li, k, rng(g).choice(others))


loc("Strange Academy", end_of_turn=after_turn(5, _strange_academy))


def _bifrost(g, li):
    for j in (1, 0):
        for c in list(g.lanes[j].mine):
            E.move(g, c, j, j + 1)
        for k in range(len(g.lanes[j].opp_cards) - 1, -1, -1):
            E.opp_move(g, j, k, j + 1)


loc("The Bifrost", end_of_turn=after_turn(4, _bifrost))


def _starlight(g, li):
    g.lanes[0], g.lanes[2] = g.lanes[2], g.lanes[0]


loc("Starlight Citadel", "the swap is treated as left and right trading places", end_of_turn=after_turn(4, _starlight))


def _ruin(g, li):
    from .locations import get_location
    j = rng(g).randrange(3)
    g.lanes[j].loc, g.lanes[j].ld = "Ruins", get_location("Ruins")


loc("Los Diablos Base", end_of_turn=after_turn(3, _ruin))


def _mirror(g, li):
    j = rng(g).choice([k for k in range(3) if k != li])
    g.lanes[li].loc, g.lanes[li].ld = g.lanes[j].loc, g.lanes[j].ld


loc("Mirror Dimension", end_of_turn=after_turn(3, _mirror))


def _valhalla(g, li):
    for c in mine(g, li):
        if c.d.on_reveal and not c.silenced and c in g.lanes[li].mine:
            c.d.on_reveal(g, li, c)


loc("Valhalla", "only your On Reveals repeat (theirs are unknown)", end_of_turn=after_turn(4, _valhalla))


def _valley(g, li):
    for n, pw, _, _ in getattr(g, "destroyed_cards", ()):
        if E.add_card(g, li, base_name(n), created=False) is None:
            break
    g.destroyed_cards = ()


loc("Valley Of The Hand", end_of_turn=after_turn(5, _valley))


def _survivors(g, li):
    if winning(g, li):
        _draw(g)
    else:
        horde(g, 2)


loc("Survivors' Camp", "only your side is checked", end_of_turn=after_turn(4, _survivors))


def _abbey(g, li):
    if not done(g, "abbey", li) and len(g.lanes[li].mine) == 2:
        g.loc_done = getattr(g, "loc_done", frozenset()) | {("abbey", li)}
        _draw(g)


loc("The Abbey", "only your side is checked", end_of_turn=_abbey)


def _raft(g, li):
    if not done(g, "raft", li) and len(g.lanes[li].mine) >= g.lanes[li].capacity:
        g.loc_done = getattr(g, "loc_done", frozenset()) | {("raft", li)}
        E.add_to_hand(g, E.restat(token(6), cost=0))


loc("The Raft", "only your side is checked; the 6-Cost card is an average one", end_of_turn=_raft)


def _sacred(g, li):
    if not done(g, "sacred", li) and len(g.lanes[li].mine) >= g.lanes[li].capacity:
        g.loc_done = getattr(g, "loc_done", frozenset()) | {("sacred", li)}
        for n in getattr(g, "opening", ()):
            E.add_to_hand(g, n)


loc("Sacred Timeline", "only in simulated whole games, where your opening hand is known", end_of_turn=_sacred)


def _mindscape(g, li):
    if g.turn == 5:   # at the start of turn 6
        g.hand = [token(rng(g).randint(2, 6)) for _ in g.hand]


loc("Mindscape", "their hand is unknown, so yours becomes average cards", end_of_turn=_mindscape)


def _yashida(g, li):
    ln = g.lanes[li]
    last = max(ln.mine, key=lambda c: c.order, default=None)
    if last is not None and last.turn_played == g.turn:
        E.destroy(g, li, last)
    elif ln.opp_cards:
        E.opp_destroy(g, li, len(ln.opp_cards) - 1)


loc("Yashida Base", "the last card is guessed: yours if you played here on the final turn",
    end_of_game=_yashida)


# Effects that don't change Power, or that can't be predicted

loc("Dark Dimension", NO_EFFECT)
loc("Lemuria", NO_EFFECT)
loc("Ego", "it plays your cards for you, so the advice doesn't apply here")
loc("Jean Grey School", NO_EFFECT)
loc("New York", NO_EFFECT)
loc("Great Web", "where the Web sends cards isn't modelled")
loc("Westview", NO_EFFECT)   # blank until turn 4; then the new location is read off the screen
loc("World Forge", "the new locations are unknown, so it's treated as blank")
loc("The Seventh Cosmos", "the new locations are unknown, so it's treated as blank")
# One draw becomes a copy of the last card you drew; Power and plays are untouched.
loc("Time Theater", NO_EFFECT)


# Additional / clarified locations
loc("Xandar", "Cards here have +1 Power", card_bonus=lambda g, li, i: 1)
loc("Necrosha", "Cards here have -2 Power", card_bonus=lambda g, li, i: -2)
loc("Mindscape", "At the start of turn 6, swap hands", end_of_turn=_mindscape)
loc("Klyntar", "After turn 4, merge allies here into a Symbiote", end_of_turn=after_turn(4, _merge_all))
loc("Washington D.C.", "Cards here with no abilities have +3 Power",
    card_bonus=lambda g, li, i: 3 if not (i.d.text or "").strip() else 0)
# (its Chimichanga is already in your hand when the board is read: nothing left to do)
loc("Taco Truck", NO_EFFECT)
loc("Cloning Vats", "After you play a card here, add a copy to your hand", on_play=lambda g, li, i: E.add_to_hand(g, base_name(i.name)))
loc("Stark Island", "End of Turn: Give a card in each hand -1 Cost", end_of_turn=_stark_island)
loc("Ta Lo", "End of Turn: +1 Power to a character in each hand", end_of_turn=_ta_lo)
