"""Read a Marvel Snap board from a phone screenshot.

Coordinates are measured on a 1080x2316 screenshot (the phone this was built
on) and scaled by screen width for other phones. Everything returned comes
with enough detail to check it (see Board.summary()).
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps

from .digits import glyphs, read_number
from .locations import is_known

REF_W, REF_H = 1080, 2316
DATA = os.path.join(os.path.dirname(__file__), "data")
ART_FILE = os.path.join(DATA, "art.npz")
ART_SIZE = (12, 14)

# Badge centres of the power numbers above (opponent) and below (you) each location.
LANE_OPP = [(187, 938), (540, 912), (893, 938)]
LANE_ME = [(183, 1248), (540, 1222), (898, 1248)]
# Location name bands: (x0, x1, y centre)
LOC_NAME = [(40, 340, 1020), (392, 692, 995), (745, 1045, 1020)]
LOC_TEXT = [(40, 340, 1055, 1205), (392, 692, 1030, 1180), (745, 1045, 1055, 1205)]
# Power badges of your cards, per location, in play order.
MY_SLOTS = [
    [(158, 1316), (320, 1320), (158, 1520), (320, 1522)],
    [(524, 1294), (679, 1294), (531, 1495), (684, 1497)],
    [(888, 1320), (1040, 1320), (888, 1522), (1040, 1522)],
]
# Power badges of the opponent's cards (near row first).
OPP_SLOTS = [
    [(178, 704), (320, 704), (180, 515), (320, 518)],
    [(529, 678), (667, 676), (530, 485), (662, 485)],
    [(874, 702), (1018, 702), (874, 507), (1018, 507)],
]
ENERGY = (537, 2160)
TURN_BOX = (845, 2165, 975, 2235)
RETREAT_BOX = (20, 2100, 320, 2220)
HAND_Y = (1735, 2060)       # band the hand occupies
HAND_ART_Y = (1795, 1945)   # art rows used for matching cards in hand
HAND_COST_TO_POWER = 173    # x distance between cost and power badge centres
HAND_CARD_ART_W = 135       # left part of the art used for matching
HAND_BADGE_Y = 1772         # cost badges sit around here (cards are fanned a little)


# ---------------------------------------------------------------------------
# Image helpers
# ---------------------------------------------------------------------------

class Screen:
    """A screenshot with coordinates in the 1080x2316 reference frame."""

    def __init__(self, img: Image.Image):
        img = img.convert("RGB")
        self.scale = img.width / REF_W
        if abs(self.scale - 1) > 0.01:
            img = img.resize((REF_W, round(img.height / self.scale)), Image.BILINEAR)
        self.img = img
        self.a = np.asarray(img)
        # Taller or shorter phones: assume the board stays centred.
        self.dy = (img.height - REF_H) // 2
        self.aspect_ok = abs(img.height - REF_H) <= 40

    def crop(self, x0, y0, x1, y1):
        y0 += self.dy
        y1 += self.dy
        h, w = self.a.shape[:2]
        return self.a[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]

    def crop_img(self, x0, y0, x1, y1):
        return self.img.crop((x0, y0 + self.dy, x1, y1 + self.dy))


def _orange(c: np.ndarray) -> np.ndarray:
    c = c.astype(np.int16)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    return (r > 195) & (g > 70) & (g < 205) & (b < 120) & (r - g > 45)


def _box_sum(ii, y0, x0, h, w):
    return ii[y0 + h, x0 + w] - ii[y0, x0 + w] - ii[y0 + h, x0] + ii[y0, x0]


# How each kind of number is cropped: half width, top, bottom (relative to the
# badge centre), max digits, brightness floor, and glyph height range as a
# fraction of the crop height.
BADGES = {
    "lane": dict(hw=42, top=34, bottom=34, digits=2, floor=150, min_h=0.5, max_h=0.85),
    "card": dict(hw=27, top=27, bottom=27, digits=2, floor=150, min_h=0.38, max_h=0.68),
    "cost": dict(hw=30, top=34, bottom=40, digits=1, floor=140, min_h=0.38, max_h=0.66),
    "power": dict(hw=34, top=36, bottom=40, digits=2, floor=140, min_h=0.36, max_h=0.66),
    "energy": dict(hw=50, top=50, bottom=50, digits=2, floor=170, min_h=0.4, max_h=0.9),
}


def badge_crop(scr: Screen, kind, x, y):
    k = BADGES[kind]
    return scr.crop(x - k["hw"], y - k["top"], x + k["hw"], y + k["bottom"])


def badge_glyphs(scr: Screen, kind, x, y):
    k = BADGES[kind]
    return glyphs(badge_crop(scr, kind, x, y), min_h=k["min_h"], max_h=k["max_h"], floor=k["floor"])


def read_badge(scr: Screen, kind, x, y):
    k = BADGES[kind]
    # Location totals and card Power can go below zero (Negative Zone, Hobgoblin...)
    return read_number(badge_crop(scr, kind, x, y), k["digits"], k["floor"],
                       min_h=k["min_h"], max_h=k["max_h"], signed=kind in ("lane", "card", "power"))


def find_badges(scr: Screen, cx, cy, search=(20, 16), bw=38, bh=42, ring=8, top=6):
    """Candidate positions of an orange power badge near (cx, cy), best first:
    list of (x, y, score). Nearby glows can outscore the badge itself, so callers
    try the candidates until one holds a readable number."""
    sx, sy = search
    x0, y0 = cx - sx - bw // 2 - ring, cy - sy - bh // 2 - ring
    region = scr.crop(x0, y0, cx + sx + bw // 2 + ring + 1, cy + sy + bh // 2 + ring + 1)
    if region.size == 0:
        return []
    m = _orange(region).astype(np.int32)
    ii = np.zeros((m.shape[0] + 1, m.shape[1] + 1), np.int64)
    ii[1:, 1:] = m.cumsum(0).cumsum(1)
    H, W = m.shape
    cands = []
    for yy in range(ring, H - bh - ring, 2):
        for xx in range(ring, W - bw - ring, 2):
            inner = _box_sum(ii, yy, xx, bh, bw) / (bw * bh)
            if inner < 0.38:
                continue
            outer_all = _box_sum(ii, yy - ring, xx - ring, bh + 2 * ring, bw + 2 * ring)
            ring_frac = (outer_all - inner * bw * bh) / ((bw + 2 * ring) * (bh + 2 * ring) - bw * bh)
            s = inner - 0.6 * ring_frac
            if s >= 0.2:
                cands.append((s, x0 + xx + bw // 2, y0 + yy + bh // 2))
    cands.sort(reverse=True)
    picked = []
    for s, x, y in cands:
        if all(abs(x - px) > 6 or abs(y - py) > 6 for px, py, _ in picked):
            picked.append((x, y, s))
        if len(picked) >= top:
            break
    return picked


def find_badge(scr: Screen, cx, cy, **kw):
    """Best badge position near (cx, cy) as (x, y, score), or None."""
    c = find_badges(scr, cx, cy, **kw)
    return c[0] if c else None


def find_card_badge(scr: Screen, cx, cy):
    """A card's power badge near (cx, cy): (x, y, power or None), or None if no card."""
    cands = find_badges(scr, cx, cy)
    if not cands:
        return None
    for x, y, _ in cands:
        power, _ = read_badge(scr, "card", x, y)
        if power is not None:
            return x, y, power
    x, y, _ = cands[0]
    return x, y, None


