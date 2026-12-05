"""Follow a match frame by frame and decide when to give advice.

Used by live.py (ADB) and the Android app. Feed it every screenshot; it
answers once per turn, on the first board that has held still for two frames.
"""
from __future__ import annotations

import json
import math
import os

from .engine import OpponentModel, advise, calibrate_opponent, game_from_state, result, Game, Lane


def opponent_for(deck_list, cache_path):
    """Opponent model tuned to the deck's strength, cached per deck."""
    if not deck_list:
        return OpponentModel()
    key = "v3|" + "|".join(sorted(deck_list))  # v3: abilities of all series simulated
    try:
        with open(cache_path) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    if key not in cache:
        m = calibrate_opponent(deck_list)
        cache[key] = {"mean_eff": m.mean_eff, "sd_eff": m.sd_eff}
        try:
            os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
            with open(cache_path, "w") as f:
                json.dump(cache, f)
        except OSError:
            pass
    return OpponentModel(**cache[key])


# How far results may move the stand-in opponent's strength. A run of wins can be
# skill or luck, so the adjustment is small and bounded.
MULT_MIN, MULT_MAX = 0.8, 1.25


class Calibration:
    """Learns from your real results how strong your opponents actually are.

    After each match it compares the win chances it gave with whether you won,
    and nudges the stand-in opponent weaker (you win more than predicted) or
    stronger (less). Stored in a small JSON file.
    """

    def __init__(self, path):
        self.path = path
        self.mult, self.games, self.history = 1.0, 0, []
        try:
            with open(path) as f:
                d = json.load(f)
            self.mult = min(MULT_MAX, max(MULT_MIN, float(d.get("mult", 1.0))))
            self.games = int(d.get("games", 0))
            self.history = list(d.get("history", []))
        except (OSError, ValueError):
            pass

    def adjust(self, model):
        return OpponentModel(mean_eff=model.mean_eff * self.mult, sd_eff=model.sd_eff * self.mult,
                             p_skip=model.p_skip, p_burst=model.p_burst, p_disrupt=model.p_disrupt,
                             focus=model.focus)

    def record(self, predicted, won, shown=None, last=None):
        """predicted: average win chance the simulations gave during the match (it tunes
        the opponent); shown / last: the average and final-turn chances shown to you
        (for the track record); won: 1, 0.5 or 0."""
        residual = won - predicted
        self.mult = min(MULT_MAX, max(MULT_MIN, self.mult * math.exp(-0.1 * residual)))
        self.games += 1
        entry = [round(predicted, 3), won]
        if shown is not None:
            entry += [round(shown, 3), round(last if last is not None else shown, 3)]
        self.history = (self.history + [entry])[-50:]
        try:
            with open(self.path, "w") as f:
                json.dump({"mult": round(self.mult, 4), "games": self.games, "history": self.history}, f)
        except OSError:
            pass


def outcome_from_board(board):
    """1 / 0.5 / 0 from the final powers on the end screen, or None if unreadable."""
    if any(p is None for p in board.my_power + board.opp_power):
        return None
    lanes = []
    for i in range(3):
        ln = Lane(loc=board.locations[i])
        ln.my_offset = board.my_power[i]
        ln.opp_offset = board.opp_power[i]
        lanes.append(ln)
    return result(Game(turn=6, energy=0, lanes=lanes, hand=[], deck=[]))


def _key(board):
    return (board.turn, board.energy, tuple(board.my_power), tuple(board.opp_power),
            tuple(h["name"] for h in board.hand),
            tuple(tuple(c["name"] for c in lane) for lane in board.my_cards))


def _last_turn(board):
    """6, or 7 with Limbo."""
    from .locations import get_location
    return max([6] + [get_location(n).last_turn or 6 for n in board.locations if n])


