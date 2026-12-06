"""The app's Python side: the Kotlin capture service calls these functions.

start(files_dir, deck_json)  -> status text   (once, on a worker thread)
analyze(jpeg_path, names_json) -> JSON text   (once per captured frame)
"""
import json
import os
import time
import traceback

_state = {}


def start(files_dir, deck_json):
    os.environ["SNAP_DATA_DIR"] = files_dir
    os.makedirs(files_dir, exist_ok=True)
    from snapsolver import carddb
    from snapsolver.cards import CARDS, get_card
    from snapsolver.session import Calibration, Session, opponent_for

    status = [carddb.update()]
    deck = [n.strip() for n in json.loads(deck_json) if n and n.strip()]
    known = set(CARDS) | set(carddb.card_names(released_only=False))
    unknown = [n for n in deck if n not in known]
    if unknown:
        status.append("Not in the card list: " + ", ".join(unknown))
    model = opponent_for(deck, os.path.join(files_dir, "opponent_cache.json"))
    _state.update(
        deck=deck,
        stats={n: (get_card(n).cost, get_card(n).power) for n in list(CARDS) + deck},
        session=Session(deck, model, Calibration(os.path.join(files_dir, "calibration.json")),
                        time_limit=6.0, deck_file=os.path.join(files_dir, "seen_decks.json")),
        last=None,
    )
    return "\n".join(status)


def analyze(jpeg_path, names_json, stable=False, progress=None, reader=None):
    """progress: optional object with report(str), told when a new turn's advice starts.
    reader: optional object with read(x0, y0, x1, y1) -> the text in that part of the
    frame (the phone's text reader), used for one card's name at a time."""
    t0 = time.time()
    try:
        sess = _state["session"]
        sess.on_think = (lambda t: progress.report(t)) if progress is not None else None
        from PIL import Image
        from snapsolver.vision import read_board

        img = Image.open(jpeg_path)
        img.load()
        names = json.loads(names_json) if names_json else None
        button = hand_text = board_text = None
        phone_text = 0.0   # 7th entry: seconds the phone spent reading text before this call
        if names and len(names) > 6:
            try:
                phone_text = float(names[6]) / 1000.0
            except (TypeError, ValueError):
                pass
        if names and len(names) > 4:   # 5th entry: names on the cards in hand, with positions
            hand_text = names[4] if isinstance(names[4], list) else None
        if names and len(names) > 5:   # 6th entry: names on the board's cards
            board_text = names[5] if isinstance(names[5], list) else None
        if names and len(names) > 3:   # 4th entry: the End Turn button's text
            button, names = names[3], names[:3]
        ocr = None
        if reader is not None:
            def ocr(x0, y0, x1, y1):
                return str(reader.read(float(x0), float(y0), float(x1), float(y1)) or "")
        shown = []

        def on_turn(turn, final):
            # A new turn: say so straight away, so the bubble doesn't sit on last turn's
            # advice while the cards are read and the best play is worked out.
            if progress is None or sess.advised_turn is None:
                return
            if (turn is not None and turn > sess.advised_turn) or (final and sess.advised_turn < 6):
                shown.append(True)
                try:
                    progress.report("Reading the board…\n(turn " + ("final" if final else str(turn)) + ")")
                except Exception:
                    pass

        # (with the cards seen for sure this match that aren't in your list yet)
        board = read_board(img, deck_stats=_state["stats"], deck_list=sess.reading_deck(_state["deck"]),
                           location_names=names, button_text=button, hand_text=hand_text,
                           board_text=board_text, ocr=ocr, on_turn=on_turn)
        reading = time.time() - t0
        # Thinking time: about 8 seconds from the frame to the advice in all, so a slow
        # reading leaves less (never under 3 s, never over 6 s).
        sess.time_limit = max(3.0, min(6.0, 8.0 - reading - phone_text))
        state, adv = sess.feed(board, assume_stable=bool(stable))
        out = {"state": state, "turn": board.turn, "phase": board.phase, "why": getattr(sess, "why", "")}
        timing = f"Time: text {phone_text:.1f}s, reading {reading:.1f}s"
        if adv is not None:
            timing += f", thinking {adv.seconds:.1f}s ({sum(o.n for o in adv.ranked)} games, limit {sess.time_limit:.1f}s)"
        timing += f", total {phone_text + time.time() - t0:.1f}s"
        out["debug"] = _debug_text(board, adv, button, names, hand_text, board_text) + "\n" + timing
        if state == "waiting":
            out["debug"] = "No advice: " + (out["why"] or "-") + "\n" + out["debug"]
            last = _state.get("last")
            if shown and out["why"] in ("advised", "advised?") and last:
                # "Reading…" was shown, but it's the turn already advised: put that back.
                out["short"], out["long"] = last["short"], last["long"]
            elif out["why"] in ("couldn't read the turn number", "couldn't read your hand; looking again"):
                out["status"] = "Looking again…\n(" + out["why"].split(";")[0] + ")"
        if sess.deck_update:
            # (after a match, or when a new one started without its end screen being seen)
            added, removed = sess.deck_update
            sess.deck_update = None
            _set_deck(sess.deck)
            out["deck"] = sess.deck
            out["deck_note"] = "Deck updated: " + ", ".join(
                ["+" + n for n in added] + ["−" + n for n in removed])
        if state == "advice":
            doubts = list(getattr(adv, "doubts", []) or [])
            head = ""
            if doubts:
                # Not safe to follow blindly: say what to check, first thing in the bubble.
                # Kept short so the bubble stays above the board: the whole doubt is in the details.
                first = doubts[0] if len(doubts[0]) <= 46 else doubts[0][:44].rsplit(" ", 1)[0] + "…"
                head = "⚠ CHECK: " + first + (f" (+{len(doubts) - 1} more)" if len(doubts) > 1 else "") + "\n"
            sure = "" if doubts else " ✓"
            out["short"] = head + adv.short() + f"\n(turn {board.turn}, {board.energy} energy){sure}"
            if doubts:
                top = "Not sure about: " + "; ".join(doubts) + ".\nCheck these on screen before following the advice.\n\n"
            else:
                top = "✓ Reading checks out: every card and number was read clearly and adds up.\n\n"
            if getattr(adv, "close", False):
                top += "Close call: the next option below is about as good.\n\n"
            out["long"] = top + adv.long() + "\n\nWhat I read:\n" + board.summary()
            out["doubts"] = doubts
            _state["last"] = out
        return json.dumps(out)
    except Exception:
        return json.dumps({"state": "error", "error": traceback.format_exc()[-1500:]})