# ---------------------------------------------------------------------------
# Card art
# ---------------------------------------------------------------------------

_art = None
USER_ART_FILE = os.path.join(os.environ.get("SNAP_DATA_DIR") or DATA, "art_learned.npz")


def _art_lib():
    """Card art the reader knows: from the training screenshots plus cards it
    learned by itself during play (see learn_art)."""
    global _art
    if _art is None:
        full, left, names = [], [], []
        for path in (ART_FILE, USER_ART_FILE):
            if os.path.exists(path):
                d = np.load(path, allow_pickle=False)
                full.append(d["full"].astype(np.float32))
                left.append(d["left"].astype(np.float32))
                names += list(d["names"])
        empty = np.zeros((0, ART_SIZE[1], ART_SIZE[0], 3), np.float32)
        _art = (np.concatenate(full) if full else empty, np.concatenate(left) if left else empty,
                [str(n) for n in names])
    return _art


def learn_art(name: str, full_crop: Image.Image):
    """Remember what a card looks like (from a hand card identified by its stats)."""
    global _art
    full = art_thumb(full_crop)[None]
    w, h = full_crop.size
    left = art_thumb(full_crop.crop((0, 0, int(w * HAND_CARD_ART_W / (HAND_COST_TO_POWER - 10)), h)))[None]
    names = [name]
    if os.path.exists(USER_ART_FILE):
        d = np.load(USER_ART_FILE, allow_pickle=False)
        full = np.concatenate([d["full"].astype(np.float32), full])
        left = np.concatenate([d["left"].astype(np.float32), left])
        names = [str(n) for n in d["names"]] + names
    np.savez_compressed(USER_ART_FILE, full=full.astype(np.uint8), left=left.astype(np.uint8),
                        names=np.array(names))
    _art = None