class Session:
    def __init__(self, deck, model, calibration=None, time_limit=None, deck_file=None):
        self.deck = deck
        self.time_limit = time_limit
        self.deck_file = deck_file      # where the cards seen in recent matches are kept
        self.deck_update = None         # (added, removed) after a match changed the deck
        self.base_model = model
        self.calibration = calibration
        self.model = calibration.adjust(model) if calibration else model
        self.reset()

    def reset(self):
        self.last_key = None
        self.advised_turn = None
        self.played_turn = {}
        self.prev_turn_cards = None
        self.seen = set()        # your cards seen this match
        self.seen_board = {}     # card -> readings it was seen among your played cards
        self.seen_hand = {}      # card -> readings it was seen in your hand
        self.prev_lanes = None   # card name -> location, last turn
        self.moved = {}          # card name -> times you moved it
        self.played_by_name = {}
        self.raw_turn = None     # turn digit as read on the previous turn
        self.turn = None         # turn we worked out it is
        self.predictions = []    # (turn, win chance) given this match

    def _fix_turn_and_energy(self, board):
        """Turns go 1, 2, 3... so once a match is followed from the start, a change
        in the turn digit means "next turn", whatever the digit was read as. Energy
        is normally the turn number; a different reading is only believed when clear."""
        raw = "final" if board.final else board.turn
        empty = not any(board.my_cards) and not any(board.opp_cards) and not any(board.my_power or [])
        if empty and raw == 1 and self.turn is not None and self.turn > 1:
            # The end screen was missed: this is a new match.
            self.played_turn, self.prev_turn_cards, self.advised_turn = {}, None, None
            self.turn = None
        clear = (isinstance(raw, int) and board.turn_conf >= 0.6 and 1 <= raw <= 7
                 and (self.turn is None or raw >= self.turn))
        if board.final:
            turn = _last_turn(board)  # "Final Turn" on the End Turn button
        elif clear:
            turn = raw  # read clearly: believe it (also catches turns the app missed)
        elif self.turn is not None and raw != self.raw_turn:
            turn = min(7, self.turn + 1)
        elif self.turn is not None:
            turn = self.turn
        elif empty:
            turn = 1  # nothing played yet: the first turn
        else:
            cands = [(c, v) for v, c in ((raw, board.turn_conf), (board.energy, board.energy_conf))
                     if v is not None and 1 <= v <= 7]
            turn = max(cands)[1] if cands else raw
        self.raw_turn, self.turn = raw, turn
        if raw != turn:
            board.problems.append(f"turn read as {raw}; following the match it's turn {turn}")
        board.turn = turn
        e = board.energy
        if e is None or (e != turn and (board.energy_conf < 0.6 or not 0 <= e <= turn + 4
                                        or (e > turn + 2 and board.energy_conf < 0.8))):
            if e is not None and e != turn:
                board.problems.append(f"energy read as {e}; used {turn}")
            board.energy = turn

    @staticmethod
    def _sig(board):
        return (len(board.hand), board.energy if board.energy_conf >= 0.6 else None,
                sum(len(l) for l in board.my_cards))

    def _grew(self, board):
        """Same turn, but the turn hadn't finished starting when it was advised: you've
        since drawn a card or got more Energy, and haven't played anything yet."""
        sig = getattr(self, "advised_sig", None)
        if sig is None:
            return False
        hand, energy, cards = self._sig(board)
        more_energy = energy is not None and sig[1] is not None and energy > sig[1]
        return cards == sig[2] and (hand > sig[0] or more_energy)

    def _note_seen(self, board):
        """Your own cards seen this match (for learning your deck)."""
        from .cards import base_name
        from .extra import is_created
        for where, names in ((self.seen_hand, [h["name"] for h in board.hand]),
                             (self.seen_board, [c["name"] for lane in board.my_cards for c in lane])):
            for n in set(names):
                b = base_name(n)
                if not b.startswith("Unknown") and not is_created(b):
                    self.seen.add(b)
                    where[b] = where.get(b, 0) + 1

    def _learn_deck(self):
        """After a match: cards you played that aren't in your deck list replace deck-list
        cards you haven't drawn in your last few matches."""
        self.deck_update = None
        if self.deck_file is None or not self.seen:
            return
        hist = []
        try:
            with open(self.deck_file) as f:
                hist = json.load(f).get("matches", [])
        except (OSError, ValueError):
            pass
        hist = (hist + [sorted(self.seen)])[-6:]
        try:
            with open(self.deck_file, "w") as f:
                json.dump({"matches": hist}, f)
        except OSError:
            pass
        deck = list(self.deck)
        # Only a card you surely played joins the list: seen among your played cards in two
        # readings, or in your hand and then played. One misread doesn't add a card.
        new = [n for n in sorted(self.seen) if n not in deck
               and (self.seen_board.get(n, 0) >= 2 or (self.seen_board.get(n, 0) >= 1 and self.seen_hand.get(n, 0) >= 1))]
        if not new:
            return
        recent = [set(m) for m in hist[-3:]]
        def last_seen(n):
            for k, m in enumerate(reversed(hist)):
                if n in m:
                    return k
            return 99
        spare = sorted([n for n in deck if not any(n in m for m in recent)], key=lambda n: -last_seen(n))
        removed, added = [], []
        for n in new:
            if len(deck) < 12:
                deck.append(n)
                added.append(n)
            elif spare:
                out = spare.pop(0)
                deck[deck.index(out)] = n
                removed.append(out)
                added.append(n)
        if added:
            self.deck = deck
            self.deck_update = (added, removed)

    def _not_in_deck(self, board):
        """Cards you have that aren't in the deck list you entered (created cards aside)."""
        from .cards import base_name
        from .extra import is_created
        deck = {base_name(n) for n in self.deck}
        seen = [h["name"] for h in board.hand] + [c["name"] for lane in board.my_cards for c in lane]
        out = []
        for n in seen:
            b = base_name(n)
            if b.startswith("Unknown") or b in deck or b in out or is_created(b):
                continue
            out.append(b)
        return out

    def feed(self, board, assume_stable=False):
        """Returns ("game_over" | "waiting" | "advice", advice or None).

        assume_stable: the caller already knows the screen has stopped changing
        (the app compares frames), so one reading is enough."""
        if board.phase == "game_over":
            was_playing = self.advised_turn is not None
            if was_playing and self.calibration is not None:
                won = outcome_from_board(board)
                later = [(t, p) for t, p in self.predictions if t >= 3] or list(self.predictions)
                if won is not None and later:
                    from .engine import honest
                    shown = [honest(p, t) for t, p in later]
                    self.calibration.record(sum(p for _, p in later) / len(later), won,
                                            shown=sum(shown) / len(shown), last=shown[-1])
                    self.model = self.calibration.adjust(self.base_model)
            if was_playing:
                self._learn_deck()
            self.reset()
            return ("game_over" if was_playing else "waiting"), None
        if board.phase != "my_turn" or (board.turn is None and not board.final):
            return "waiting", None
        if board.final_guess and self.turn is not None and self.turn < _last_turn(board) - 2:
            # "Final turn" from the button's picture alone, early in a followed match: doubt it.
            return "waiting", None

        key = _key(board)
        stable = assume_stable or key == self.last_key
        self.last_key = key
        if not stable:
            return "waiting", None
        raw = "final" if board.final else board.turn
        if raw == self.raw_turn and self.turn == self.advised_turn and not self._grew(board):
            return "waiting", None
        self._fix_turn_and_energy(board)
        if board.turn == self.advised_turn and not self._grew(board):
            return "waiting", None

        # Cards that weren't there at the start of last turn were played last turn.
        # (Not knowable for the first turn seen, e.g. when started mid-match.)
        # Each card is in your deck once, so a card that's now at another location moved.
        lanes_now = {}
        for i, lane in enumerate(board.my_cards):
            for c in lane:
                lanes_now.setdefault(c["name"], i)
        prev = self.prev_lanes or {}
        for nm, i in lanes_now.items():
            if nm in prev and prev[nm] != i and not nm.startswith("Unknown"):
                self.moved[nm] = self.moved.get(nm, 0) + 1
        now = {(i, j, c["name"]) for i, lane in enumerate(board.my_cards) for j, c in enumerate(lane)}
        if self.prev_turn_cards is not None:
            for k in now - self.prev_turn_cards:
                if k[2] not in prev:   # new on the board, not just moved
                    self.played_turn.setdefault(k, board.turn - 1)
                    self.played_by_name.setdefault(k[2], board.turn - 1)
        self.prev_turn_cards = now
        self.prev_lanes = lanes_now
        for i, lane in enumerate(board.my_cards):
            for j, c in enumerate(lane):
                c["played_turn"] = self.played_turn.get((i, j, c["name"]), self.played_by_name.get(c["name"]))
                c["moved"] = self.moved.get(c["name"], 0)

        self.advised_turn = board.turn
        self.advised_sig = self._sig(board)
        self._note_seen(board)
        if getattr(self, "on_think", None):
            try:
                self.on_think(f"Thinking…\n(turn {board.turn}, {board.energy} energy)")
            except Exception:
                pass
        notes = list(board.problems)
        extra = self._not_in_deck(board)
        if extra:
            names = extra[0] if len(extra) == 1 else ", ".join(extra[:-1]) + " and " + extra[-1]
            notes.append(f"{names} {'is' if len(extra) == 1 else 'are'}n't in your deck list, so the cards "
                         "you're likely to draw next may be off. Update your deck in the app.")
        g = game_from_state(board.to_state(self.deck), notes=notes)
        adv = advise(g, model=self.model, notes=notes, time_limit=self.time_limit)
        self.predictions.append((board.turn, adv.best.score))
        return "advice", adv


