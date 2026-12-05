"""Follow a match frame by frame and decide when to give advice.

Used by live.py (ADB) and the Android app. Feed it every screenshot; it
answers once per turn, on the first board that has held still for two frames.
"""
from __future__ import annotations

import json
import os

from .engine import OpponentModel, advise, calibrate_opponent, game_from_state


def opponent_for(deck_list, cache_path):
    """Opponent model tuned to the deck's strength, cached per deck."""
    if not deck_list:
        return OpponentModel()
    key = "v2|" + "|".join(sorted(deck_list))  # v2: simulated play values Ongoing cards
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


def _key(board):
    return (board.turn, board.energy, tuple(board.my_power), tuple(board.opp_power),
            tuple(h["name"] for h in board.hand),
            tuple(tuple(c["name"] for c in lane) for lane in board.my_cards))


class Session:
    def __init__(self, deck, model):
        self.deck = deck
        self.model = model
        self.reset()

    def reset(self):
        self.last_key = None
        self.advised_turn = None
        self.played_turn = {}
        self.prev_turn_cards = None

    def feed(self, board):
        """Returns ("game_over" | "waiting" | "advice", advice or None)."""
        if board.phase == "game_over":
            was_playing = self.advised_turn is not None
            self.reset()
            return ("game_over" if was_playing else "waiting"), None
        if board.phase != "my_turn" or board.turn is None:
            return "waiting", None

        key = _key(board)
        stable = key == self.last_key
        self.last_key = key
        if not stable or board.turn == self.advised_turn:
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
        notes = list(board.problems)
        g = game_from_state(board.to_state(self.deck), notes=notes)
        return "advice", advise(g, model=self.model, notes=notes)
