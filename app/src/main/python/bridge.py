"""The app's Python side: the Kotlin capture service calls these functions.

start(files_dir, deck_json)  -> status text   (once, on a worker thread)
analyze(jpeg_path, names_json) -> JSON text   (once per captured frame)
"""
import json
import os
import traceback

_state = {}


def start(files_dir, deck_json):
    os.environ["SNAP_DATA_DIR"] = files_dir
    os.makedirs(files_dir, exist_ok=True)
    from snapsolver import carddb
    from snapsolver.cards import CARDS, get_card
    from snapsolver.session import Session, opponent_for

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
        session=Session(deck, model),
        last=None,
    )
    return "\n".join(status)


def analyze(jpeg_path, names_json):
    try:
        from PIL import Image
        from snapsolver.vision import read_board

        img = Image.open(jpeg_path)
        img.load()
        names = json.loads(names_json) if names_json else None
        board = read_board(img, deck_stats=_state["stats"], deck_list=_state["deck"],
                           location_names=names)
        state, adv = _state["session"].feed(board)
        out = {"state": state, "turn": board.turn, "phase": board.phase}
        if state == "advice":
            out["short"] = adv.short()
            out["long"] = adv.long() + "\n\nWhat I read:\n" + board.summary()
            _state["last"] = out
        return json.dumps(out)
    except Exception:
        return json.dumps({"state": "error", "error": traceback.format_exc()[-1500:]})
