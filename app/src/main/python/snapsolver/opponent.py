"""What the opponent's known cards do to the rest of the match.

The opponent's side is simulated as Power only. When the reader recognises one
of their cards on the board, its Ongoing effect is turned into a few simple
rules the simulation applies from then on: their Iron Man doubles what they add
at its location, Punisher grows as you add cards there, Cosmo stops your On
Reveals there, and so on. What they've already done is in the totals on screen.
"""
from .cards import get_card, base_name

# name -> list of (kind, value, extra)
#   mult         their future Power added here is multiplied by value
#   bonus_all    each future card of theirs gets +value (anywhere)
#   bonus_here   each future card of theirs here gets +value
#   per_my_card  their total here changes by value for each card you add here
#   my_each      each of your cards here gets value (extra = (min cost, max cost))
#   lizard       their total here changes by value once your side here is full
#   block_reveals / lockdown / armor / no_opp_play / no_my_move
EFFECTS = {
    "Iron Man": [("mult", 2, None)],
    "Iron Man Champion": [("mult", 2, None)],
    "Blue Marvel": [("bonus_all", 1, None)],
    "Ka-Zar": [("bonus_all", 0.3, None)],          # +1 to their 1-Cost cards
    "Patriot": [("bonus_all", 1.0, None)],         # +2 to their cards with no abilities
    "Typhoid Mary": [("bonus_here", -2, None)],
    "Captain America": [("bonus_here", 1.0, None)],    # +1 to their other cards here
    "Captain America Champion": [("bonus_here", 1.0, None)],
    "Punisher": [("per_my_card", 1, None)],
    "Lizard": [("lizard", -4, None)],
    "Red Skull": [("my_each", 2, (0, 99))],
    "Man-Thing": [("my_each", -2, (0, 3)), ("bonus_here", -1, None)],
    "U.S. Agent": [("my_each", -3, (4, 99)), ("bonus_here", -1.5, None)],
    "Cosmo": [("block_reveals", None, None)],
    "Professor X": [("lockdown", None, None)],
    "Armor": [("armor", None, None)],
    "Ebony Maw": [("no_opp_play", None, None)],
    "Mercury": [("no_my_move", None, None)],
    "Onslaught": [("onslaught", None, None)],
    # These two grow themselves once the location fills up: roughly, each card they add
    # there brings that closer.
    "Ant-Man": [("bonus_here", 0.5, None)],        # +3 once their side here is full
    "Mojo": [("bonus_here", 1.2, None)],           # +6 once both sides here are full
}


class OppFx:
    """The rules from the opponent's known cards, per location."""
    __slots__ = ("mult", "bonus_all", "bonus_here", "per_my_card", "my_each", "lizard",
                 "flags", "my_count0", "full0", "known")

    def __init__(self):
        self.mult = [1, 1, 1]
        self.bonus_all = 0.0
        self.bonus_here = [0.0, 0.0, 0.0]
        self.per_my_card = [0, 0, 0]
        self.my_each = [[], [], []]
        self.lizard = [0, 0, 0]
        self.flags = [set(), set(), set()]
        self.my_count0 = [0, 0, 0]
        self.full0 = [False, False, False]
        self.known = []          # (location, name)

    def has(self, li, flag):
        return flag in self.flags[li]

    def adjust_add(self, li, pw):
        """Power one new card of theirs adds at a location."""
        return pw * self.mult[li] + self.bonus_all + self.bonus_here[li]


def build(named, lanes):
    """named: per location, the opponent's card names (None where not recognised)."""
    fx = OppFx()
    any_effect = False
    for li, names in enumerate(named or [[], [], []]):
        for nm in names or []:
            if not nm:
                continue
            b = base_name(nm)
            fx.known.append((li, b))
            for kind, value, extra in EFFECTS.get(b, []):
                any_effect = True
                if kind == "mult":
                    fx.mult[li] *= value
                elif kind == "bonus_all":
                    fx.bonus_all += value
                elif kind == "bonus_here":
                    fx.bonus_here[li] += value
                elif kind == "per_my_card":
                    fx.per_my_card[li] += value
                elif kind == "my_each":
                    fx.my_each[li].append((value, extra[0], extra[1]))
                elif kind == "lizard":
                    fx.lizard[li] += value
                else:
                    fx.flags[li].add(kind)
    for li in range(3):
        if "onslaught" in fx.flags[li] and fx.mult[li] > 1:
            fx.mult[li] *= 2          # Onslaught doubles their Iron Man again
        fx.my_count0[li] = len(lanes[li].mine)
        fx.full0[li] = len(lanes[li].mine) >= lanes[li].capacity
    return fx if (any_effect or fx.known) else None


def describe(fx):
    if not fx or not fx.known:
        return ""
    names = ["Left", "Middle", "Right"]
    parts = []
    for li, b in fx.known:
        tag = " (its effect is simulated)" if b in EFFECTS else ""
        parts.append(f"{b} {names[li]}{tag}")
    return "Their cards: " + ", ".join(parts)


def known_deck_note(fx):
    """A hint from cards they've shown that their deck is built around something."""
    if not fx:
        return ""
    names = {b for _, b in fx.known}
    if {"Squirrel Girl", "Ka-Zar", "Blue Marvel", "Ant-Man"} & names and len(names) >= 2:
        return "They look like a zoo (lots of small cards) deck: expect many low-Cost plays."
    if {"Iron Man", "Onslaught", "Mystique", "Wong"} & names:
        return "They play Ongoing / On Reveal boosts: their Iron Man or Wong location is dangerous."
    if "Cosmo" in names or "Professor X" in names:
        return "They have lockdown tools (Cosmo / Professor X)."
    if any(get_card(n).cost >= 5 for n in names):
        return "They've shown big cards: expect a strong final turn."
    return ""