def art_thumb(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB").resize(ART_SIZE, Image.BOX)).astype(np.float32)


def _z(a):
    """Normalise brightness and contrast per colour channel (greyed-out cards still match)."""
    m = a.mean(axis=(-3, -2), keepdims=True)
    s = a.std(axis=(-3, -2), keepdims=True) + 1e-3
    return (a - m) / s


_zlib = {}


def identify(img: Image.Image, part="full", allowed=None):
    """Best matching card name for an art crop. Returns (name, distance); a correct
    match is usually under 0.7, a card the reader doesn't know is around 0.9+."""
    full, left, names = _art_lib()
    if not names:
        return None, 999.0
    key = (part, id(full))
    if key not in _zlib:
        _zlib.clear()
        _zlib[key] = _z(full if part == "full" else left)
    d = np.abs(_zlib[key] - _z(art_thumb(img))).mean(axis=(1, 2, 3))
    best_name, best_d = None, 999.0
    for n, dist in zip(names, d):
        if allowed is not None and n not in allowed:
            continue
        if dist < best_d:
            best_name, best_d = n, float(dist)
    return best_name, best_d


def board_art_box(bx, by):
    return (bx - 112, by + 18, bx - 12, by + 125)


def hand_art_box(cost_x, by=1760):
    return (cost_x + 5, by + 30, cost_x + HAND_COST_TO_POWER - 5, by + 190)


# ---------------------------------------------------------------------------
# Text (location names) via Tesseract, if installed
# ---------------------------------------------------------------------------

def _tesseract(img: Image.Image, psm=7):
    exe = shutil.which("tesseract")
    if not exe:
        return None
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        img.save(f.name)
        try:
            out = subprocess.run([exe, f.name, "-", "--psm", str(psm)], capture_output=True,
                                 text=True, timeout=10).stdout
        finally:
            os.unlink(f.name)
    return " ".join(out.split())


def _white_text(c: np.ndarray, scale=2) -> Image.Image:
    mn = c.min(axis=2)
    img = Image.fromarray(((mn > 200) * 255).astype(np.uint8))
    img = img.resize((img.width * scale, img.height * scale))
    return ImageOps.invert(img)


def match_location(raw: str):
    """Snap OCR text to a known location name, else return the cleaned text."""
    raw = raw.replace("’", "'").replace("‘", "'")
    clean = "".join(ch for ch in raw if ch.isalnum() or ch in " '-").strip(" -'")
    if len(clean.replace(" ", "")) < 4:
        return None  # an unrevealed location, or noise
    from .locations import all_names
    keys = {n.lower(): n for n in all_names()}
    hit = difflib.get_close_matches(clean.lower(), list(keys), n=1, cutoff=0.75)
    return keys[hit[0]] if hit else clean


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------

@dataclass
class Board:
    phase: str = "unknown"          # "my_turn", "not_my_turn", "game_over"
    turn: int | None = None
    energy: int | None = None
    turn_conf: float = 0.0
    energy_conf: float = 0.0
    final: bool = False             # the End Turn button says "FINAL TURN" instead of "t/6"
    final_guess: bool = False       # ...worked out from the button's picture, not its text
    locations: list = field(default_factory=lambda: [None, None, None])
    location_text: list = field(default_factory=lambda: ["", "", ""])
    my_power: list = field(default_factory=lambda: [None, None, None])
    opp_power: list = field(default_factory=lambda: [None, None, None])
    my_cards: list = field(default_factory=lambda: [[], [], []])
    opp_cards: list = field(default_factory=lambda: [[], [], []])
    opp_named: list = field(default_factory=lambda: [[], [], []])   # their cards' names, None if unknown
    hand: list = field(default_factory=list)  # dicts: name, cost, power, match
    problems: list = field(default_factory=list)

    def to_state(self, deck_list):
        """Engine input (see engine.game_from_state)."""
        return {
            "turn": self.turn,
            "energy": self.energy if self.energy is not None else self.turn,
            "locations": self.locations,
            "my_cards": [[{"name": c["name"], "power": c["power"], "played_turn": c.get("played_turn"),
                           "moved": c.get("moved", 0)}
                          for c in lane] for lane in self.my_cards],
            "my_power": [p if p is not None else 0 for p in self.my_power],
            "opp_power": [p if p is not None else 0 for p in self.opp_power],
            "opp_count": [len(l) for l in self.opp_cards],
            "opp_cards": [[c for c in lane] for lane in self.opp_cards],
            "opp_named": [list(lane) for lane in self.opp_named],
            "hand": [h["name"] for h in self.hand],
            "hand_stats": {h["name"]: (h["cost"], h["power"]) for h in self.hand},
            "deck_list": deck_list,
        }

    def summary(self):
        lanes = []
        for i, nm in enumerate(("L", "M", "R")):
            loc = self.locations[i] or "?"
            mine = ", ".join(f"{c['name']} {c['power']}" for c in self.my_cards[i]) or "-"
            named = self.opp_named[i] if i < len(self.opp_named) else []
            theirs = ", ".join(f"{(named[k] if k < len(named) and named[k] else '?')} {p}"
                               for k, p in enumerate(self.opp_cards[i])) or "-"
            lanes.append(f"{nm} {loc}: you {self.my_power[i]} ({mine}) vs {self.opp_power[i]} ({theirs})")
        hand = ", ".join(f"{h['name']} {h['cost']}/{h['power']}" for h in self.hand) or "-"
        lines = [f"Phase {self.phase} · turn {self.turn} · energy {self.energy}", *lanes, f"Hand: {hand}"]
        lines += [f"! {p}" for p in self.problems]
        return "\n".join(lines)


ORB_BOX = (477, 2100, 597, 2220)


def _phase(scr: Screen) -> str:
    """"in_game" while the blue energy orb is on screen; "game_over" when neither
    the orb nor the Retreat button is (the end screen). Retreat alone isn't enough:
    it isn't shown on turn 1."""
    orb = scr.crop(*ORB_BOX).astype(np.int16)
    if orb.size and orb[..., 1].mean() > 80 and orb[..., 2].mean() > 180:
        return "in_game"
    c = scr.crop(*RETREAT_BOX).astype(np.int16)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    red = ((r > 110) & (r > 2 * g) & (r > 2 * b)).mean()
    return "in_game" if red > 0.04 else "game_over"


END_TURN_BOX = (740, 2100, 1060, 2270)


def button_active(scr: Screen) -> bool:
    """The End Turn button is lit (white letters) when you can play. While the
    turn is still starting (cards being drawn, locations revealing, energy
    filling up) or while waiting for the opponent, it is dimmed."""
    c = scr.crop(*END_TURN_BOX).astype(np.int16)
    if c.size == 0:
        return True
    white = (c.min(axis=-1) > 200).mean()
    return white > 0.02


def parse_button(text):
    """The End Turn button's text, as read by the phone's text recognition:
    a turn number, "final", or None (no usable text)."""
    if not text or not text.strip():
        return None
    t = text.lower().replace("\n", " ")
    m = re.search(r"([1-8])\s*/\s*[0-9a-z]", t)
    if m:
        return int(m.group(1))
    # "FINAL TURN" in a slanted font: allow for I read as l, 1 or |, A as 4, and a lost letter
    w = re.sub(r"[^a-z]", "", t.translate(str.maketrans("1|!4", "iiia")))
    if re.search(r"f[il]na|[il]nalt|nalturn", w):
        return "final"
    return None   # anything else: fall back to reading the digit from the image


def button_words(scr: Screen) -> bool:
    """Words, not "t/6", in bright letters on the End Turn button: on the last turn it
    reads "FINAL TURN". (Words in dim letters, while waiting, aren't picked up.)"""
    gs = glyphs(scr.crop(*TURN_BOX), min_h=0.25, floor=170)
    return bool(gs) and len(gs) >= 3


def read_turn(scr: Screen):
    """The turn number is the first digit of "t/6" on the End Turn button.
    Returns (turn or None, confidence 0-1)."""
    from .digits import classify
    gs = glyphs(scr.crop(*TURN_BOX), min_h=0.25, floor=170)
    if not gs or len(gs) >= 3:
        # 3 or more shapes: words ("FINAL TURN", or waiting for the opponent), not "t/6"
        return None, 0.0
    d, dist = classify(gs[0])
    if d is None or dist > 0.35 or not 1 <= d <= 8:
        return None, 0.0
    return d, max(0.0, 1.0 - dist / 0.35)


TOKENS = ["Rock", "Squirrel", "Sentinel", "DoomBot", "Broodling", "Demon", "Drone", "Ninja",
          "Raptor", "Monster", "Pizza Slice", "Chimichanga", "Vibranium", "Djinn"]
HAND_PITCH = 228            # spacing of cards in a 4-card hand
HAND_MATCH_MAX = 0.72       # art distance above which a hand card counts as unrecognised
BOARD_MATCH_MAX = 0.8
BOARD_DECK_MATCH_MAX = 0.9
HAND_CENTRE_COST_X = 450.5  # cost-badge x of the middle of the hand


def _hand_slots(n, pitch):
    return [HAND_CENTRE_COST_X + (i - (n - 1) / 2) * pitch for i in range(n)]


# ---------------------------------------------------------------------------
# Card names (read by the phone's text recognition) matched against every card
# ---------------------------------------------------------------------------

_NAMES = None


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _name_index():
    global _NAMES
    if _NAMES is None:
        from . import carddb
        names = set(carddb.card_names(released_only=False)) | set(TOKENS)
        _NAMES = [(n, _norm(n)) for n in sorted(names) if len(_norm(n)) >= 3]
    return _NAMES


def name_similarity(text, name):
    from difflib import SequenceMatcher
    t, k = _norm(text), _norm(name)
    if len(t) < 3 or not k:
        return 0.0
    r = SequenceMatcher(None, t, k).ratio()
    if len(t) >= 4 and (t in k or k in t):   # part of a two-line logo ("FANTASTIC")
        r = max(r, 0.6 + 0.4 * min(len(t), len(k)) / max(len(t), len(k)))
    return r


def card_by_name(text, cost=None, power=None, deck_list=None):
    """The card whose name best fits text read off a card, as (name, similarity),
    or (None, 0). Cost and power, when read, settle near-ties (Hulk vs Red Hulk)."""
    from .cards import get_card
    deck = set(deck_list or [])
    best = (None, 0.0, -1.0)
    for n, _ in _name_index():
        sim = name_similarity(text, n)
        if sim < 0.5:
            continue
        d = get_card(n)
        score = sim + (0.25 if cost is not None and d.cost == cost else 0.0) \
            + (0.15 if power is not None and d.power == power else 0.0) + (0.05 if n in deck else 0.0)
        if score > best[2]:
            best = (n, sim, score)
    name, sim, _ = best
    if name is None:
        return None, 0.0
    d = get_card(name)
    stats_ok = cost is None or d.cost == cost
    if sim >= 0.75 or (sim >= 0.55 and stats_ok and (power is None or d.power == power)):
        return name, sim
    return None, 0.0


def _text_for_cards(hand_text, xs):
    """Join the text lines that fall on each hand card (cards are listed by their
    cost-badge x; a card's face runs from there to its power badge)."""
    out = {x: [] for x in xs}
    if not hand_text or not xs:
        return {x: "" for x in xs}
    for item in hand_text:
        try:
            t, tx, ty = str(item.get("t", "")), float(item.get("x")), float(item.get("y", 0))
        except (TypeError, ValueError, AttributeError):
            continue
        near = min(xs, key=lambda x: abs(x + HAND_COST_TO_POWER / 2 - tx))
        if near - 25 <= tx <= near + HAND_COST_TO_POWER + 25:
            out[near].append((ty, tx, t))
    return {x: " ".join(t for _, _, t in sorted(v)) for x, v in out.items()}


def card_in_hand_at(scr: Screen, x) -> bool:
    """Is there a card at this hand slot? Card art is bright and busy; the empty
    background beside the hand is dark and smooth."""
    a = np.asarray(scr.crop_img(*hand_art_box(int(round(x))))).astype(np.int16)
    return a.size > 0 and a.mean() > 45 and a.std() > 30


def read_badge_near(scr: Screen, kind, x, y):
    """Read a badge that may sit a little off its usual place. In a hand of 5 or
    more the cards fan out: the end cards are tilted, so their badges sit lower."""
    v, c = read_badge(scr, kind, x, y)
    if v is not None and c >= 0.8:
        return v, c
    # Not clear (a glow or the next card can blur it): also look a little to either side
    # and lower down, and keep the clearest reading.
    best = (v, c) if v is not None else (None, 0.0)
    for dy in (0, 8, 16, 24, -8):
        for dx in ((-8, 8) if dy == 0 else (0, -8, 8, -16, 16)):
            vv, cc = read_badge(scr, kind, x + dx, y + dy)
            if vv is not None and cc > best[1]:
                best = (vv, cc)
        if best[0] is not None and best[1] >= 0.8:
            break
    return best


def read_hand(scr: Screen, allowed, deck_stats, deck_list=None, learn=True, hand_text=None):
    """Find the cards in hand.

    Cards whose art the reader knows are found by sliding along the hand and
    matching art. The hand is evenly spaced and centred, so the gaps left over
    show where any other cards are; those are read from their cost and power and
    matched against your deck. When that match is unambiguous the reader learns
    the card's art for next time.
    """
    problems = []
    full, left, names = _art_lib()
    picks = []
    if names:
        best = []
        for x in range(20, REF_W - HAND_COST_TO_POWER - 10, 4):
            crop = scr.crop_img(x + 5, HAND_ART_Y[0], x + 5 + HAND_CARD_ART_W, HAND_ART_Y[1])
            nm, d = identify(crop, part="left", allowed=allowed)
            best.append((d, x, nm))
        for d, x, nm in sorted(best):
            if d > HAND_MATCH_MAX:
                break
            if all(abs(x - px) >= 120 for _, px, _ in picks):
                picks.append((d, x, nm))
        picks.sort(key=lambda t: t[1])

    xs = [x for _, x, _ in picks]
    gaps = [b - a for a, b in zip(xs, xs[1:]) if 120 <= b - a <= 250]
    measured = sorted(gaps)[len(gaps) // 2] if gaps else None

    def readable(x):
        cost, cc = read_badge_near(scr, "cost", int(round(x)), HAND_BADGE_Y)
        power, pc = read_badge_near(scr, "power", int(round(x)) + HAND_COST_TO_POWER, HAND_BADGE_Y - 4)
        # keep a number only if it's read clearly; one clear number is enough to find the card
        return (cost if cc >= 0.6 else None), (power if pc >= 0.6 else None)

    # Several hand sizes can fit the recognised cards (the middle three of five sit
    # where a hand of three would), so take the largest one whose other slots all
    # hold a card.
    layout = None
    layout_slots = None
    for n in range(max(1, len(picks)), 8):
        # Up to 4 cards sit at full width, a fixed distance apart; more cards squeeze together.
        pitch = HAND_PITCH if n <= 4 else (measured or max(120, (REF_W - 215) / (n - 1)))
        slots = _hand_slots(n, pitch)
        if slots[0] < 15 or slots[-1] > REF_W - HAND_COST_TO_POWER - 15:
            continue
        if not all(min(abs(x - sl) for sl in slots) < 30 for x in xs):
            continue
        extra = [sl for sl in slots if all(abs(sl - x) >= 30 for x in xs)]
        if not all(card_in_hand_at(scr, sl) for sl in extra):
            continue
        reads = [(sl, *readable(sl)) for sl in extra]
        if all(c is not None or p is not None for _, c, p in reads):
            layout = reads
            layout_slots = slots
    if layout is None:
        layout = []
        if picks:
            problems.append("hand layout unclear; only recognised cards are listed")

    cards = []
    for d, x, nm in picks:
        if layout_slots:   # art matches can be a little off; read the badges where the card is
            near = min(layout_slots, key=lambda sl: abs(sl - x))
            if abs(near - x) < 40:
                x = near
        ix = int(round(x))
        cost, cost_conf = read_badge_near(scr, "cost", ix, HAND_BADGE_Y)
        power, power_conf = read_badge_near(scr, "power", ix + HAND_COST_TO_POWER, HAND_BADGE_Y - 4)
        base = deck_stats.get(nm)
        if base:
            # A misread cost would make the advice suggest cards you can't afford, so
            # only believe a number that differs from the card's own when it's read clearly.
            # In a crowded hand (5+ cards) the next card's cost badge overlaps this card's
            # power badge, so use the card's own numbers there.
            crowded = measured is not None and measured < 215
            if cost is None or crowded or (cost != base[0] and (cost_conf < 0.8 or abs(cost - base[0]) > 2)):
                cost = base[0]
            if power is None or crowded or (power != base[1] and power_conf < 0.85):
                power = base[1]
        cards.append({"name": nm, "cost": cost, "power": power, "match": round(d, 2), "x": x})

    from .cards import get_card
    taken = {c["name"] for c in cards}

    def fits(n, cost, power):
        d = get_card(n)
        return (cost is None or d.cost == cost) and (power is None or d.power == power)

    # Cards the art didn't recognise: named from cost and power against your deck.
    # How sure each guess is decides whether the name on the card can overrule it.
    notes = {}       # x -> problem to report if the card's name doesn't settle it
    learnable = set()
    for sl, cost, power in layout:
        x = int(round(sl))
        cands = [n for n in (deck_list or []) if n not in taken and fits(n, cost, power)]
        if not cands:
            # Cards that locations and abilities create (Rocks from Subterranea, etc.)
            cands = [n for n in TOKENS if fits(n, cost, power)] if cost is not None and power is not None else []
        shown = f"{'?' if cost is None else cost}/{'?' if power is None else power}"
        if len(cands) == 1:
            nm = cands[0]
            notes[x] = None
            if cost is not None and power is not None:
                learnable.add(x)
        elif cands:
            nm = cands[0]
            notes[x] = f"a {shown} card in hand could be {' or '.join(cands)}; assumed {nm}"
        elif cost is None or power is None:
            nm = "?"
            notes[x] = f"couldn't read a card in hand ({shown}); left it out"
        else:
            nm = f"Unknown {cost}/{power}"
            notes[x] = f"didn't recognise a {cost}/{power} card in hand; treated as no ability"
        if nm != "?" and (cost is None or power is None):
            cost, power = get_card(nm).cost, get_card(nm).power
        taken.add(nm)
        cards.append({"name": nm, "cost": cost, "power": power, "match": None, "x": x})
    cards.sort(key=lambda c: c["x"])

    # The name on the card settles cards the reader wasn't sure of, and cards that
    # aren't in your deck list: every card in the game can be recognised this way.
    texts = _text_for_cards(hand_text, [c["x"] for c in cards]) if hand_text else {}
    for c in cards:
        text = texts.get(c["x"], "")
        if not text:
            continue
        nm, sim = card_by_name(text, c["cost"], c["power"], deck_list)
        if nm is None:
            continue
        if nm == c["name"]:   # the name confirms the guess
            notes[c["x"]] = None
            learnable.add(c["x"])
            continue
        guessed = c["x"] in notes   # named from cost and power, not from its art
        if not guessed and sim < 0.8:
            continue   # the art said otherwise and the name isn't clear enough to overrule it
        d = get_card(nm)
        c["name"] = nm
        if c["cost"] is None or abs(c["cost"] - d.cost) > 2:
            c["cost"] = d.cost
        if c["power"] is None:
            c["power"] = d.power
        notes[c["x"]] = None
        learnable.add(c["x"])

    for c in cards:
        if learn and c["x"] in learnable and c["name"] != "?" and not c["name"].startswith("Unknown"):
            learn_art(c["name"], scr.crop_img(*hand_art_box(c["x"])))
    problems += [p for p in notes.values() if p]
    cards = [c for c in cards if c["name"] != "?"]
    return cards, problems


def _band_key(c: np.ndarray) -> bytes:
    small = np.asarray(Image.fromarray(c).resize((24, 6), Image.BOX)) // 32
    return small.tobytes()


# Where a board card's name sits relative to its Power badge
MY_NAME_OFFSET = (-56, 163)
OPP_NAME_OFFSET = (-56, 139)


def _name_board_cards(b, board_text, opp_pos, deck_list):
    """Names read off the board (the phone's text recognition) settle cards whose
    art the reader doesn't know: yours and the opponent's."""
    targets = []   # (side, lane, index, name x, name y)
    for i in range(3):
        for k, c in enumerate(b.my_cards[i]):
            if "bx" in c:
                targets.append(("me", i, k, c["bx"] + MY_NAME_OFFSET[0], c["by"] + MY_NAME_OFFSET[1]))
    for i, k, bx, by in opp_pos:
        targets.append(("opp", i, k, bx + OPP_NAME_OFFSET[0], by + OPP_NAME_OFFSET[1]))
    if not targets:
        return
    texts = {}
    for item in board_text:
        try:
            t, tx, ty = str(item.get("t", "")), float(item.get("x")), float(item.get("y"))
        except (TypeError, ValueError, AttributeError):
            continue
        best = min(targets, key=lambda tg: abs(tg[3] - tx) + 2 * abs(tg[4] - ty))
        if abs(best[3] - tx) <= 80 and abs(best[4] - ty) <= 45:
            texts.setdefault(best[:3], []).append((ty, tx, t))
    for (side, i, k), parts in texts.items():
        text = " ".join(t for _, _, t in sorted(parts))
        if side == "me":
            c = b.my_cards[i][k]
            nm, sim = card_by_name(text, None, c["power"], deck_list)
            if nm and nm != c["name"] and (c["name"].startswith("Unknown") or sim >= 0.8):
                c["name"] = nm
                b.problems = [p for p in b.problems
                              if not (p.startswith("didn't recognise one of your cards") and f"location {i + 1}" in p)]
        else:
            nm, sim = card_by_name(text, None, b.opp_cards[i][k], None)
            if nm and sim >= 0.6:
                b.opp_named[i][k] = nm


_LOOKALIKE = {frozenset(p) for p in ("89", "68", "38", "56", "08", "06", "17", "39", "69", "58")}


def _lookalike(read, real):
    """Could `real` have been read as `read`: same length, one digit swapped for a look-alike."""
    a, b = str(read), str(real)
    if real < 0 or len(a) != len(b):
        return False
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diff) == 1 and frozenset(diff[0]) in _LOOKALIKE


def _check_card_powers(b, deck_stats):
    """Your cards' Power should add up to the location's total (location bonuses
    can only add to it). When the cards add up to clearly more, one was misread
    (a 3 read as 32, a red 0 as 6): fix the least likely one from the total."""
    from .cards import get_card
    for i in range(3):
        total, cards = b.my_power[i], b.my_cards[i]
        if total is None or not cards:
            continue
        unread = [c for c in cards if c["power"] is None]
        known = sum(c["power"] for c in cards if c["power"] is not None)
        if len(unread) == 1 and not any(c["name"].startswith("Unknown") for c in unread):
            unread[0]["power"] = total - known   # the one we couldn't read
            continue
        if unread or known <= total:
            continue
        if known - total < 3:
            # A little over: fix it only when one card's number has a look-alike digit
            # that makes it add up (8 read as 9, 6 as 8...).
            cands = [c for c in cards if _lookalike(c["power"], total - (known - c["power"]))]
            if len(cands) == 1:
                cands[0]["power"] = total - (known - cands[0]["power"])
                b.problems.append(f"a card's Power at location {i + 1} didn't add up; worked it out from the total")
            continue

        def base(c):
            st = deck_stats.get(c["name"]) if deck_stats else None
            return st[1] if st else get_card(c["name"]).power
        # Which card to fix: the one whose corrected value looks most like its own Power
        # after the location's shared change (Negative Zone's -3 shows on every card).
        shift = (total - sum(base(c) for c in cards)) / len(cards)
        worst = min(cards, key=lambda c: abs(total - (known - c["power"]) - (base(c) + shift)))
        worst["power"] = total - (known - worst["power"])
        b.problems.append(f"a card's Power at location {i + 1} didn't add up; worked it out from the total")


def read_board(img: Image.Image, allowed_cards=None, deck_stats=None, ocr_cache=None,
               read_location_text=True, deck_list=None, learn=True, location_names=None,
               button_text=None, hand_text=None, board_text=None) -> Board:
    """Read everything on screen. Pass the same ocr_cache dict between calls to
    skip re-reading location names that haven't changed. location_names: text
    already read from the three name bands by another OCR (the Android app uses
    Google's); then Tesseract isn't needed."""
    scr = Screen(img)
    ocr_cache = ocr_cache if ocr_cache is not None else {}
    b = Board()
    deck_stats = deck_stats or {}
    if not scr.aspect_ok:
        b.problems.append("screen shape differs from the one this was tuned on; positions may be off")

    if _phase(scr) == "game_over":
        b.phase = "game_over"
    else:
        b.turn, b.turn_conf = read_turn(scr)
        b.energy, b.energy_conf = read_badge(scr, "energy", *ENERGY)
        # The phone also reads the End Turn button's text ("End Turn 5/6", "End Turn
        # Final Turn", or something else while waiting for the opponent).
        btn = parse_button(button_text)
        if btn == "final":
            b.turn, b.turn_conf, b.final = None, 1.0, True
        elif isinstance(btn, int):
            b.turn, b.turn_conf = btn, 1.0
        elif b.turn is None and button_words(scr):
            # The text reader missed it, but the lit button shows words where "t/6"
            # would be: the last turn. (The session checks this fits the match.)
            b.final = b.final_guess = True
        # Your turn to play when "t/6" (or "Final Turn") shows on the End Turn button
        # and the button is lit (it's dimmed while the turn is still starting).
        b.phase = "my_turn" if (b.turn is not None or b.final) and button_active(scr) else "not_my_turn"
    if b.turn is not None and b.energy is not None and b.energy > b.turn + 1:
        # More than one bonus energy is rare; a misread digit is likelier.
        b.problems.append(f"read energy as {b.energy} on turn {b.turn}; used {b.turn}")
        b.energy = b.turn
    if b.phase == "my_turn" and b.turn is None and b.energy is not None:
        b.turn = min(6, b.energy)
        b.problems.append("couldn't read the turn number; assumed turn = energy")

    opp_pos = []
    for i in range(3):
        b.opp_power[i], _ = read_badge(scr, "lane", *LANE_OPP[i])
        b.my_power[i], _ = read_badge(scr, "lane", *LANE_ME[i])
        if b.opp_power[i] is None or b.my_power[i] is None:
            b.problems.append(f"couldn't read power at location {i + 1}")

        x0, x1, yc = LOC_NAME[i]
        band = scr.crop(x0, yc - 28, x1, yc + 28)
        key = (i, _band_key(band))
        if location_names is not None:
            raw = (location_names[i] or "").strip()
            name = match_location(raw) if raw else None
            if name and "reveal" in name.lower():
                name = None
            b.locations[i] = name
            from .locations import get_location
            b.location_text[i] = get_location(name).text if name else ""
        elif key not in ocr_cache:
            raw = _tesseract(_white_text(band))
            name, text = None, ""
            if raw is None:
                b.problems.append("Tesseract isn't installed, so locations can't be read")
            else:
                name = match_location(raw)
                if name and "reveal" in name.lower():
                    name = None
                if read_location_text and name and not is_known(name):
                    tx0, tx1, ty0, ty1 = LOC_TEXT[i]
                    text = _tesseract(_white_text(scr.crop(tx0, ty0, tx1, ty1)), psm=6) or ""
            ocr_cache[key] = (name, text)
        if location_names is None:
            b.locations[i], b.location_text[i] = ocr_cache[key]

        for (sx, sy) in MY_SLOTS[i]:
            hit = find_card_badge(scr, sx, sy)
            if not hit:
                continue
            bx, by, power = hit
            art = scr.crop_img(*board_art_box(bx, by))
            nm, d = identify(art, "full", allowed_cards)
            if (nm is None or d > BOARD_MATCH_MAX) and deck_list:
                # Second chance: the closest of your own deck's cards, if reasonably close.
                nm, d = identify(art, "full", set(deck_list))
                if d > BOARD_DECK_MATCH_MAX:
                    nm = None
            if nm is None or d > BOARD_DECK_MATCH_MAX:
                nm = f"Unknown ({power})"
                b.problems.append(f"didn't recognise one of your cards at location {i + 1}; treated as no ability")
            b.my_cards[i].append({"name": nm, "power": power, "match": round(d, 1), "bx": bx, "by": by})
        for (sx, sy) in OPP_SLOTS[i]:
            hit = find_card_badge(scr, sx, sy)
            if not hit:
                continue
            bx, by, power = hit
            b.opp_cards[i].append(power if power is not None else 0)
            # Their card, if its art is one the reader knows
            nm, d = identify(scr.crop_img(*board_art_box(bx, by)), "full", None)
            b.opp_named[i].append(nm if nm is not None and d <= BOARD_MATCH_MAX else None)
            opp_pos.append((i, len(b.opp_cards[i]) - 1, bx, by))

    if board_text:
        _name_board_cards(b, board_text, opp_pos, deck_list)
    _check_card_powers(b, deck_stats)
    b.hand, probs = read_hand(scr, allowed_cards, deck_stats, deck_list, learn, hand_text=hand_text)
    b.problems += probs
    return b