def _debug_text(board, adv, button, names, hand_text, board_text):
    """What the phone read and advised, printed under saved screenshots so a bad
    reading can be seen from the picture alone."""
    def lines(items):
        out = []
        for it in items or []:
            try:
                out.append(f"{it.get('t')}@{int(float(it.get('x')))},{int(float(it.get('y')))}")
            except (TypeError, ValueError, AttributeError):
                pass
        return out
    parts = []
    if adv is not None:
        parts.append("Advice: " + adv.short().replace("\n", " / "))
        parts.append("Doubts: " + ("; ".join(getattr(adv, "doubts", []) or []) or "none"))
    parts.append(board.summary())
    parts.append(f"Text read: button {button!r} · locations {list(names or [])!r}")
    parts.append("Hand names: " + (", ".join(lines(hand_text)) or "none"))
    single = [f"{h['name']}<-'{h['read']}'" for h in board.hand if h.get("read")]
    if single:
        parts.append("Card names read one by one: " + ", ".join(single))
    parts.append("Board names: " + (", ".join(lines(board_text)) or "none"))
    return "\n".join(parts)


def _set_deck(deck):
    """The session learned your deck: use it for reading cards too."""
    from snapsolver.cards import get_card
    _state["deck"] = list(deck)
    for n in deck:
        _state["stats"][n] = (get_card(n).cost, get_card(n).power)


def track_record(files_dir):
    """Text for the Track record screen."""
    try:
        from snapsolver.session import track_record as tr
        return tr(os.path.join(files_dir, "calibration.json"))
    except Exception:
        return "Couldn't read the track record:\n" + traceback.format_exc()[-600:]


# ---------------------------------------------------------------------------
# Deck builder
# ---------------------------------------------------------------------------

# Cards seen in your collection screenshots, ticked by default with the starter cards.
_KNOWN_OWNED = ["Ant Man", "Spider-Ham", "Squirrel Girl", "Wolfsbane", "Sentinel"]


def card_list(files_dir):
    """All collectible cards, for the owned-cards checklist (JSON list)."""
    os.environ.setdefault("SNAP_DATA_DIR", files_dir)
    from snapsolver import carddb
    from snapsolver.cards import get_card
    out = []
    for name in carddb.card_names(released_only=True):
        rec = carddb.card(name)
        source = (rec or {}).get("source") or ""
        if source in ("", "None"):
            continue  # alternate-mode and generated cards
        d = get_card(name)
        ability = d.text or ""
        if d.approx:
            ability += ("\n(Simplified: " if d.modelled else "\n(") + d.approx + ")"
        out.append({"name": name, "cost": d.cost, "power": d.power, "ability": ability,
                    "modelled": d.modelled, "starter": source == "Starter Card"})
    out.sort(key=lambda c: (c["cost"], c["name"]))
    return json.dumps(out)


def default_owned(deck_json):
    """Starter cards + your deck + cards seen in your collection."""
    from snapsolver import carddb
    starter = [n for n in carddb.card_names() if (carddb.card(n) or {}).get("source") == "Starter Card"]
    return json.dumps(sorted(set(starter + json.loads(deck_json) + _KNOWN_OWNED)))


def optimise(owned_json, deck_json, files_dir, progress=None):
    """Search for a stronger deck. progress: object with report(str), called as it goes."""
    try:
        os.environ.setdefault("SNAP_DATA_DIR", files_dir)
        from snapsolver.deckbuilder import describe, optimise as _optimise
        from snapsolver.session import opponent_for

        owned = json.loads(owned_json)
        deck = [n.strip() for n in json.loads(deck_json) if n and n.strip()]
        say = (lambda msg: progress.report(msg)) if progress is not None else None
        if say:
            say("Tuning the test opponent to your current deck…")
        model = opponent_for(deck, os.path.join(files_dir, "opponent_cache.json"))
        result = _optimise(owned, deck, model, progress=say)
        return json.dumps({"ok": True, "deck": result["deck"], "text": describe(result)})
    except Exception as e:
        return json.dumps({"ok": False, "text": f"Couldn't optimise: {e}",
                           "error": traceback.format_exc()[-1500:]})
