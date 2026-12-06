"""Follow a match frame by frame and decide when to give advice.

Used by live.py (ADB) and the Android app. Feed it every screenshot; it
answers once per turn, on the first board that has held still for two frames.
"""
from __future__ import annotations

import json
import re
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


def _creatable(deck, locations):
    """Cards that a location in play or a card in your deck can give you (Orchis Forge's
    Sentinels, Vibranium Mines' Vibranium...): having one doesn't mean the deck list is wrong."""
    from .cards import get_card, CARDS
    from .locations import get_location
    blob = " ".join([get_location(n).text or "" for n in locations or [] if n] +
                    [get_card(n).text or "" for n in deck or []]).lower()
    if not blob:
        return set()
    return {n for n in CARDS if len(n) > 3 and n.lower() in blob}


# Locations that turn a card played there into another card
TRANSFORM_ON_PLAY = {"Tarnax IV"}
# Locations that put a copy of a card played there somewhere else
COPY_ELSEWHERE = {"Sinister London"}
# Locations that keep cards face down for a while (your own show as your card back)
NO_REVEAL = {"Lemuria"}


def _lasting(name):
    """Does this card's ability still matter once it's on the board (Ongoing, end of
    turn, Activate, moving...)? Unknown cards: assume not (only their Power is known)."""
    if name.startswith("Unknown"):
        return False
    from .cards import get_card
    d = get_card(name)
    hooks = ("after_turn", "ongoing_card", "ongoing_lane", "ongoing_opp", "lane_mult", "activate",
             "on_play_other", "start_of_turn", "end_of_game", "on_destroy", "on_move",
             "on_card_moved_here", "on_ally_destroyed", "hand_cost", "on_draw")
    return any(getattr(d, h, None) for h in hooks) or getattr(d, "move_limit", 0) or "move" in (d.text or "").lower()


