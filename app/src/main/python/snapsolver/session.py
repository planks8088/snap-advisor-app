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

    def record(self, predicted, won):
        """predicted: average win chance given during the match; won: 1, 0.5 or 0."""
        residual = won - predicted
        self.mult = min(MULT_MAX, max(MULT_MIN, self.mult * math.exp(-0.1 * residual)))
        self.games += 1
        self.history = (self.history + [[round(predicted, 3), won]])[-50:]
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
    def __init__(self, deck, model, calibration=None, time_limit=None):
        self.deck = deck
        self.time_limit = time_limit
        self.base_model = model
        self.calibration = calibration
        self.model = calibration.adjust(model) if calibration else model
        self.reset()

    def reset(self):
        self.last_key = None
        self.advised_turn = None
        self.played_turn = {}
        self.prev_turn_cards = None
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
        if e is None or (e != turn and (board.energy_conf < 0.6 or not 0 <= e <= turn + 2)):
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
                later = [p for t, p in self.predictions if t >= 3] or [p for _, p in self.predictions]
                if won is not None and later:
                    self.calibration.record(sum(later) / len(later), won)
                    self.model = self.calibration.adjust(self.base_model)
            self.reset()
            return ("game_over" if was_playing else "waiting"), None
        if board.phase != "my_turn" or (board.turn is None and not board.final):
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
        now = {(i, j, c["name"]) for i, lane in enumerate(board.my_cards) for j, c in enumerate(lane)}
        if self.prev_turn_cards is not None:
            for k in now - self.prev_turn_cards:
                self.played_turn.setdefault(k, board.turn - 1)
        self.prev_turn_cards = now
        for i, lane in enumerate(board.my_cards):
            for j, c in enumerate(lane):
                c["played_turn"] = self.played_turn.get((i, j, c["name"]))

        self.advised_turn = board.turn
        self.advised_sig = self._sig(board)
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
