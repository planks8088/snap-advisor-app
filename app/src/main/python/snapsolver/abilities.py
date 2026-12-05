"""Turn card and location text from the card list into engine hooks.

Only texts that fully match one of the patterns below are modelled; anything
else is treated as having no effect, and the advice says so when such a card
or location is involved. Patterns cover wording both old ("cards you have
here") and new ("allies here").
"""
from __future__ import annotations

import re

N = r"(\d+)"
_ALLY = r"(?:cards|allies|characters)"


def _full(pattern, text):
    return re.fullmatch(pattern, text.strip(), flags=re.IGNORECASE)


# ---------------------------------------------------------------------------
# Cards
# ---------------------------------------------------------------------------

def _opp_played(bonus):
    def on_reveal(g, li, inst):
        if g.lanes[li].opp_played_this_turn > 0:
            inst.buff += bonus
    return on_reveal


def _next_turn_here(bonus):
    def on_reveal(g, li, inst):
        inst.pending += 1

    def after_turn(g, li, inst, played_here):
        if inst.pending and g.turn == inst.turn_played + 1:
            if played_here > 0:
                inst.buff += bonus * inst.pending
            inst.pending = 0
    return dict(on_reveal=on_reveal, after_turn=after_turn)


def _at_lane(which, bonus):
    target = {"left": 0, "middle": 1, "right": 2}[which.lower()]

    def on_reveal(g, li, inst):
        if li == target:
            inst.buff += bonus
    return on_reveal


def _double_self(g, li, inst):
    from .engine import card_power_raw
    inst.buff += card_power_raw(g, li, inst)


def _per_other_here(bonus):
    def on_reveal(g, li, inst):
        inst.buff += bonus * (len(g.lanes[li].mine) - 1)
    return on_reveal


def _give_others(bonus, here_only):
    def on_reveal(g, li, inst):
        for j, lane in enumerate(g.lanes):
            if here_only and j != li:
                continue
            for c in lane.mine:
                if c is not inst and c.revealed:
                    c.buff += bonus
    return on_reveal


def _give_ongoing(bonus):
    def on_reveal(g, li, inst):
        for lane in g.lanes:
            for c in lane.mine:
                if c is not inst and c.revealed and c.d.has_ongoing:
                    c.buff += bonus
    return on_reveal


def _add_to_hand(name):
    def on_reveal(g, li, inst):
        if len(g.hand) < 7:
            g.hand.append(name)
    return on_reveal


def _afflict_all_others(amount):
    def on_reveal(g, li, inst):
        for lane in g.lanes:
            for c in lane.mine:
                if c is not inst and c.revealed:
                    c.buff -= amount
            lane.opp_cards = [p - amount for p in lane.opp_cards]
    return on_reveal


def _afflict_enemies_here(amount):
    def on_reveal(g, li, inst):
        g.lanes[li].opp_cards = [p - amount for p in g.lanes[li].opp_cards]
    return on_reveal


def _self(fn):
    def hook(g, sli, src, tli, tgt):
        return fn(g, sli, src) if tgt is src else 0
    return hook


def _eot(bonus):
    def after_turn(g, li, inst, played_here):
        inst.buff += bonus
    return after_turn


def _after_play_here(bonus):
    def after_turn(g, li, inst, played_here):
        n = played_here - (1 if inst.turn_played == g.turn else 0)
        inst.buff += bonus * max(0, n)
    return after_turn


def _after_play_any(bonus):
    def after_turn(g, li, inst, played_here):
        n = sum(getattr(g, "played_counts", (0, 0, 0))) - (1 if inst.turn_played == g.turn else 0)
        inst.buff += bonus * max(0, n)
    return after_turn


def _not_next_turn_here(bonus):
    """Jessica Jones: +bonus if you DON'T play a card here next turn."""
    def on_reveal(g, li, inst):
        inst.pending += 1

    def after_turn(g, li, inst, played_here):
        if inst.pending and g.turn == inst.turn_played + 1:
            if played_here == 0:
                inst.buff += bonus * inst.pending
            inst.pending = 0
    return dict(on_reveal=on_reveal, after_turn=after_turn)


