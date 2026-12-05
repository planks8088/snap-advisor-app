"""Card definitions and ability hooks.

Each card is a CardDef: cost, power, and optional hooks the engine calls.
Hooks receive the Game `g`, lane indexes (0 = left, 1 = middle, 2 = right)
and CardInst objects. Only your own cards are modelled card by card; the
opponent is modelled as a list of card powers per location.

Stats and text below were checked against the game in December 2026 (your
deck screen and the current card text). The screen reader also reads cost and
power from the cards in your hand, so a balance change to the numbers is picked
up automatically; a change to what a card *does* needs an edit here.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Callable, Optional


@dataclass
class CardDef:
    name: str
    cost: int
    power: int
    text: str = ""
    # On Reveal: (g, li, inst) -> None. Mutate state (e.g. inst.buff += 3).
    on_reveal: Optional[Callable] = None
    # End of each turn while in play: (g, li, inst, played_here) -> None
    # played_here = how many of your cards were played at li this turn.
    after_turn: Optional[Callable] = None
    # Ongoing bonus to one of your cards: (g, src_li, src, tgt_li, tgt) -> int
    ongoing_card: Optional[Callable] = None
    # Ongoing flat bonus to your total at a location: (g, src_li, src, tgt_li) -> int
    ongoing_lane: Optional[Callable] = None
    # Ongoing change to the opponent's total at a location: (g, src_li, src, tgt_li) -> int
    ongoing_opp: Optional[Callable] = None
    # Ongoing multiplier on your total at a location: (g, src_li, src, tgt_li) -> int
    lane_mult: Optional[Callable] = None
    # Extra play restriction: (g, li) -> bool
    can_play: Optional[Callable] = None
    # When this card is destroyed: (g, li, inst); discarded from hand: (g, name);
    # moves: (g, from_li, to_li, inst); another card moves to its location: (g, li, inst, mover)
    on_destroy: Optional[Callable] = None
    on_discard: Optional[Callable] = None
    on_move: Optional[Callable] = None
    on_card_moved_here: Optional[Callable] = None
    # Simple rules: "indestructible", "immovable", "armor" (cards here can't be destroyed),
    # "blocks_reveals" (Cosmo), "blocks_my_plays" (Ebony Maw), "lockdown" (Professor X),
    # "onslaught", "discard_eot" (Black Cat), "turn2_draw" (Domino)
    flags: frozenset = frozenset()
    verified: bool = False
    modelled: bool = True   # False: the text wasn't understood, so it's treated as no ability
    has_ongoing: bool = field(init=False, default=False)

    def __post_init__(self):
        self.has_ongoing = any((self.ongoing_card, self.ongoing_lane, self.ongoing_opp, self.lane_mult))


CARDS: dict[str, CardDef] = {}


def card(name, cost, power, text="", verified=False, **hooks) -> CardDef:
    cd = CardDef(name=name, cost=cost, power=power, text=text, verified=verified, **hooks)
    CARDS[name] = cd
    return cd


def get_card(name: str, cost: int | None = None, power: int | None = None) -> CardDef:
    """Look up a card: hand-checked cards first, then the full card list (its text
    turned into hooks where understood); a card in neither becomes a card with no
    ability, using the stats on screen."""
    if name in CARDS:
        return CARDS[name]
    from . import carddb
    from .abilities import parse_card
    rec = carddb.card(name)
    if rec is not None:
        hooks, ok = parse_card(rec["name"], rec["ability"], set(carddb.card_names(released_only=False)))
        cd = CardDef(name=name, cost=rec["cost"], power=rec["power"], text=rec["ability"],
                     modelled=ok, **hooks)
        CARDS[name] = cd
        return cd
    return card(name, cost if cost is not None else 3, power if power is not None else 3,
                text="(not in the card list)", modelled=False)


def with_stats(name: str, cost: int, power: int) -> str:
    """Name of a copy of `name` with different cost/power (e.g. buffed in hand)."""
    base = get_card(name, cost, power)
    if base.cost == cost and base.power == power:
        return name
    alias = f"{name} [{cost}/{power}]"
    if alias not in CARDS:
        CARDS[alias] = replace(base, name=alias, cost=cost, power=power)
    return alias


def base_name(name: str) -> str:
    return name.split(" [", 1)[0]


# ---------------------------------------------------------------------------
# Hook helpers
# ---------------------------------------------------------------------------

def _self_only(fn):
    def hook(g, sli, src, tli, tgt):
        return fn(g, sli, src) if tgt is src else 0
    return hook


def _if_opp_played_here(bonus):
    def on_reveal(g, li, inst):
        if g.lanes[li].opp_played_this_turn > 0:
            inst.buff += bonus
    return on_reveal


def _hawkeye_reveal(g, li, inst):
    inst.pending += 1


def _hawkeye_after(g, li, inst, played_here):
    if inst.pending and g.turn == inst.turn_played + 1:
        if played_here > 0:
            inst.buff += 4 * inst.pending
        inst.pending = 0


def _sentinel(g, li, inst):
    if len(g.hand) < 7:
        g.hand.append("Sentinel")


# ---------------------------------------------------------------------------
# Your deck (Deck 1) and cards seen in your games, checked by hand. Every other
# card comes from the full card list (see carddb.py and abilities.py).
# ---------------------------------------------------------------------------

card("Hawkeye", 1, 1, "On Reveal: If you play a card at this location next turn, +4 Power.",
     verified=True, on_reveal=_hawkeye_reveal, after_turn=_hawkeye_after)
card("Quicksilver", 1, 2, "Starts in your opening hand.", verified=True)
card("Misty Knight", 1, 3, verified=True)
card("Nightcrawler", 1, 3, "You can move this once. (moving isn't modelled yet)", verified=True)
card("Medusa", 2, 2, "On Reveal: If this is at the middle location, +3 Power.", verified=True,
     on_reveal=lambda g, li, inst: setattr(inst, "buff", inst.buff + (3 if li == 1 else 0)))
card("Star-Lord", 2, 2, "On Reveal: If your opponent played a card here this turn, +4 Power.",
     verified=True, on_reveal=_if_opp_played_here(4))
card("Shocker", 2, 4, verified=True)
card("Cyclops", 3, 5, verified=True)
card("The Thing", 4, 7, verified=True)
card("Iron Man", 5, 0, "Ongoing: Your total Power is doubled here.", verified=True,
     lane_mult=lambda g, sli, src, tli: 2 if tli == sli else 1)
card("Gamora", 5, 8, "On Reveal: If your opponent played a card here this turn, +4 Power.",
     verified=True, on_reveal=_if_opp_played_here(4))
card("Hulk", 6, 14, verified=True)

card("Sentinel", 2, 3, "On Reveal: Add another Sentinel to your hand.", verified=True,
     on_reveal=_sentinel)
card("Punisher", 3, 3, "Ongoing: +1 Power for each opposing card here.", verified=True,
     ongoing_card=_self_only(lambda g, li, src: len(g.lanes[li].opp_cards)))
card("Abomination", 5, 9, verified=True)
