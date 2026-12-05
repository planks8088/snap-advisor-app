"""Find a stronger 12-card deck from the cards you own, by simulation.

Each candidate deck plays a few hundred simulated games from turn 1 against
an opponent as strong as your current deck, so a score above 50% means
"better than what you have". The search swaps one card at a time and keeps a
swap only when the longer test confirms it.

Cards whose abilities the engine doesn't model play as if they had none, so
they can be undervalued; the result lists the ones involved.
"""
from __future__ import annotations

import time

from .cards import get_card
from .engine import _opening_rollout

DECK_SIZE = 12


def score(deck, model, n, start=0):
    """Share of simulated games won from turn 1. Same seeds for every deck, so
    differences between decks aren't just luck of the draw."""
    return sum(_opening_rollout(deck, s, model) for s in range(start, start + n)) / n


def _quick_value(name):
    d = get_card(name)
    return (d.power + (3 if d.has_ongoing or d.on_reveal else 0)) / max(1, d.cost) + 0.2 * d.cost


def optimise(owned, deck, model, progress=None, quick=60, confirm=400, max_swaps=4,
             max_candidates=25, time_limit=600):
    """Returns dict: deck, start_score, score, swaps [(out, in, gain)], unmodelled,
    not_owned (cards in your deck list that aren't ticked as yours: left out).
    Only ticked cards are ever suggested."""
    t0 = time.time()
    say = progress or (lambda msg: None)
    owned_set = set(owned)
    listed = list(dict.fromkeys(deck))
    not_owned = [c for c in listed if c not in owned_set]
    current = [c for c in listed if c in owned_set][:DECK_SIZE]
    pool = [c for c in dict.fromkeys(owned) if c not in current]
    if len(current) < DECK_SIZE:
        # Fill a short deck with the best-looking cards first.
        pool.sort(key=_quick_value, reverse=True)
        while len(current) < DECK_SIZE and pool:
            current.append(pool.pop(0))
    if len(current) < DECK_SIZE:
        raise ValueError(f"need at least {DECK_SIZE} cards; only {len(current)} ticked")

    if not_owned:
        say("Left out (not ticked as yours): " + ", ".join(not_owned))
    say("Testing your current deck…")
    start = base = score(current, model, confirm)
    swaps = []
    for step in range(max_swaps):
        candidates = sorted((c for c in pool if c not in current), key=_quick_value, reverse=True)
        candidates = candidates[:max_candidates]
        if not candidates:
            break
        base_quick = score(current, model, quick)
        results = []
        for k, card in enumerate(candidates):
            if time.time() - t0 > time_limit:
                break
            say(f"Round {step + 1}: trying {card} ({k + 1}/{len(candidates)})")
            best = None
            for out in current:
                trial = [x for x in current if x != out] + [card]
                sc = score(trial, model, quick)
                if best is None or sc > best[0]:
                    best = (sc, out)
            results.append((best[0], card, best[1]))
        results.sort(reverse=True)

        chosen = None
        for sc, card, out in results[:3]:
            if sc <= base_quick:
                break
            say(f"Round {step + 1}: double-checking {out} → {card}")
            trial = [x for x in current if x != out] + [card]
            full = score(trial, model, confirm)
            if full > base + 0.015 and (chosen is None or full > chosen[0]):
                chosen = (full, card, out, trial)
        if chosen is None or time.time() - t0 > time_limit:
            break
        full, card, out, trial = chosen
        swaps.append((out, card, round(full - base, 3)))
        base, current = full, trial
        pool.append(out)

    unmodelled = sorted({c for c in list(owned) + list(deck) if not get_card(c).modelled})
    assert all(c in owned_set for c in current)
    return {"deck": current, "start_score": round(start, 3), "score": round(base, 3),
            "swaps": swaps, "unmodelled": unmodelled, "seconds": round(time.time() - t0, 1),
            "not_owned": not_owned}


def describe(result):
    lines = []
    if result.get("not_owned"):
        lines.append("In your deck list but not ticked as yours, so left out: "
                     + ", ".join(result["not_owned"]) + ". (If you do own one, tick it and optimise again.)")
        lines.append("")
    if result["swaps"]:
        lines.append("Suggested changes:")
        for out, card, gain in result["swaps"]:
            lines.append(f"  − {out}  →  + {card}   (+{round(100 * gain)}%)")
    else:
        lines.append("No swap from your ticked cards made the deck clearly stronger.")
    lines.append(f"Win chance vs an opponent as strong as your current deck: "
                 f"{round(100 * result['start_score'])}% → {round(100 * result['score'])}%")
    lines.append("")
    lines.append("Deck:")
    for name in sorted(result["deck"], key=lambda n: (get_card(n).cost, n)):
        d = get_card(name)
        lines.append(f"  {d.cost}  {name} ({d.power})")
    if result["unmodelled"]:
        lines.append("")
        lines.append("Abilities not modelled (judged as plain cards, so maybe undervalued): "
                     + ", ".join(result["unmodelled"]))
    return "\n".join(lines)