def _set_all_here(value):
    def on_reveal(g, li, inst):
        from .engine import card_power_raw
        lane = g.lanes[li]
        for c in lane.mine:
            if c.revealed or c is inst:
                c.buff += value - card_power_raw(g, li, c)
        lane.opp_cards = [value for _ in lane.opp_cards]
    return on_reveal


def _give_cost(cost, bonus):
    def on_reveal(g, li, inst):
        for lane in g.lanes:
            for c in lane.mine:
                if c is not inst and c.revealed and c.cost == cost:
                    c.buff += bonus
    return on_reveal


def _afflict_others_here(amount):
    def on_reveal(g, li, inst):
        for c in g.lanes[li].mine:
            if c is not inst and c.revealed:
                c.buff -= amount
    return on_reveal


def _destroy_others_here(per=None, absorb=False):
    def on_reveal(g, li, inst):
        from .engine import card_power_raw
        lane = g.lanes[li]
        others = [c for c in lane.mine if c is not inst and c.revealed]
        gained = sum(card_power_raw(g, li, c) for c in others) if absorb else (per or 0) * len(others)
        for c in others:
            lane.mine.remove(c)
        inst.buff += gained
    return on_reveal


def _destroy_enemy_at_least(power):
    def on_reveal(g, li, inst):
        lane = g.lanes[li]
        big = [p for p in lane.opp_cards if p >= power]
        if big:
            lane.opp_cards.remove(max(big))
    return on_reveal


def _destroy_all_at_most(power):
    def on_reveal(g, li, inst):
        from .engine import card_power_raw
        lane = g.lanes[li]
        for c in [c for c in lane.mine if c is not inst and (c.revealed or c is inst)
                  and card_power_raw(g, li, c) <= power]:
            lane.mine.remove(c)
        if card_power_raw(g, li, inst) <= power and inst in lane.mine:
            lane.mine.remove(inst)
        lane.opp_cards = [p for p in lane.opp_cards if p > power]
    return on_reveal


def _add_tokens(token, power, where, count=1, same_power=False):
    def on_reveal(g, li, inst):
        from .engine import CardInst, card_power_raw
        targets = [j for j in range(3) if j != li] if where == "others" else [li] * count
        p = card_power_raw(g, li, inst) if same_power else power
        for j in targets:
            lane = g.lanes[j]
            if len(lane.mine) < lane.capacity:
                tok = CardInst(token, turn_played=g.turn)
                tok.buff = p - tok.d.power
                lane.mine.append(tok)
    return on_reveal


def _per_card_played_this_turn(bonus):
    def on_reveal(g, li, inst):
        inst.buff += bonus * max(0, sum(getattr(g, "played_counts", (0, 0, 0))) - 1)
    return on_reveal


def _steal_here(amount):
    def on_reveal(g, li, inst):
        lane = g.lanes[li]
        n = 0
        for c in lane.mine:
            if c is not inst and c.revealed:
                c.buff -= amount
                n += 1
        n += len(lane.opp_cards)
        lane.opp_cards = [p - amount for p in lane.opp_cards]
        inst.buff += amount * n
    return on_reveal


def _eot_if_played_exactly(k, bonus):
    def after_turn(g, li, inst, played_here):
        if sum(getattr(g, "played_counts", (0, 0, 0))) == k:
            inst.buff += bonus
    return after_turn


def _eot_unspent(bonus):
    def after_turn(g, li, inst, played_here):
        inst.buff += bonus * max(0, g.energy)
    return after_turn


def _eot_unless_winning(bonus):
    def after_turn(g, li, inst, played_here):
        from .engine import raw_powers
        m, o = raw_powers(g, li)
        if not m > o:
            inst.buff += bonus
    return after_turn