class Session:
    def __init__(self, deck, model, calibration=None, time_limit=None, deck_file=None):
        self.deck = deck
        self.time_limit = time_limit
        self.deck_file = deck_file      # where the cards seen in recent matches are kept
        self.deck_update = None         # (added, removed) after a match changed the deck
        self.base_model = model
        self.calibration = calibration
        self.model = calibration.adjust(model) if calibration else model
        self.why = ""
        self.reset()

    def reset(self):
        self.last_key = None
        self.unstable_count = 0
        self.advised_turn = None
        self.advised_sig = None  # (hand size, Energy, your cards on board) at the last advice
        self.advised_opp = None  # the opponent's side then
        self.played_turn = {}
        self.prev_turn_cards = None
        self.prev_hand = None    # your hand at the last advice (card names)
        self.prev_hand_cards = None   # ...the ones surely named: (name, cost, power)
        self.prev_opp = None     # their cards at the last advice: [[(name, power, sure)] x3]
        self.prev_locations = []
        self.advised_plays = None
        self.retries = {}        # (turn, what) -> times looked again for a clearer reading
        self.prev_board = None   # your cards at the last advice: [[(name, power)] per location]
        self.seen = set()        # your cards seen this match
        self.seen_board = {}     # card -> readings it was seen among your played cards
        self.seen_hand = {}      # card -> readings it was seen in your hand
        self.seen_hand_sure = {}  # ...with its printed name read, or its picture a close match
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
        if getattr(board, "turn_guessed", False) and not board.final:
            self._follow_unread_turn(board)
            return
        raw = "final" if board.final else board.turn
        empty = not any(board.my_cards) and not any(board.opp_cards) and not any(board.my_power or [])
        if (empty and raw == 1 and self.turn is not None and self.turn > 1) or self._starts_new_match(board, raw):
            # The end screen was missed: this is a new match.
            self._new_match()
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

    def _follow_unread_turn(self, board):
        """The End Turn button is lit but its number couldn't be read. A new turn is only
        believed when the screen says so:
        - more Energy than when last advised: it fills up at the start of each turn and
          only goes down while you play; or
        - the cards were revealed and you drew: while you play, your cards only move from
          hand to board (their count together stays the same) and the opponent's side
          doesn't change; after a turn, you've drawn one more and their side has changed.
          (This covers a last turn with no more Energy than the turn before.)
        Moving on a turn by mistake would put the whole match a turn out, so both need
        to hold: a single misread isn't enough."""
        if self.turn is not None and self.turn >= 4 and any(getattr(board, "unrevealed", None) or []):
            # A location still to be revealed (all three are out by turn 3): a new match.
            self._new_match()
        e = board.energy if board.energy_conf >= 0.6 else None
        sig = getattr(self, "advised_sig", None)
        new = False
        if self.turn is not None and self.advised_turn == self.turn:
            if e is not None and e >= self.turn + 1 and (sig is None or sig[1] is None or e > sig[1]):
                new = True
            elif sig is not None:
                hand, energy, cards = self._sig(board)
                drew = hand + cards > sig[0] + sig[2] and hand >= 1
                opp_before = getattr(self, "advised_opp", None)
                opp_now = self._opp_sig(board)
                revealed = opp_before is not None and opp_now != opp_before and opp_now[1] >= opp_before[1]
                not_spent = e is None or sig[1] is None or e >= sig[1]
                new = drew and revealed and not_spent
        if self.turn is None:
            turn = board.turn   # not following a match: the Energy is the best guess
        elif new:
            turn = min(7, self.turn + 1)
        else:
            turn = self.turn
        if turn is None:
            return
        self.turn = turn   # raw_turn stays the last number actually read
        board.turn = turn
        if board.energy is None or board.energy_conf < 0.6 or not 0 <= board.energy <= turn + 4:
            board.energy = turn

    def _starts_new_match(self, board, raw):
        """A turn read clearly as 1 or 2 (3 at most) while following a match well past it:
        that match ended without its end screen being seen (a retreat, a missed frame) and
        a new one has begun. The turn only goes up within a match, so one more sign is
        needed: a location still to be revealed (all three are out by turn 3), or the
        Energy read clearly as that turn with almost nothing of yours on the board."""
        if self.turn is None or not isinstance(raw, int) or board.turn_conf < 0.6:
            return False
        if raw > 3 or self.turn < raw + 2:
            return False
        if any(getattr(board, "unrevealed", None) or []):
            return True
        energy_fits = board.energy == raw and board.energy_conf >= 0.6
        mine = sum(len(l) for l in board.my_cards)
        return raw <= 2 and energy_fits and mine <= 2

    def _new_match(self):
        """Start following a new match: what the last one showed of your deck is kept."""
        if self.advised_turn is not None:
            self._learn_deck()
        update = self.deck_update
        self.reset()
        self.deck_update = update

    def reading_deck(self, deck_list):
        """Your deck list for reading cards, plus the cards seen for sure in your hand or
        on your side this match that aren't in it yet (a card you've just added to your
        deck): they're yours, so a card in hand can be named as one of them."""
        from .cards import base_name
        from .extra import is_created
        out = list(deck_list or [])
        for n in sorted(set(self.seen_hand_sure) | {n for n, k in self.seen_board.items() if k >= 2}):
            b = base_name(n)
            if b not in out and not b.startswith("Unknown") and not is_created(b):
                out.append(b)
        return out

    @staticmethod
    def _opp_sig(board):
        """The opponent's side: Power at each location and how many cards."""
        return (tuple(board.opp_power or []), sum(len(l) for l in board.opp_cards))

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
                             (self.seen_board, [c["name"] for lane in board.my_cards for c in lane
                                               if not c.get("weak")])):
            for n in set(names):
                b = base_name(n)
                if not b.startswith("Unknown") and not is_created(b):
                    self.seen.add(b)
                    where[b] = where.get(b, 0) + 1
        for n in {h["name"] for h in board.hand if h.get("sure") or h.get("kept")}:
            b = base_name(n)
            if not b.startswith("Unknown") and not is_created(b):
                self.seen_hand_sure[b] = self.seen_hand_sure.get(b, 0) + 1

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
        # Learns faster than before, but never from one misread: a card in your hand on two
        # turns with its name read (or its picture a close match) joins too.
        new = [n for n in sorted(self.seen) if n not in deck
               and (self.seen_board.get(n, 0) >= 2
                    or (self.seen_board.get(n, 0) >= 1 and self.seen_hand.get(n, 0) >= 1)
                    or self.seen_hand_sure.get(n, 0) >= 2)]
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
        made = _creatable(self.deck, board.locations)
        out = []
        for n in seen:
            b = base_name(n)
            if b.startswith("Unknown") or b in deck or b in out or is_created(b) or b in made:
                continue
            out.append(b)
        return out

    def feed(self, board, assume_stable=False):
        """Returns ("game_over" | "waiting" | "advice", advice or None).

        assume_stable: the caller already knows the screen has stopped changing
        (the app compares frames), so one reading is enough. self.why: why not, when
        there's no advice ("advised" when this turn's advice was already given)."""
        self.why = ""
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
        if board.phase != "my_turn":
            self.why = "not your turn yet"
            return "waiting", None
        if board.final_guess and self.turn is not None and self.turn < _last_turn(board) - 2:
            # "Final turn" from the button's picture alone, early in a followed match: doubt
            # it, and follow the match instead (as when the number can't be read).
            board.final = board.final_guess = False
            board.turn_guessed = True
            board.turn = None
        if board.turn is None and not board.final and not (board.turn_guessed and self.turn is not None):
            self.why = "couldn't read the turn number"
            return "waiting", None

        key = _key(board)
        stable = assume_stable or key == self.last_key
        self.last_key = key
        if not stable:
            # During animations the board keeps changing. After several readings of the
            # same turn, give advice anyway so the advisor doesn't get stuck.
            self.unstable_count = getattr(self, "unstable_count", 0) + 1
            if self.unstable_count < 4 or board.turn is None:
                self.why = "waiting for the screen to settle"
                return "waiting", None
            # Force through after a few unstable frames on this turn
            self.why = "screen still animating; advising anyway"
        else:
            self.unstable_count = 0
        raw = "final" if board.final else board.turn
        if (not board.turn_guessed and raw == self.raw_turn and self.turn == self.advised_turn
                and not self._grew(board)):
            self.why = "advised"
            return "waiting", None
        self._fix_turn_and_energy(board)
        if board.turn is None:
            self.why = "couldn't read the turn number"
            return "waiting", None
        if board.turn == self.advised_turn and not self._grew(board):
            # (with the number unreadable: most likely still the turn already advised)
            self.why = "advised" if not board.turn_guessed else "advised?"
            return "waiting", None
        hand_unread = any("couldn't make out the cards in hand" in p for p in board.problems)
        if hand_unread:
            # Advice without your hand would be wrong ("Pass"): look again a few times first.
            key = (board.turn, "hand")
            self.retries[key] = self.retries.get(key, 0) + 1
            if self.retries[key] <= 3:
                board.phase = "retry"
                self.why = "couldn't read your hand; looking again"
                return "waiting", None

        self._keep_hand_names(board)
        self._name_from_hand(board)
        self._keep_opp_names(board)
        self._face_down_mine(board)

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
        self.advised_opp = self._opp_sig(board)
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
            # Softer warning; the engine still uses what's on screen
            notes.append(f"Deck note: {names} not in list (learning after match).")
        g = game_from_state(board.to_state(self.deck), notes=notes)
        adv = advise(g, model=self.model, notes=notes, time_limit=self.time_limit)
        self.advised_plays = [p for p in adv.best.play if len(p) == 2 and isinstance(p[1], int)]
        self.predictions.append((board.turn, adv.best.score))
        adv.doubts = self._doubts(board, extra, adv)
        if adv.doubts:
            # Surface vision issues clearly so the user knows to double-check
            adv.notes.append("Low confidence: check hand/locations if advice feels off.")
        adv.close = (len(adv.ranked) > 1 and adv.ranked[0].score - adv.ranked[1].score < 0.03
                     and adv.ranked[1].play != adv.ranked[0].play)
        return "advice", adv

    def _face_down_mine(self, board):
        """Your cards kept face down (Lemuria's turn): they show as your card back, with no
        Power badge, so the reader doesn't see them. A card advised last turn that has left
        your hand and isn't on the board is taken to be there, face down, where it was
        advised."""
        from collections import Counter
        from .cards import base_name
        locs = [l for l in list(board.locations) + list(getattr(self, "prev_locations", [])) if l]
        plays = getattr(self, "advised_plays", None)
        if not plays or not any(l in NO_REVEAL for l in locs):
            return
        if any("couldn't make out the cards in hand" in p for p in board.problems):
            return
        hand = Counter(base_name(h["name"]) for h in board.hand)
        on_board = Counter(c["name"] for lane in board.my_cards for c in lane)
        down = [[], [], []]
        for name, li in plays:
            if hand[name] or on_board[name]:
                continue
            if len(board.my_cards[li]) + len(down[li]) >= 4:
                continue
            down[li].append(name)
        if any(down):
            board.my_face_down = down
            from .engine import LANE_NAMES
            for li, names in enumerate(down):
                for n in names:
                    board.problems.append(f"your {n} at {LANE_NAMES[li]} is face down; counted as played there")

    def _keep_opp_names(self, board):
        """Their card at the same spot with the same Power as at the last advice is the same
        card: a name it was surely given then isn't replaced by a loose read now (Medusa
        read as "Echo" one turn and "Venus" the next), or lost when nothing is read."""
        prev = getattr(self, "prev_opp", None)
        sure = getattr(board, "opp_sure", None) or [[], [], []]
        if prev:
            for i in range(3):
                for k, p in enumerate(board.opp_cards[i]):
                    if k >= len(prev[i]) or k >= len(board.opp_named[i]):
                        continue
                    pn, pp, psure = prev[i][k]
                    now_sure = k < len(sure[i]) and sure[i][k]
                    if pn and psure and pp == p and board.opp_named[i][k] != pn and not now_sure:
                        board.opp_named[i][k] = pn
                        if k < len(sure[i]):
                            sure[i][k] = True
        self.prev_opp = [[(board.opp_named[i][k] if k < len(board.opp_named[i]) else None, p,
                           k < len(sure[i]) and sure[i][k])
                          for k, p in enumerate(board.opp_cards[i])] for i in range(3)]

    @staticmethod
    def _weak_hand_name(h):
        """A card in hand named only from its numbers, or not at all, or by a picture its
        Power doesn't bear out."""
        if h.get("sure") or h.get("kept"):
            return False
        n = h["name"]
        if n.startswith("Unknown") or h.get("maybe") or h.get("cut"):
            return True
        m, rp = h.get("match"), h.get("read_power")
        return m is not None and m > 0.45 and rp is not None and rp != h["power"]

    def _keep_hand_names(self, board):
        """A card surely named in your hand at the last advice, that you haven't played and
        isn't in your hand by name now, is still there: a card now named only from its
        numbers (or not at all) with that Cost, and a Power that fits what was read, is
        that card. (Odin's 10 read as "1" was named Hulk from the deck list.)"""
        from collections import Counter
        from .cards import base_name
        from .vision import _cut_off
        prev = getattr(self, "prev_hand_cards", None)
        hand_ok = not any("couldn't make out the cards in hand" in p for p in board.problems)
        if prev and hand_ok:
            now = Counter(base_name(h["name"]) for h in board.hand)
            on_board = Counter(c["name"] for lane in board.my_cards for c in lane)
            before = Counter(n for lane in (self.prev_board or []) for n, _, _ in lane)
            unknown_now = sum(v for n, v in on_board.items() if n.startswith("Unknown"))
            unknown_before = sum(v for n, v in before.items() if n.startswith("Unknown"))
            missing = []
            for n, cost, power in prev:
                if now[n] > 0:
                    now[n] -= 1
                elif on_board[n] > before[n]:
                    before[n] += 1      # played
                else:
                    missing.append((n, cost, power))
            # (an unrecognised card newly on the board may be the one that left your hand)
            if missing and unknown_now <= unknown_before:
                for n, cost, power in missing:
                    fits = [h for h in board.hand if self._weak_hand_name(h)
                            and (h["cost"] == cost or (h.get("lowered") and h["cost"] < cost))
                            and (h.get("read_power") is None or h["read_power"] == power
                                 or _cut_off(h["read_power"], power))]
                    if len(fits) != 1:
                        continue
                    h = fits[0]
                    if h.get("note"):
                        board.problems = [p for p in board.problems if p != h["note"]]
                    h.update(name=n, power=power, maybe=None, cut=False, note=None, kept=True)
                    if not h.get("lowered"):
                        h["cost"] = cost
        if hand_ok:
            self.prev_hand_cards = [
                (base_name(h["name"]), h["cost"], h["power"]) for h in board.hand
                if h["name"] != "?" and not h["name"].startswith("Unknown") and not h.get("maybe")
                and not self._weak_hand_name(h) and (h.get("kept") or h.get("sure") or not h.get("note"))]

    def _name_from_hand(self, board):
        """Name your cards on the board that the reader couldn't recognise, from what it
        knew at the last advice: a card where the same card was (same place, same Power);
        a card that's gone from where it was (it moved here); or a card that left your
        hand (you played it). If none fits, an effect made it (a Squirrel, a Pizza Slice).
        A card stays in doubt only if its name matters from now on: if every name it
        could have has no lasting ability, its Power on screen is all that counts."""
        from collections import Counter
        from .cards import base_name, get_card
        hand_now = Counter(base_name(h["name"]) for h in board.hand)
        maybe_before = getattr(self, "prev_maybe", {})   # hand guesses: name -> other names it could be
        prev = self.prev_board
        hand_ok = not any("couldn't make out the cards in hand" in p for p in board.problems)
        # (a copy made last turn can show up after that location is gone: Eternals' Ark
        # flooded Sinister London)
        copying = any(l in COPY_ELSEWHERE for l in list(board.locations) + list(getattr(self, "prev_locations", []))
                      if l)
        # A guessed picture match that names a card still in your hand is wrong (your deck
        # has one of each; only an effect like Sinister London's makes copies).
        for lane in board.my_cards:
            for c in lane:
                if c.get("weak") and hand_ok and hand_now[c["name"]] and not copying:
                    c["name"], c["weak"] = f"Unknown ({c['power']})", False
        # Guessed names are open to what's known below, and kept only if nothing is.
        guess = {id(c): c["name"] for lane in board.my_cards for c in lane if c.get("weak")}
        unknown = lambda c: (c["name"].startswith("Unknown") or id(c) in guess) and not c.get("hidden")
        resolved = Counter()
        settled = set()   # (location, position) of unrecognised cards that needn't be doubted
        if prev is None and board.turn == 1:
            # Nothing of yours can have been played before turn 1: anything there now was
            # put there by a location (a Rock, ...).
            for i, lane in enumerate(board.my_cards):
                for k, c in enumerate(lane):
                    if unknown(c):
                        resolved[i] += 1
                        settled.add((i, k))
        if prev is not None:
            todo = []
            # 1. Same place, same Power: the same card as last time (named or not).
            for i, lane in enumerate(board.my_cards):
                for k, c in enumerate(lane):
                    if not unknown(c):
                        continue
                    if k < len(prev[i]) and prev[i][k][1] == c["power"]:
                        name, was_settled = prev[i][k][0], prev[i][k][2]
                        if not name.startswith("Unknown"):
                            c["name"], c["weak"] = name, False
                        if not name.startswith("Unknown") or was_settled:
                            resolved[i] += 1
                            settled.add((i, k))
                        continue
                    # 1b. Same place, Power changed a little (Mosh Pit's +1, a buff): the
                    # same card, as long as nothing left this location (which would shift
                    # the cards after it) and that name isn't somewhere else now.
                    if k < len(prev[i]) and c["power"] is not None and prev[i][k][1] is not None \
                            and abs(c["power"] - prev[i][k][1]) <= 5 and len(lane) >= len(prev[i]):
                        name = prev[i][k][0]
                        here_before = Counter(n for n, _, _ in prev[i] if not n.startswith("Unknown"))
                        here_now = Counter(x["name"] for x in lane)
                        # (more of that name elsewhere than before: it may have moved there)
                        elsewhere = sum(1 for j, l2 in enumerate(board.my_cards) if j != i
                                        for x in l2 if x["name"] == name)
                        before_elsewhere = sum(1 for j, l2 in enumerate(prev) if j != i
                                               for n, _, _ in l2 if n == name)
                        stayed = all(here_now[n] + (1 if n == name else 0) >= m for n, m in here_before.items())
                        if not name.startswith("Unknown") and stayed and elsewhere <= before_elsewhere:
                            c["name"], c["weak"] = name, False
                            resolved[i] += 1
                            settled.add((i, k))
                            continue
                    todo.append((i, k, c))
            now = Counter(c["name"] for lane in board.my_cards for c in lane if id(c) not in guess)
            before = Counter(n for lane in prev for n, _, _ in lane)
            # (cards that arrived since the last advice and are named for sure: the ones a
            # copying location could have copied)
            arrived = now - before
            # 2. Known cards gone from where they were: moved (or destroyed).
            gone = [(n, p) for lane in prev for n, p, _ in lane
                    if not n.startswith("Unknown") and now[n] < before[n]]
            # 3. Cards that left your hand, less those recognised as newly played.
            left = (self.prev_hand - hand_now) if self.prev_hand is not None and hand_ok else Counter()
            left = left - Counter({n: max(0, now[n] - before[n]) for n in now})
            # Clear matches first (moved with the same Power, or played with its own Power),
            # then whatever is left over.
            for strict in (True, False):
                for i, k, c in list(todo):
                    # Tarnax IV turns a card played there into another of the same Cost: a
                    # new card there isn't the one that left your hand.
                    transformed = i < len(board.locations) and board.locations[i] in TRANSFORM_ON_PLAY
                    moved = [n for n, p in gone if p == c["power"]]
                    played = [] if transformed else sorted(set(left.elements()))
                    exact = [n for n in played if get_card(n).power == c["power"]]
                    # Sinister London: a copy of the card just played there, with its Power
                    copies = sorted({x["name"] for lane in board.my_cards for x in lane
                                     if x is not c and arrived[x["name"]] and x["power"] == c["power"]
                                     and id(x) not in guess}) if copying else []
                    pick = None
                    if len(set(moved)) == 1:
                        pick = moved[0]
                        gone.remove(next(x for x in gone if x[0] == pick))
                    elif not moved and len(exact) == 1:
                        pick = exact[0]
                    elif not moved and not exact and len(copies) == 1:
                        pick = copies[0]
                    elif not strict and not moved and len(played) == 1:
                        pick = played[0]
                    if pick:
                        if not pick.startswith("Unknown"):
                            c["name"], c["weak"] = pick, False
                        if left[pick] > 0:
                            left[pick] -= 1
                        todo.remove((i, k, c))
                        if any(_lasting(n) for n in maybe_before.get(pick, ())):
                            continue   # it was only a guess in hand, and the guess matters
                        resolved[i] += 1
                        settled.add((i, k))
                    elif not strict and id(c) in guess:
                        todo.remove((i, k, c))   # nothing known says otherwise: keep the guess
                    elif not strict:
                        cands = moved + played + [n for n, _ in gone]
                        if transformed and not moved:
                            # a random card: what's on screen (its Power) is all that's known
                            todo.remove((i, k, c))
                            resolved[i] += 1
                            settled.add((i, k))
                        elif all(not _lasting(n) for n in cands):
                            # made by an effect (no candidates), or every candidate is just Power
                            todo.remove((i, k, c))
                            resolved[i] += 1
                            settled.add((i, k))
        if resolved:
            kept = []
            for p in board.problems:
                m = re.search(r"didn't recognise one of your cards at location (\d)", p)
                if m and resolved[int(m.group(1)) - 1] > 0:
                    resolved[int(m.group(1)) - 1] -= 1
                    continue
                kept.append(p)
            board.problems = kept
        if not any("couldn't make out the cards in hand" in p for p in board.problems):
            self.prev_hand = hand_now
        self.prev_maybe = {base_name(h["name"]): h["maybe"] for h in board.hand if h.get("maybe")}
        self.prev_locations = list(board.locations)
        self.prev_board = [[(c["name"], c["power"], (i, k) in settled or not unknown(c))
                            for k, c in enumerate(lane)] for i, lane in enumerate(board.my_cards)]

    def _doubts(self, board, not_in_deck, adv):
        out = self._doubts_list(board, not_in_deck, adv)
        # Retreating can't be undone: when the reading needed correcting anywhere on the
        # board, say so, so the totals get a look before following it.
        if getattr(adv, "cubes", "") == "RETREAT" and not out:
            fixed = [p for p in board.problems if any(w in p for w in (
                "didn't add up", "was read as", "first digit was cut off", "is hidden", "couldn't read power"))]
            if fixed:
                out.append("check the totals before retreating")
            for p in board.problems:
                m = re.search(r"card in hand was named (.+?) from your deck", p)
                if m:
                    out.append(f"is {m.group(1)} in your hand? Check before retreating")
        return out

    def _doubts_list(self, board, not_in_deck, adv):
        """Anything that could make this advice wrong, in a few words; empty when the
        reading is clear, adds up and every card and location in play is modelled."""
        from .vision import doubts_from
        out = doubts_from(board)
        # A card that isn't in your deck list is said in the details, not as a doubt: it
        # was read off the screen, and only the guess of what you'll draw next is affected.
        for n in adv.notes:
            m = re.match(r"(?:Left|Middle|Right) location '(.+?)' (?:\(|isn't)", n)
            if m and ("isn't modelled" in n or "isn't one I know" in n):
                out.append(f"{m.group(1)} not modelled")
            m = re.match(r"(Your|Their) total at (Left|Middle|Right) on screen is far from", n)
            if m:
                out.append(f"{m.group(2)} total misread? ({m.group(1).lower()} side)")
            m = re.match(r"(.+?)'s ability isn't modelled", n)
            if m:
                out.append(f"{m.group(1)} not modelled")
        return out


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