def track_record(path):
    """How the chances shown compared with your results, from the calibration file."""
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return "No matches recorded yet. Play with the advisor running; each finished match is added here."
    hist = [h for h in d.get("history", []) if len(h) >= 2]
    if not hist:
        return "No matches recorded yet."
    n = len(hist)
    wins = sum(1 for h in hist if h[1] == 1)
    draws = sum(1 for h in hist if h[1] == 0.5)
    lines = [f"Last {n} matches with the advisor: {wins} won, {n - wins - draws} lost"
             + (f", {draws} drawn" if draws else "") + "."]
    final = [(h[3], h[1]) for h in hist if len(h) >= 4]
    if final:
        lines.append("")
        lines.append("Win chance it showed on the last turn, and how those matches went:")
        for lo, hi, label in ((0.8, 1.01, "80% or more"), (0.6, 0.8, "60-79%"), (0.4, 0.6, "40-59%"),
                              (0.0, 0.4, "under 40%")):
            grp = [w for p, w in final if lo <= p < hi]
            if grp:
                won = sum(1 for w in grp if w == 1)
                lines.append(f"  said {label}: won {won} of {len(grp)}")
        avg_said = sum(p for p, _ in final) / len(final)
        avg_won = sum(w for _, w in final) / len(final)
        lines.append(f"On average it said {round(100 * avg_said)}% and you won {round(100 * avg_won)}%.")
        if len(final) < 10:
            lines.append("(Too few matches to judge yet; this gets meaningful after 20 or so.)")
    else:
        lines.append("Matches from before this version don't have the shown chances; new ones will.")
    mult = float(d.get("mult", 1.0))
    if abs(mult - 1) >= 0.03:
        lines.append("")
        lines.append(f"From your results it treats opponents as {abs(round(100 * (mult - 1)))}% "
                     f"{'stronger' if mult > 1 else 'weaker'} than its default.")
    return "\n".join(lines)