# Texts that don't change power in a way the engine models, but aren't worth a warning.
_NO_POWER_EFFECT = [
    r"Starts in your opening hand\.",
    r"Moveable once\.", r"Moveable\.", r"You can move this once\.", r"You can move this each turn\.",
    r"(?:HULK SMASH!)?",
]


def parse_card(name, text, known_names=()):
    """Returns (hooks dict, modelled: bool)."""
    t = (text or "").strip()
    if not t or any(_full(p, t) for p in _NO_POWER_EFFECT):
        return {}, True
    rules = [
        (rf"On Reveal: If your opponent played a card here this turn, \+{N} Power\.",
         lambda m: dict(on_reveal=_opp_played(int(m[1])))),
        (rf"On Reveal: If you play a card (?:at this location|here) next turn, \+{N} Power\.",
         lambda m: _next_turn_here(int(m[1]))),
        (rf"On Reveal: If this is at the (left|middle|right) location, \+{N} Power\.",
         lambda m: dict(on_reveal=_at_lane(m[1], int(m[2])))),
        (r"On Reveal: Double this card's Power\.", lambda m: dict(on_reveal=_double_self)),
        (rf"On Reveal: \+{N} Power for each other (?:card you have|ally|allied card) (?:here|at this location)\.",
         lambda m: dict(on_reveal=_per_other_here(int(m[1])))),
        (rf"On Reveal: Give (?:your )?other {_ALLY} (?:here|at this location) \+{N} Power\.",
         lambda m: dict(on_reveal=_give_others(int(m[1]), True))),
        (rf"On Reveal: Give (?:your )?other {_ALLY} \+{N} Power\.",
         lambda m: dict(on_reveal=_give_others(int(m[1]), False))),
        (rf"On Reveal: Give (?:your|allied) Ongoing {_ALLY} \+{N} Power\.",
         lambda m: dict(on_reveal=_give_ongoing(int(m[1])))),
        (r"On Reveal: Add (?:another|a|an) (.+?) to your hand\.",
         lambda m: dict(on_reveal=_add_to_hand(m[1])) if m[1] in known_names else None),
        (rf"On Reveal: Afflict all other cards with -{N} Power\.",
         lambda m: dict(on_reveal=_afflict_all_others(int(m[1])))),
        (rf"On Reveal: Afflict (?:all )?(?:enemies|enemy cards) (?:here|at this location) with -{N} Power\.",
         lambda m: dict(on_reveal=_afflict_enemies_here(int(m[1])))),
        (r"Ongoing: Your total Power is doubled here\.",
         lambda m: dict(lane_mult=lambda g, sli, src, tli: 2 if tli == sli else 1)),
        (rf"Ongoing: \+{N} Power for each (?:opposing card|enemy|enemy card) here\.",
         lambda m, n=None: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]): k * len(g.lanes[li].opp_cards)))),
        (rf"Ongoing: (?:Your )?other {_ALLY} (?:here|at this location) have \+{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, k=int(m[1]): k if tli == sli and tgt is not src else 0)),
        (rf"Ongoing: (?:Your )?{_ALLY} (?:here|at this location) have \+{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, k=int(m[1]): k if tli == sli else 0)),
        (rf"Ongoing: (?:Your )?other {_ALLY} have \+{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, k=int(m[1]): k if tgt is not src else 0)),
        (rf"Ongoing: Other Ongoing {_ALLY} here have \+{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, k=int(m[1]):
                        k if tli == sli and tgt is not src and tgt.d.has_ongoing else 0)),
        (rf"Ongoing: Adjacent locations have \+{N} Power\.",
         lambda m: dict(ongoing_lane=lambda g, sli, src, tli, k=int(m[1]): k if abs(sli - tli) == 1 else 0)),
        (rf"Ongoing: The location to the (right|left) has \+{N} Power\.",
         lambda m: dict(ongoing_lane=lambda g, sli, src, tli, k=int(m[2]), d=(1 if m[1].lower() == "right" else -1):
                        k if tli == sli + d else 0)),
        (rf"Ongoing: (?:Your )?{N}-Cost {_ALLY} have \+{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, c=int(m[1]), k=int(m[2]): k if tgt.cost == c else 0)),
        (rf"Ongoing: If your side of this location is full, \+{N} Power\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]):
                                           k if len(g.lanes[li].mine) >= g.lanes[li].capacity else 0))),
        (rf"Ongoing: \+{N} Power if this is your only card here\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]): k if len(g.lanes[li].mine) == 1 else 0))),
        (rf"Ongoing: (?:Enemy cards|Enemies) (?:here|at this location) have -{N} Power\.",
         lambda m: dict(ongoing_opp=lambda g, sli, src, tli, k=int(m[1]): -k * len(g.lanes[tli].opp_cards) if tli == sli else 0)),
        (rf"Ongoing: \+{N} Power for each other Ongoing ally\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]): k * sum(
             1 for l in g.lanes for c in l.mine if c is not src and c.revealed and c.d.has_ongoing)))),
        (rf"Ongoing: \+{N} Power for each card in your hand\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]): k * len(g.hand)))),
        (rf"Ongoing: \+{N} Power if your hand has 1 or fewer cards\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]): k if len(g.hand) <= 1 else 0))),
        (rf"Ongoing: -{N} Power if your opponent has 4 cards here\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]): -k if len(g.lanes[li].opp_cards) >= 4 else 0))),
        (rf"Ongoing: If both sides here are full, \+{N} Power\.",
         lambda m: dict(ongoing_card=_self(lambda g, li, src, k=int(m[1]):
                                           k if len(g.lanes[li].mine) >= g.lanes[li].capacity
                                           and len(g.lanes[li].opp_cards) >= g.lanes[li].capacity else 0))),
        (rf"Ongoing: Other allies here have -{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, k=int(m[1]): -k if tli == sli and tgt is not src else 0)),
        (rf"Ongoing: Enemies here have \+{N} Power\.",
         lambda m: dict(ongoing_opp=lambda g, sli, src, tli, k=int(m[1]): k * len(g.lanes[tli].opp_cards) if tli == sli else 0)),
        (rf"Ongoing: Allies with no abilities have \+{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, k=int(m[1]): k if tgt is not src and not tgt.d.text else 0)),
        (rf"Ongoing: Your opponent has \+{N} Power at each other location\.",
         lambda m: dict(ongoing_opp=lambda g, sli, src, tli, k=int(m[1]): k if tli != sli else 0)),
        (rf"Ongoing: {N}-Cost or less cards here have -{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, c=int(m[1]), k=int(m[2]): -k if tli == sli and tgt.cost <= c else 0)),
        (rf"Ongoing: {N}-Cost or more cards here have -{N} Power\.",
         lambda m: dict(ongoing_card=lambda g, sli, src, tli, tgt, c=int(m[1]), k=int(m[2]): -k if tli == sli and tgt.cost >= c else 0)),
        (rf"On Reveal: If you don't play a card at this location next turn, \+{N} Power\.",
         lambda m: _not_next_turn_here(int(m[1]))),
        (rf"On Reveal: Set ALL cards here to {N} Power\.", lambda m: dict(on_reveal=_set_all_here(int(m[1])))),
        (rf"On Reveal: Give other {N}-Cost allies \+{N} Power\.",
         lambda m: dict(on_reveal=_give_cost(int(m[1]), int(m[2])))),
        (rf"On Reveal: Afflict other allies here with -{N} Power\.",
         lambda m: dict(on_reveal=_afflict_others_here(int(m[1])))),
        (rf"On Reveal: Destroy other allies here\. \+{N} Power for each destroyed\.",
         lambda m: dict(on_reveal=_destroy_others_here(per=int(m[1])))),
        (r"On Reveal: Destroy other allies here\. Add their Power to this card\.",
         lambda m: dict(on_reveal=_destroy_others_here(absorb=True))),
        (rf"On Reveal: Destroy an enemy here that has {N} or more Power\.",
         lambda m: dict(on_reveal=_destroy_enemy_at_least(int(m[1])))),
        (rf"On Reveal: Destroy each card here with {N} or less Power\.",
         lambda m: dict(on_reveal=_destroy_all_at_most(int(m[1])))),
        (rf"On Reveal: Add a {N}-Power (.+?) to each other location\.",
         lambda m: dict(on_reveal=_add_tokens(m[2], int(m[1]), "others")) if m[2] in known_names else None),
        (rf"On Reveal: Add {N} (.+?)s here with the same Power\.",
         lambda m: dict(on_reveal=_add_tokens(m[2], 0, "here", int(m[1]), same_power=True)) if m[2] in known_names else None),
        (r"On Reveal: Add a (.+?) here with the same Power\.",
         lambda m: dict(on_reveal=_add_tokens(m[1], 0, "here", 1, same_power=True)) if m[1] in known_names else None),
        (rf"On Reveal: Gain \+{N} Power for each other card you played this turn\.",
         lambda m: dict(on_reveal=_per_card_played_this_turn(int(m[1])))),
        (rf"On Reveal: Steal {N} Power from each other card here\.",
         lambda m: dict(on_reveal=_steal_here(int(m[1])))),
        (rf"End of Turn: \+{N} Power if you played \(exactly\) {N} cards\.",
         lambda m: dict(after_turn=_eot_if_played_exactly(int(m[2]), int(m[1])))),
        (rf"End of Turn: Gain \+{N} Power for each unspent Energy\.",
         lambda m: dict(after_turn=_eot_unspent(int(m[1])))),
        (rf"End of Turn: Draw a card if you're winning here\. Otherwise, \+{N} Power\.",
         lambda m: dict(after_turn=_eot_unless_winning(int(m[1])))),
        (rf"(?:End of Turn|After each turn): \+{N} Power\.", lambda m: dict(after_turn=_eot(int(m[1])))),
        (rf"After each turn, \+{N} Power\.", lambda m: dict(after_turn=_eot(int(m[1])))),
        (rf"After you play a card here, \+{N} Power\.", lambda m: dict(after_turn=_after_play_here(int(m[1])))),
        (rf"After you play a card, this gains \+{N} Power\.", lambda m: dict(after_turn=_after_play_any(int(m[1])))),
    ]
    for pattern, build in rules:
        m = _full(pattern, t)
        if m:
            hooks = build(m)
            if hooks is not None:
                return hooks, True
    return {}, False


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------

def _cards_here(amount):
    def card_bonus(g, li, inst):
        return amount

    def global_bonus(g, li):
        opp = [0, 0, 0]
        opp[li] = amount * len(g.lanes[li].opp_cards)
        return [0, 0, 0], opp
    return dict(card_bonus=card_bonus, global_bonus=global_bonus)


def _only_one(amount):
    def card_bonus(g, li, inst):
        return amount if len(g.lanes[li].mine) == 1 else 0

    def global_bonus(g, li):
        opp = [0, 0, 0]
        opp[li] = amount if len(g.lanes[li].opp_cards) == 1 else 0
        return [0, 0, 0], opp
    return dict(card_bonus=card_bonus, global_bonus=global_bonus)


def _winner_gets(amount, adjacent):
    def global_bonus(g, li):
        from .engine import raw_powers
        m, o = raw_powers(g, li)
        mine, opp = [0, 0, 0], [0, 0, 0]
        for j in range(3):
            if j == li or (adjacent and abs(j - li) != 1):
                continue
            if m > o:
                mine[j] = amount
            elif o > m:
                opp[j] = amount
        return mine, opp
    return dict(global_bonus=global_bonus)


def _highest_gets(amount=None, double=False):
    def global_bonus(g, li):
        from .engine import card_power_raw
        lane = g.lanes[li]
        mine = [card_power_raw(g, li, c) for c in lane.mine if c.revealed]
        theirs = list(lane.opp_cards)
        top = max(mine + theirs, default=None)
        out_m, out_o = [0, 0, 0], [0, 0, 0]
        if top is None:
            return out_m, out_o
        each = top if double else amount
        out_m[li] = each * sum(1 for p in mine if p == top)
        out_o[li] = each * sum(1 for p in theirs if p == top)
        return out_m, out_o
    return dict(global_bonus=global_bonus)


def _more_cards(amount):
    def global_bonus(g, li):
        lane = g.lanes[li]
        mine, opp = [0, 0, 0], [0, 0, 0]
        if len(lane.mine) > len(lane.opp_cards):
            mine[li] = amount
        elif len(lane.opp_cards) > len(lane.mine):
            opp[li] = amount
        return mine, opp
    return dict(global_bonus=global_bonus)


def _end_of_turn_all(amount, after_turn=None, set_to=None, destroy=False):
    def end_of_turn(g, li):
        if after_turn is not None and g.turn != after_turn:
            return
        lane = g.lanes[li]
        if destroy:
            lane.mine.clear()
            lane.opp_cards.clear()
            lane.my_offset = lane.opp_offset = 0
            return
        from .engine import card_power_raw
        for c in lane.mine:
            if c.revealed:
                c.buff += (set_to - card_power_raw(g, li, c)) if set_to is not None else amount
        lane.opp_cards = [set_to if set_to is not None else p + amount for p in lane.opp_cards]
    return dict(end_of_turn=end_of_turn)


def _on_play(fn):
    return dict(on_play=fn)


def parse_location(name, text):
    """Returns (kwargs for LocationDef, modelled: bool)."""
    t = (text or "").strip()
    if not t:
        return {}, True

    def no_play(cond):
        return dict(can_play=lambda g, li, nm: not cond(g, li, nm))

    # nm is None when asking about the opponent's unknown cards: only turn-based
    # restrictions apply then.
    def cost_of(nm):
        from .cards import get_card
        return None if nm is None else get_card(nm).cost

    def power_of(nm):
        from .cards import get_card
        return None if nm is None else get_card(nm).power

    rules = [
        (r"Cards (?:here|at this location) have ([+-]\d+) Power\.", lambda m: _cards_here(int(m[1]))),
        (rf"{N}-Cost cards here have \+{N} Power\.",
         lambda m: dict(card_bonus=lambda g, li, inst, c=int(m[1]), k=int(m[2]): k if inst.cost == c else 0)),
        (rf"If you only have one card here, it has \+{N} Power\.", lambda m: _only_one(int(m[1]))),
        (rf"Cards reveal here with \+{N} Power\.",
         lambda m: _on_play(lambda g, li, inst, k=int(m[1]): setattr(inst, "buff", inst.buff + k))),
        (r"After you play a card here, double its Power\.",
         lambda m: _on_play(lambda g, li, inst: setattr(inst, "buff", inst.buff + inst.d.power + inst.buff))),
        (rf"After you play a card here, set its base Power to {N}\.",
         lambda m: _on_play(lambda g, li, inst, k=int(m[1]): setattr(inst, "buff", k - inst.d.power))),
        (rf"End of Turn: Give cards here \+{N} Power\.", lambda m: _end_of_turn_all(int(m[1]))),
        (rf"End of Turn: Cards here lose {N} Power\.", lambda m: _end_of_turn_all(-int(m[1]))),
        (rf"Whoever is winning this location gets \+{N} Power at the others\.", lambda m: _winner_gets(int(m[1]), False)),
        (rf"Whoever is winning here gets \+{N} Power at adjacent locations\.", lambda m: _winner_gets(int(m[1]), True)),
        (rf"The card\(s\) with the highest Power here get \+{N} Power\.", lambda m: _highest_gets(int(m[1]))),
        (r"The highest-Power card\(s\) here have their Power doubled\.", lambda m: _highest_gets(double=True)),
        (r"Whoever has the least Power here wins\.", lambda m: dict(reverse_win=True)),
        (rf"Whoever has more cards here gets \+{N} Power\.", lambda m: _more_cards(int(m[1]))),
        (rf"After turn {N}, give all cards here ([+-]\d+) Power\.",
         lambda m: _end_of_turn_all(int(m[2]), after_turn=int(m[1]))),
        (rf"After turn {N}, set all cards here to {N} Power\.",
         lambda m: _end_of_turn_all(0, after_turn=int(m[1]), set_to=int(m[2]))),
        (rf"After turn {N}, destroy all cards here\.",
         lambda m: _end_of_turn_all(0, after_turn=int(m[1]), destroy=True)),
        (r"Cards can't be played here\.", lambda m: no_play(lambda g, li, nm: True)),
        (rf"On turn {N}, cards can't be played here\.", lambda m: no_play(lambda g, li, nm, t=int(m[1]): g.turn == t)),
        (rf"You can't play cards here after turn {N}\.", lambda m: no_play(lambda g, li, nm, t=int(m[1]): g.turn > t)),
        (r"This is the last turn cards can be played here\.", lambda m: no_play(lambda g, li, nm: g.turn > li + 1)),
        (rf"Cards that cost {N} or less can't be played here\.",
         lambda m: no_play(lambda g, li, nm, c=int(m[1]): nm is not None and cost_of(nm) <= c)),
        (rf"Cards that cost {N} or more can't be played here\.",
         lambda m: no_play(lambda g, li, nm, c=int(m[1]): nm is not None and cost_of(nm) >= c)),
        (rf"Cards that cost {N} can't be played here\.",
         lambda m: no_play(lambda g, li, nm, c=int(m[1]): nm is not None and cost_of(nm) == c)),
        (rf"Cards with {N} or more Power can't be played here\.",
         lambda m: no_play(lambda g, li, nm, p=int(m[1]): nm is not None and power_of(nm) >= p)),
        (r"On turns? ([\d, and]+), no cards can be added here\.",
         lambda m: no_play(lambda g, li, nm, ts=tuple(int(x) for x in re.findall(r"\d+", m[1])): g.turn in ts)),
        (rf"On turn {N}, all cards must be played here\.", lambda m: dict(forced_turn=int(m[1]))),
        (r"This turn, all cards must be played here\.", lambda m: dict(forced_on_reveal=True)),
        (r"Only one card can be here for each player\.", lambda m: dict(capacity=1)),
        (r"On Reveal effects at this location repeat\.", lambda m: dict(reveal_repeat=True)),
        (r"Ongoing effects here apply an additional time\.", lambda m: dict(ongoing_repeat=True)),
        (r"On Reveal effects do not happen at this location\.", lambda m: dict(reveal_disabled=True)),
        (r"Ongoing effects are disabled here\.", lambda m: dict(ongoing_disabled=True)),
        (r"Card text is disabled here\.", lambda m: dict(reveal_disabled=True, ongoing_disabled=True)),
        (r"There is a turn 7 this game\.", lambda m: dict(last_turn=7)),
        (rf"After turn {N}, end the game\.", lambda m: dict(last_turn=int(m[1]))),
        (rf"On turn {N}, get \+{N} Energy\.", lambda m: dict(energy_on_turn={int(m[1]): int(m[2])})),
        # Shown on screen already (energy, cards in hand) or one-off: nothing to model.
        (rf"\+{N} Energy this turn\.", lambda m: {}),
        (r"Get a copy of a card in your opponent's hand\.", lambda m: {}),
    ]
    for pattern, build in rules:
        m = _full(pattern, t)
        if m:
            return build(m), True
    # One-off effects when the location is revealed (cards added, drawn, discarded...):
    # whatever they did is already on the board or in your hand.
    if re.match(r"(Add |Draw |Discard |Get a copy|Copy the highest|Steal the leftmost|Shuffle |"
                r"Give a card in each player|Give \+\d+ Power to cards in players' hands|"
                r"Replace both decks|Destroy the other locations|Fill each player's hand)", t):
        return {}, True
    return {}, False
