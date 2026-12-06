"""Location effects.

A location the engine doesn't know is treated as having no effect, and the
advice says so. Effects are built from a few templates so new locations can be
added in one line once their text has been checked in the live game.

Hooks used by the engine:
  can_play(g, li, card_name) -> bool
  cost_delta(g, li, card_name) -> int
  on_play(g, li, inst)                 your card was played here (after reveal)
  card_bonus(g, li, inst) -> int       ongoing bonus to one of your cards here
  global_bonus(g, li) -> (mine[3], opp[3])   bonus this location gives to every location
  ongoing_repeat: Ongoing effects of cards here apply twice
  reveal_repeat:  On Reveal effects of cards here happen twice
  forced_turn:    on this turn, all cards must be played here
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class LocationDef:
    name: str
    text: str = ""
    capacity: int = 4
    can_play: Optional[Callable] = None
    cost_delta: Optional[Callable] = None
    on_play: Optional[Callable] = None
    card_bonus: Optional[Callable] = None
    lane_bonus: Optional[Callable] = None
    global_bonus: Optional[Callable] = None
    ongoing_repeat: bool = False
    reveal_repeat: bool = False
    forced_turn: Optional[int] = None
    forced_on_reveal: bool = False      # all cards must be played here the turn it's revealed
    reveal_disabled: bool = False
    ongoing_disabled: bool = False
    reverse_win: bool = False           # least Power wins here
    last_turn: Optional[int] = None     # changes the game's length
    energy_on_turn: Optional[dict] = None
    end_of_turn: Optional[Callable] = None   # (g, li) -> None
    energy_bonus: int = 0
    # More hooks (see extra_locations.py)
    start_of_turn: Optional[Callable] = None   # (g, li) after you draw and get Energy
    global_cost: Optional[Callable] = None     # (g, li, card_name) -> cost change anywhere
    on_move_here: Optional[Callable] = None    # (g, li, inst) your card moved here
    on_play_any: Optional[Callable] = None     # (g, li, played_li, inst) you played a card anywhere
    end_of_game: Optional[Callable] = None     # (g, li)
    no_destroy: bool = False                   # cards here can't be destroyed
    no_move: bool = False                      # cards here can't move
    no_discard: bool = False                   # cards can't be discarded
    no_count: bool = False                     # this location doesn't count toward winning
    flags: frozenset = frozenset()             # "morag", "no_late_retreat"
    approx: str = ""
    verified: bool = False
    modelled: bool = True


LOCATIONS: dict[str, LocationDef] = {}
_NO_EFFECT = LocationDef(name="(no effect)")


def _key(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def location(name, text="", verified=False, **kw) -> LocationDef:
    ld = LocationDef(name=name, text=text, verified=verified, **kw)
    LOCATIONS[_key(name)] = ld
    return ld


def get_location(name: Optional[str]) -> LocationDef:
    """Hand-checked locations first, then the full location list (text turned into
    effects where understood). Unknown or not-understood locations have no effect."""
    if not name:
        return _NO_EFFECT
    k = _key(name)
    if k not in LOCATIONS:
        from . import carddb
        from .abilities import parse_location
        rec = carddb.location(name)
        if rec is None:
            return LocationDef(name=name, text="(not in the location list)", modelled=False)
        from .extra_locations import LOC_EXTRA, NO_EFFECT
        if rec["name"] in LOC_EXTRA:
            kw = dict(LOC_EXTRA[rec["name"]])
            ok = any(k != "approx" for k in kw) or kw.get("approx") == NO_EFFECT
        else:
            kw, ok = parse_location(rec["name"], rec["ability"])
        LOCATIONS[k] = LocationDef(name=rec["name"], text=rec["ability"], modelled=ok, **kw)
    return LOCATIONS[k]


def is_known(name: Optional[str]) -> bool:
    return bool(name) and get_location(name).modelled


def all_names():
    from . import carddb
    names = {ld.name for ld in LOCATIONS.values()}
    names.update(carddb.location_names())
    return sorted(names)


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

def cards_here_bonus(n):
    return dict(card_bonus=lambda g, li, inst: n)


def no_plays():
    return dict(can_play=lambda g, li, name: False)


def no_plays_on_turn(t):
    return dict(can_play=lambda g, li, name: g.turn != t)


def only_card_bonus(n):
    """If you only have one card here, it has +n Power."""
    return dict(card_bonus=lambda g, li, inst: n if len(g.lanes[li].mine) == 1 else 0)


def _baxter(g, li):
    """Whoever is winning here gets +4 Power at the other locations."""
    from .engine import raw_powers
    m, o = raw_powers(g, li)
    mine, opp = [0, 0, 0], [0, 0, 0]
    for j in range(3):
        if j != li:
            if m > o:
                mine[j] = 4
            elif o > m:
                opp[j] = 4
    return mine, opp


def _metropolis(g, li):
    """The card(s) with the highest Power here get +3 Power (either side)."""
    from .engine import card_power_raw
    lane = g.lanes[li]
    mine = [card_power_raw(g, li, c) for c in lane.mine if c.revealed]
    theirs = list(lane.opp_cards)
    top = max(mine + theirs, default=None)
    if top is None:
        return [0, 0, 0], [0, 0, 0]
    out_m, out_o = [0, 0, 0], [0, 0, 0]
    out_m[li] = 3 * sum(1 for p in mine if p == top)
    out_o[li] = 3 * sum(1 for p in theirs if p == top)
    return out_m, out_o


# ---------------------------------------------------------------------------
# Locations, with text as shown in the game (checked from screenshots)
# ---------------------------------------------------------------------------

location("Baxter Building", "Whoever is winning this location gets +4 Power at the others.",
         verified=True, global_bonus=_baxter)
location("Monster Metropolis", "The card(s) with the highest Power here get +3 Power.",
         verified=True, global_bonus=_metropolis)
location("The Vault", "On turn 6, cards can't be played here.", verified=True, **no_plays_on_turn(6))
location("Avengers Compound", "On turn 5, all cards must be played here.", verified=True, forced_turn=5)
location("Onslaught's Citadel", "Ongoing effects here apply an additional time.", verified=True,
         ongoing_repeat=True)
location("Kamar-Taj", "On Reveal effects at this location repeat.", verified=True, reveal_repeat=True)
location("Tinkerer's Workshop", "+1 Energy this turn.", verified=True)  # only the turn it appears
location("Daily Bugle", "Get a copy of a card in your opponent's hand.", verified=True)
# Rewards only (Boosters after the match): nothing changes in play.
location("Fogwell's Gym", "Both players get double Boosters this game.", verified=True)
