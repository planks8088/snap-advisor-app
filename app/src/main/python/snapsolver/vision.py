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

_LANE = ["Left", "Middle", "Right"]


def doubts_from(b) -> list:
    """The reader's problems that could change the advice, said in a few words. No doubts
    means every number and card it relies on was read clearly and adds up."""
    out = []
    def add(t):
        if t not in out:
            out.append(t)
    for p in b.problems:
        m = re.search(r"location (\d)", p)
        where = _LANE[int(m.group(1)) - 1] if m else ""
        if "couldn't make out the cards in hand" in p:
            add("couldn't read your hand")
        elif "more cards than I could read" in p:
            add("hand may have more cards")
        elif "couldn't read a card in hand" in p:
            add("a card in hand unreadable")
        elif "card in hand could be" in p:
            add("hand: " + p.split("card in hand could be")[0].replace("a ", "", 1).strip()
                + " card could be " + p.split("could be")[1].split(";")[0].strip())
        elif "didn't recognise a" in p and "in hand" in p:
            add("unknown card in hand")
        elif "one of your cards" in p and "hidden" in p:
            add(f"one of your cards at {where} hidden")
        elif "didn't recognise one of your cards" in p:
            add(f"one of your cards at {where} unknown")
        elif "read energy as" in p or "energy read as" in p:
            add("energy unclear")
        elif "couldn't read power at" in p:
            add(f"{where} total unreadable")
        elif "couldn't read the turn number" in p:
            add("turn number unclear")
    if b.energy is not None and b.energy_conf < 0.6 and b.phase == "my_turn":
        add("energy unclear")
    return out


def strip_reading_panel(img: Image.Image) -> Image.Image:
    """Screenshots the app saves have what it read printed in a white panel below the
    game: cut it off. The panel's rows are white with dark text, so their middle value is
    white; the game's rows are dark. The game ends after its last dark row."""
    w, h = img.size
    g = np.asarray(img.convert("L"))
    med = np.median(g[:, ::4], axis=1)
    if med[-1] < 230:
        return img
    # The panel starts where the rows turn white and stay mostly white to the bottom
    # (a line of dense text can make one row's middle value dark).
    white = med >= 230
    cut = None
    for r in range(int(h * 0.6), h - 40):
        if white[r:r + 8].all() and white[r:].mean() > 0.6 and not white[max(0, r - 8):r].all():
            cut = r
            break
    if cut is None:
        return img
    return img.crop((0, 0, w, cut))


class Screen:
    """A screenshot with coordinates in the 1080x2316 reference frame."""

    def __init__(self, img: Image.Image):
        img = img.convert("RGB")
        img = strip_reading_panel(img)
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
    # a location total of 100 or more (Mojoworld's +100) is wider than the badge
    "lane_wide": dict(hw=62, top=34, bottom=34, digits=3, floor=150, min_h=0.5, max_h=0.85),
}


def badge_crop(scr: Screen, kind, x, y, scale=1.0):
    k = BADGES[kind]
    return scr.crop(int(round(x - k["hw"] * scale)), int(round(y - k["top"] * scale)),
                    int(round(x + k["hw"] * scale)), int(round(y + k["bottom"] * scale)))


def badge_glyphs(scr: Screen, kind, x, y):
    k = BADGES[kind]
    return glyphs(badge_crop(scr, kind, x, y), min_h=k["min_h"], max_h=k["max_h"], floor=k["floor"])


def read_badge(scr: Screen, kind, x, y, scale=1.0, retry=True):
    k = BADGES[kind]
    # Location totals and card Power can go below zero (Negative Zone, Hobgoblin...)
    crop = badge_crop(scr, kind, x, y, scale)
    v, c = read_number(crop, k["digits"], k["floor"], min_h=k["min_h"], max_h=k["max_h"],
                       signed=kind in ("lane", "card", "power"), retry=retry)
    if v is not None and v < 0 and kind in ("card", "power") and not _red_number(crop, k["floor"]):
        # A card below zero has had its Power reduced, and reduced Power is drawn in red;
        # a "minus" before a white or green number is a bit of frame or a name logo.
        v = -v
    return v, c


def _red_number(crop, floor):
    from .digits import digit_mask
    m = digit_mask(crop, floor)
    if not m.any():
        return False
    c = crop.astype(np.int16)
    red = (c[..., 0] > 190) & (c[..., 1] < 65) & (c[..., 2] < 95)
    return (red & m).sum() >= 0.4 * m.sum()


def find_badges(scr: Screen, cx, cy, search=(20, 16), bw=38, bh=42, ring=8, top=6, min_inner=0.38, min_score=0.2):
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
            if inner < min_inner:
                continue
            outer_all = _box_sum(ii, yy - ring, xx - ring, bh + 2 * ring, bw + 2 * ring)
            ring_frac = (outer_all - inner * bw * bh) / ((bw + 2 * ring) * (bh + 2 * ring) - bw * bh)
            s = inner - 0.6 * ring_frac
            if s >= min_score:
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


def read_card_power(scr: Screen, x, y):
    """A board card's Power at a badge found at (x, y). The badge finder can sit a little
    right of centre when part of the badge is covered, cutting the "1" off a "14": if a
    reading a little to the left shows the same digit with a 1 before it, take that."""
    v, c = read_badge(scr, "card", x, y)
    if v is not None and 0 <= v <= 9:
        v2, c2 = read_badge(scr, "card", x - 9, y)
        if v2 is not None and v2 == 10 + v and c2 >= 0.6:
            return v2, x - 9
    if v == 1:
        # ...or left of centre, cutting the second digit off a "14"
        v2, c2 = read_badge(scr, "card", x + 9, y)
        if v2 is not None and 10 <= v2 <= 19 and c2 >= 0.6:
            return v2, x + 9
    return v, x


def find_lane_cards(scr: Screen, slots, lane_badge):
    """Power badges of the cards on one side of a location, in play order: [(x, y, power)].
    Cards sit roughly in a 2 x 2 grid. Each spot is first searched closely for a clear
    badge; a spot with nothing there is then searched more widely for a fainter one,
    since cards are placed a little off their spots and a badge can be half hidden
    behind the name of the card above it. A badge is never counted twice."""
    found = [None] * len(slots)

    def taken(x, y):
        return any(f and abs(x - f[0]) < 60 and abs(y - f[1]) < 60 for f in found)

    for k, (sx, sy) in enumerate(slots):
        cands = [(x, y) for x, y, _ in find_badges(scr, sx, sy) if not taken(x, y)]
        for x, y in cands:
            power, x = read_card_power(scr, x, y)
            if power is not None:
                found[k] = (x, y, power)
                break
        if cands and not found[k]:
            # A clear badge whose number can't be read: a card all the same (its
            # Power is worked out from the location's total later).
            found[k] = (cands[0][0], cands[0][1], None)
    for k, (sx, sy) in enumerate(slots):
        if found[k]:
            continue
        for x, y, _ in find_badges(scr, sx, sy, search=(40, 34), top=8, min_inner=0.2, min_score=0.1):
            if taken(x, y) or (abs(y - lane_badge[1]) < 50 and abs(x - lane_badge[0]) < 80):
                continue
            power, x = read_card_power(scr, x, y)
            if power is not None and read_badge(scr, "card", x, y)[1] >= 0.5:
                found[k] = (x, y, power)
                break
    return [f for f in found if f]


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
# v2: art learned only from names read off the cards. (Earlier versions also learned from
# cost and power alone, which taught wrong names when the deck list was out of date.)
USER_ART_FILE = os.path.join(os.environ.get("SNAP_DATA_DIR") or DATA, "art_learned_v2.npz")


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


def forget_art(name: str, left_crop: Image.Image, part="left"):
    """Drop learned pictures of `name` that look like this one: it was learned under the
    wrong name (a neighbour's name read in between two cards). Only the pictures learned
    during play are touched, never the ones the app came with."""
    global _art
    if not os.path.exists(USER_ART_FILE):
        return 0
    d = np.load(USER_ART_FILE, allow_pickle=False)
    names = [str(n) for n in d["names"]]
    lib = d["left" if part == "left" else "full"].astype(np.float32)
    dist = np.abs(_z(lib) - _z(art_thumb(left_crop))).mean(axis=(1, 2, 3))
    keep = [k for k, n in enumerate(names) if not (n == name and dist[k] <= 0.6)]
    if len(keep) == len(names):
        return 0
    np.savez_compressed(USER_ART_FILE, full=d["full"][keep], left=d["left"][keep],
                        names=np.array([names[k] for k in keep]))
    _art = None
    _zlib.clear()
    return len(names) - len(keep)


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


def _face_down_card(scr, sx, sy):
    """A card back (bright blue-violet, the SNAP logo) in an opponent's card spot. Over
    every saved frame, card backs fill half of the art box with this colour and anything
    else at most a fifth."""
    x0, y0, x1, y1 = board_art_box(sx, sy)
    a = np.asarray(scr.crop_img(x0, y0, x1, y1).convert("RGB")).astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    return ((b > 170) & (b - g > 70) & (b - r > 10)).mean() >= 0.4


def _effect_name(name, sure, i, k):
    """Their card's name as the advice uses it: a guessed name (a picture match past 0.7,
    a loose read) is only kept when that card has no Ongoing ability; a wrong Ongoing
    would change every lane's sums (Captain America taken for Blue Marvel)."""
    if not name:
        return name
    is_sure = i < len(sure) and k < len(sure[i]) and sure[i][k]
    if is_sure:
        return name
    try:
        from .cards import get_card
        if "Ongoing" in (get_card(name).text or ""):
            return None
    except Exception:
        return None
    return name


def _snap_logo_at(board_text, sx, sy):
    """The phone read the SNAP logo ("SNAP", "SNA P", "BNAP") of a card back in this spot."""
    cx, cy = sx - 62, sy + 71   # middle of the card's art, from its Power badge spot
    for item in board_text or ():
        try:
            t, tx, ty = str(item.get("t", "")), float(item.get("x")), float(item.get("y"))
        except (TypeError, ValueError, AttributeError):
            continue
        if re.fullmatch(r"[SB5$][NM]A[PR]", re.sub(r"[^A-Z0-9$]", "", t.upper())) \
                and abs(tx - cx) <= 60 and abs(ty - cy) <= 70:
            return True
    return False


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


def _location_board_text(board_text, i):
    """(name line, effect text) the phone read on location i's card, from the board text."""
    if not board_text:
        return "", ""
    cx = LOC_NAME[i][0] / 2 + LOC_NAME[i][1] / 2
    name, effect = "", []
    for it in board_text:
        try:
            tx, ty, t = float(it.get("x")), float(it.get("y")), str(it.get("t", ""))
        except (TypeError, ValueError, AttributeError):
            continue
        if abs(tx - cx) > 140:
            continue
        if 975 <= ty <= 1035:
            name = t
        elif 1080 <= ty <= 1200:
            effect.append((ty, t))
    return name, " ".join(t for _, t in sorted(effect))


def _plain(t: str, signs=False) -> str:
    """Lower case letters and digits only, accents dropped ("NegetiVeŽoné" -> "negetivezone").
    signs: keep + and - (an effect's "+1 Power" and "-1 Power" differ)."""
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "")
    return "".join(ch for ch in t.lower() if ch.isascii() and (ch.isalnum() or (signs and ch in "+-")))


_LOC_INDEX = None


def _location_index():
    """[(plain name, plain name without 'the', name, plain effect text, modelled)]"""
    global _LOC_INDEX
    if _LOC_INDEX is None:
        from .locations import all_names, get_location, is_known
        idx = []
        for n in all_names():
            ld = get_location(n)
            p = _plain(n)
            idx.append((p, p[3:] if p.startswith("the") else p, n, _plain(ld.text or "", True), is_known(n)))
        _LOC_INDEX = idx
    return _LOC_INDEX


def match_location(raw: str, text: str = ""):
    """Snap OCR text to a location name; a location whose effect is modelled wins a near
    tie (the database can hold the same place twice, as 'The X' and 'X'). `text`: the
    effect text read under the name, which can identify a location whose name was misread.
    Returns the cleaned text when nothing is close."""
    raw = (raw or "").replace("’", "'").replace("‘", "'")
    clean = "".join(ch for ch in raw if ch.isalnum() or ch in " '-").strip(" -'")
    p = _plain(raw)
    t = _plain(text, True)
    if len(p) < 4 and len(t) < 8:
        return None  # an unrevealed location, or noise
    if "reveal" in p or "reveal" in t:
        return None
    best = (0.0, None)
    for pn, pn_short, name, ptext, known in _location_index():
        sim = 0.0
        if len(p) >= 4:
            sim = max(difflib.SequenceMatcher(None, p, pn).ratio(),
                      difflib.SequenceMatcher(None, p, pn_short).ratio())
        if len(t) >= 8 and ptext:
            sim = max(sim, difflib.SequenceMatcher(None, t, ptext).ratio() - 0.05)
        sim += 0.04 if known else 0.0
        if sim > best[0]:
            best = (sim, name)
    if best[0] >= 0.72:
        return best[1]
    return clean or None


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
    turn_guessed: bool = False      # the button is lit but its turn number couldn't be read
    doubts: list = field(default_factory=list)   # what might be misread, in a few words
    locations: list = field(default_factory=lambda: [None, None, None])
    location_text: list = field(default_factory=lambda: ["", "", ""])
    unrevealed: list = field(default_factory=lambda: [False, False, False])   # "Will be revealed..."
    opp_face_down: list = field(default_factory=lambda: [0, 0, 0])   # their cards shown as card backs
    opp_sure: list = field(default_factory=lambda: [[], [], []])     # their names: art or clearly read
    my_face_down: list = field(default_factory=lambda: [[], [], []])  # your cards kept face down (names)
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
            "opp_named": [[_effect_name(n, self.opp_sure, i, k) for k, n in enumerate(lane)]
                          for i, lane in enumerate(self.opp_named)],
            "opp_face_down": list(self.opp_face_down),
            "my_face_down": [list(l) for l in self.my_face_down],
            "hand": [h["name"] for h in self.hand],
            "hand_stats": {h["name"]: (h["cost"], h["power"]) for h in self.hand},
            "deck_list": deck_list,
        }

    def summary(self):
        lanes = []
        for i, nm in enumerate(("L", "M", "R")):
            loc = self.locations[i] or "?"
            mine = ", ".join([f"{c['name']} {c['power']}" for c in self.my_cards[i]]
                             + [f"{n} (face down)" for n in (self.my_face_down[i] if i < len(self.my_face_down) else [])]) or "-"
            named = self.opp_named[i] if i < len(self.opp_named) else []
            theirs = ", ".join(f"{(named[k] if k < len(named) and named[k] else '?')} {p}"
                               for k, p in enumerate(self.opp_cards[i]))
            down = self.opp_face_down[i] if i < len(self.opp_face_down) else 0
            theirs = ", ".join(x for x in (theirs, f"{down} face-down" if down else "") if x) or "-"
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


def _end_screen_text(button_text):
    """The end screen has a "Collect Rewards" button where End Turn was. Without the
    phone's text reading (button_text None) the picture alone decides."""
    if button_text is None:
        return True
    t = re.sub(r"[^a-z]", "", button_text.lower())
    return bool(re.search(r"coll|rewar|ewards|claim|continue|next", t))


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
BOARD_DECK_MATCH_MAX = 0.78
BOARD_SURE_MATCH = 0.7       # board matches past this are guesses the session can overrule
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

        def other_mode(n):
            # Cards of another game mode ("Gambit Horseman of Death", "... Doomsday"): their
            # text has Objectives or Frontline/Backline. They never show up in a match, and
            # their long names soak up misread ones ("GAMBIT&SHANG-CHI").
            rec = carddb.card(n) or {}
            text = rec.get("ability") or ""
            return "Objective:" in text or "Frontline |" in text
        _NAMES = [(n, _norm(n)) for n in sorted(names) if len(_norm(n)) >= 3 and not other_mode(n)]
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


def get_card_stats(name):
    from .cards import get_card
    d = get_card(name)
    return (d.cost, d.power) if d else None


def _cut_off(read, base):
    """A two-digit Power read as its first digit (the badge's edge hid the second)."""
    return base >= 10 and 0 <= read < 10 and str(base).startswith(str(read))


def _text_for_cards(hand_text, xs, width=HAND_COST_TO_POWER):
    """Join the text lines that fall on each hand card (cards are listed by their
    cost-badge x; a card's face runs from there to its power badge, `width` on)."""
    out = {x: [] for x in xs}
    if not hand_text or not xs:
        return {x: "" for x in xs}
    for item in hand_text:
        try:
            t, tx, ty = str(item.get("t", "")), float(item.get("x")), float(item.get("y", 0))
        except (TypeError, ValueError, AttributeError):
            continue
        near = min(xs, key=lambda x: abs(x + width / 2 - tx))
        if near - 25 <= tx <= near + width + 25:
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


def hand_layout(n):
    """Where the cards of an n-card hand sit: [(cost x, cost y, power x, power y, scale)].
    Up to 4 cards are full size and centred. From 5 cards the hand fills the width: the
    cards shrink to fit and fan out, so the end cards tilt and sit lower (measured on
    5- and 6-card hands; 7 is extrapolated)."""
    if n <= 4:
        return [(HAND_CENTRE_COST_X + (k - (n - 1) / 2) * HAND_PITCH, HAND_BADGE_Y,
                 HAND_CENTRE_COST_X + (k - (n - 1) / 2) * HAND_PITCH + HAND_COST_TO_POWER, HAND_BADGE_Y - 4, 1.0)
                for k in range(n)]
    pitch, y0, arc, tilt = {5: (208.0, 1770, 6.0, -3.0), 6: (173.8, 1788, 4.3, -4.0),
                            7: (147.5, 1800, 3.6, -4.5)}[min(n, 7)]
    sc = pitch / HAND_PITCH
    out = []
    for k in range(n):
        u = k - (n - 1) / 2
        x = 36 + k * pitch
        mid = y0 + arc * u * u
        out.append((x, mid + tilt * u, x + HAND_COST_TO_POWER * sc, mid - tilt * u, sc))
    return out


def _number_tint(scr, x, y, sc, kind="power"):
    """Green (buffed) or red (reduced) digits on a hand card's Power badge, else None.
    On the Cost badge, green digits mean the cost was lowered (Stark Island, etc.)."""
    from .digits import digit_mask
    crop = badge_crop(scr, kind, int(round(x)), int(round(y)), sc)
    h, w = crop.shape[:2]
    crop = crop[int(h * 0.2):int(h * 0.8), int(w * 0.25):int(w * 0.75)]   # where the digits are
    m = digit_mask(crop, BADGES[kind]["floor"])
    if m.sum() < 20:
        return None
    c = crop.astype(np.int16)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    green = ((g - np.maximum(r, b) > 35) & (g > 150) & m).sum()
    red = ((r > 190) & (g < 65) & (b < 95) & m).sum()
    if green >= 0.4 * m.sum():
        return "green"
    if red >= 0.4 * m.sum():
        return "red"
    return None


def _hand_art_box(cx, cy, sc):
    return (int(cx + 5 * sc), int(cy + 18 * sc), int(cx + (HAND_COST_TO_POWER - 5) * sc), int(cy + 178 * sc))


def _read_hand_badge(scr, kind, x, y, sc):
    """Clearest reading of a hand badge around where the layout puts it."""
    best = (None, 0.0)
    for dy in (0, -8, 8, -16, 16):
        for dx in (0, -7, 7):
            v, c = read_badge(scr, kind, int(round(x + dx)), int(round(y + dy)), sc, retry=False)
            if v is not None and c > best[1]:
                best = (v, c)
                if c >= 0.8:
                    return best
    if best[0] is None:
        best = read_badge(scr, kind, int(round(x)), int(round(y)), sc)
    return best


def _card_at(scr, cx, cy, sc):
    a = np.asarray(scr.crop_img(*_hand_art_box(cx, cy, sc))).astype(np.int16)
    return a.size > 0 and a.mean() > 45 and a.std() > 30


def _find_hand_layout(scr, hint=None):
    """The hand size whose card spots best line up with clear numbers. Every size from
    1 to 7 is tried; the one with the most clearly read cost and power badges wins, as
    long as every spot holds a card and at least half its numbers are clear. (A smaller
    hand's spots can sit on some of a bigger hand's cards, but then fewer numbers are
    read, so the bigger, right size still wins.) Returns (slots, readings) or ([], [])."""
    best = None
    for n in range(7, 0, -1):
        slots = hand_layout(n)
        if not all(_card_at(scr, cx, cy, sc) for cx, cy, _, _, sc in slots):
            continue
        reads, clear, empty = [], 0, 0
        for cx, cy, px, py, sc in slots:
            cost = _read_hand_badge(scr, "cost", cx, cy, sc)
            power = _read_hand_badge(scr, "power", px, py, sc)
            c = (cost[0] is not None and cost[1] >= 0.6) + (power[0] is not None and power[1] >= 0.6)
            clear += c
            empty += c == 0
            reads.append((cost, power))
            if empty > max(1, n // 3):
                break   # too many spots with nothing readable: not this size
        if len(reads) < n or clear < n:
            continue
        if best is None or clear > best[0]:
            best = (clear, slots, reads)
    if best is None:
        return [], []
    return best[1], best[2]


def _hand_tokens(deck_list, location_names):
    """Created cards that can be in your hand now: ones a location in play or a card in
    your deck makes (named in its text). Others aren't guessed from cost and power alone."""
    from .cards import get_card
    from .locations import get_location
    texts = []
    for n in location_names or []:
        if n:
            texts.append(get_location(n).text or "")
    for n in deck_list or []:
        texts.append(get_card(n).text or "")
    blob = " ".join(texts).lower()
    return [t for t in TOKENS if t.lower() in blob]


def hand_name_box(cx, cy, sc):
    """Where a hand card's name is printed (under its art), in layout pixels."""
    return (cx - 15 * sc, cy + 170 * sc, cx + 190 * sc, cy + 300 * sc)


def read_hand(scr: Screen, allowed, deck_stats, deck_list=None, learn=True, hand_text=None, locations=None,
              ocr=None):
    """Find the cards in hand.

    The hand's size is found from where cards and their cost and power badges are
    (see hand_layout); each card is then recognised by its art, or from its cost and
    power against your deck, and the name printed on it (read by the phone) settles
    any doubt. When a card is recognised for sure the reader learns its art.
    """
    problems = []
    # (The number of names the phone read isn't used to guess the hand's size: logos can be
    # missed or split over two lines, and a smaller hand's spots line up with some of a
    # bigger hand's cards, so a wrong guess would drop cards.)
    slots, reads = _find_hand_layout(scr)
    if not slots and card_in_hand_at(scr, HAND_CENTRE_COST_X):
        problems.append("couldn't make out the cards in hand")
    if 0 < len(slots) <= 4:
        # Up to 4 cards sit centred with space on both sides: a card there means more cards.
        for cx in (slots[0][0] - HAND_PITCH, slots[-1][0] + HAND_PITCH):
            if 0 <= cx <= REF_W - 60 and _card_at(scr, cx, HAND_BADGE_Y, 1.0):
                problems.append("your hand may have more cards than I could read")
                break
    _, _, names = _art_lib()
    cards = []
    unknown = []   # (x, cost, power) of cards the art didn't recognise
    lowered_x = set()   # cards whose cost is shown in green (lowered)
    boxes = {}
    for (cx, cy, px, py, sc), ((cost, cc), (power, pc)) in zip(slots, reads):
        x = int(round(cx))
        box = _hand_art_box(cx, cy, sc)
        boxes[x] = box
        nm, d = (None, 999.0)
        read_power = power if power is not None and pc >= 0.6 else None   # before any fixing
        if names:
            art = scr.crop_img(*box)
            w, h = art.size
            nm, d = identify(art.crop((0, 0, int(w * HAND_CARD_ART_W / (HAND_COST_TO_POWER - 10)), h)),
                             part="left", allowed=allowed)
        # A cost shown in green has been lowered (Stark Island, etc.): the digit is read less
        # surely on green, so it's believed below the card's own cost when it's that colour.
        lowered = (cost is not None and cc >= 0.5
                   and _number_tint(scr, cx, cy, sc, "cost") == "green")
        if lowered:
            lowered_x.add(x)
        if nm is not None and d <= HAND_MATCH_MAX:
            base = deck_stats.get(nm) or (get_card_stats(nm))
            if base and lowered and cost < base[0]:
                pass   # (a lowered cost isn't a sign the art match is wrong)
            elif base and cost is not None and cc >= 0.8 and abs(cost - base[0]) > 2:
                # The cost is clear and far from that card's: the art match is wrong
                # (it would make a cheap card look unplayable). Name it another way.
                nm, base = None, None
            elif (base and cost is not None and power is not None and cc >= 0.75 and pc >= 0.75
                  and cost != base[0] and power != base[1]
                  and any(tuple(deck_stats.get(n) or get_card_stats(n) or (None, None)) == (cost, power)
                          for n in (deck_list or []) if n != nm)):
                # Both numbers are clear and neither is that card's, and a card in your deck
                # has exactly these: the picture was learned under the wrong name. Forget
                # it and name the card from its numbers.
                try:
                    w, h = art.size
                    forget_art(nm, art.crop((0, 0, int(w * HAND_CARD_ART_W / (HAND_COST_TO_POWER - 10)), h)))
                except Exception:
                    pass
                nm, base = None, None
        if nm is not None and d <= HAND_MATCH_MAX:
            if base:
                # A misread cost would make the advice suggest cards you can't afford, so
                # only believe a number that differs from the card's own when it's read clearly.
                if cost is None or (cost != base[0] and (cc < 0.8 or abs(cost - base[0]) > 2)
                                    and not (lowered and cost < base[0])):
                    cost = base[0]
                tint = _number_tint(scr, px, py, sc) if power is not None else None
                shown_changed = (tint == "green" and power > base[1]) or (tint == "red" and power < base[1])
                if power is None or (power != base[1] and ((pc < 0.85 and not (shown_changed and pc >= 0.6))
                                                           or _cut_off(power, base[1]))):
                    power = base[1]
            cards.append({"name": nm, "cost": cost, "power": power, "match": round(d, 2), "x": x,
                          "read_power": read_power})
        else:
            unknown.append((x, cost if cc >= 0.6 or lowered else None, power if pc >= 0.6 else None))
    layout = unknown

    from .cards import get_card
    taken = {c["name"] for c in cards}
    hand_tokens = _hand_tokens(deck_list, locations)

    def fits(n, cost, power, lowered=False):
        d = get_card(n)
        return ((cost is None or d.cost == cost or (lowered and d.cost > cost))
                and (power is None or d.power == power))

    # Cards the art didn't recognise: named from cost and power against your deck.
    # How sure each guess is decides whether the name on the card can overrule it.
    notes = {}       # x -> problem to report if the card's name doesn't settle it
    learnable = set()
    for x, cost, power in layout:
        read_power, cut_guess = power, False
        low = x in lowered_x
        cands = [n for n in (deck_list or []) if n not in taken and fits(n, cost, power, low)]
        if not cands and cost is not None and power is not None:
            # A two-digit Power with its second digit hidden ("14" read as "1"): a deck
            # card of that cost whose Power starts with the digit read.
            cut = [n for n in (deck_list or []) if n not in taken
                   and (get_card(n).cost == cost or (low and get_card(n).cost > cost))
                   and _cut_off(power, (deck_stats.get(n) or get_card_stats(n))[1])]
            if cut:
                cands, power = cut, (deck_stats.get(cut[0]) or get_card_stats(cut[0]))[1]
                cut_guess = True
        if not cands:
            # Cards that locations and abilities create (Rocks from Subterranea, etc.)
            # (only tokens something in play makes: Pizza Place's slices, a deck card's token)
            cands = [n for n in hand_tokens if fits(n, cost, power)] if cost is not None and power is not None else []
        shown_power = read_power if cut_guess else power   # what was read, not the guess
        shown = f"{'?' if cost is None else cost}/{'?' if shown_power is None else shown_power}"
        if len(cands) == 1:
            nm = cands[0]
            notes[x] = None   # (its art is learned only if the name on the card agrees)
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
        cards.append({"name": nm, "cost": cost, "power": power, "match": None, "x": x,
                      "maybe": list(cands) if len(cands) > 1 else None,
                      "read_power": read_power, "cut": cut_guess})
    cards.sort(key=lambda c: c["x"])

    # The name on the card settles cards the reader wasn't sure of, and cards that
    # aren't in your deck list: every card in the game can be recognised this way.
    width = HAND_COST_TO_POWER * (slots[0][4] if slots else 1.0)
    texts = _text_for_cards(hand_text, [c["x"] for c in cards], width) if hand_text else {}
    if ocr is not None:
        # The phone reads all the names in hand as one line, run together. Read the name
        # of each card that isn't surely recognised on its own, from just that card.
        by_x = {int(round(sl[0])): sl for sl in slots}
        for c in cards:
            sure = c.get("match") is not None and c["x"] not in notes and not c.get("maybe")
            sl = by_x.get(c["x"])
            if sure or sl is None:
                continue
            try:
                t = str(ocr(*hand_name_box(sl[0], sl[1], sl[4])) or "").replace("\n", " ").strip()
            except Exception:
                t = ""
            if t:
                texts[c["x"]] = t
                c["read"] = t   # shown in the saved screenshot's panel
    for c in cards:
        text = texts.get(c["x"], "")
        if not text:
            continue
        nm, sim = card_by_name(text, c["cost"], c["power"], deck_list)
        if nm is None:
            continue
        if nm == c["name"]:   # the name confirms the guess
            notes[c["x"]] = None
            c["maybe"] = None
            c["sure"] = True
            learnable.add(c["x"])
            continue
        guessed = c["x"] in notes   # named from cost and power, not from its art
        if not guessed and (sim < 0.8 or name_similarity(text, c["name"]) >= 0.6):
            continue   # the art said otherwise and the name isn't clear enough to overrule it
        if guessed and notes[c["x"]] is None and not c.get("cut") and sim < 0.75 \
                and nm not in (deck_list or []):
            # Its numbers fit exactly one card in your deck: a loose read of another card's
            # name ("MSTER" for Mystique, also 3/1) doesn't overrule that.
            continue
        d = get_card(nm)
        if c["cost"] is not None and c["power"] is not None and c["cost"] != d.cost and c["power"] != d.power:
            # Neither number fits that name: it's a neighbour's name read in between the two
            # cards ("GAMORA" over The Thing), not this card's.
            continue
        c["name"] = nm
        c["maybe"] = None
        if c["cost"] is None or abs(c["cost"] - d.cost) > 2:
            c["cost"] = d.cost
        if c["power"] is None:
            c["power"] = d.power
        notes[c["x"]] = None
        c["sure"] = True
        learnable.add(c["x"])

    # Still unnamed, or named only from its numbers: the phone can run several names in
    # hand together on one line ("ANTASTLC SHOARWK TIGIS ODIN"), so that line lands on one
    # card. A word anywhere in the hand's text that names a card with this Cost, and a
    # Power that fits what was read, names it.
    if hand_text:
        from .extra import is_created
        words = set()
        for item in hand_text:
            t = str(item.get("t", "")) if isinstance(item, dict) else ""
            words.update(w for w in re.split(r"[^A-Za-z']+", t) if len(w) >= 3)
        for c in cards:
            weak = (c["x"] in notes and notes[c["x"]]) or (c.get("cut") and not c.get("sure"))
            if not weak or c["cost"] is None:
                continue
            rp = c.get("read_power")
            names_now = {o["name"] for o in cards if o is not c}
            best = None
            for w in words:
                nm, sim = card_by_name(w, c["cost"], None, deck_list)
                if nm is None or sim < 0.75 or nm in names_now or nm == c["name"]:
                    continue
                if is_created(nm) and nm not in hand_tokens:
                    continue   # (Monster is 6/10 too: a token only something in play makes)
                d = get_card(nm)
                if not (d.cost == c["cost"] or (c["x"] in lowered_x and d.cost > c["cost"])):
                    continue
                if not (rp is None or d.power == rp or _cut_off(rp, d.power)):
                    continue
                if best is None or sim > best[1]:
                    best = (nm, sim)
            if best:
                d = get_card(best[0])
                c["name"], c["maybe"], c["cut"] = best[0], None, False
                c["power"] = rp if rp is not None and not _cut_off(rp, d.power) else d.power
                notes[c["x"]] = None
                c["sure"] = True
                learnable.add(c["x"])
    for c in cards:
        if c.get("cut") and not c.get("sure") and not notes.get(c["x"]):
            # Named from your deck by its Cost and the first digit of its Power: said in the
            # details (not a doubt), and counted as a correction if the advice is to retreat.
            notes[c["x"]] = (f"a {c['cost']}/{c.get('read_power')} card in hand was named "
                             f"{c['name']} from your deck (its Power looked cut off)")
        c["note"] = notes.get(c["x"])
        c["lowered"] = c["x"] in lowered_x
    for c in cards:
        if c.get("match") is not None and c["match"] <= 0.45 and not notes.get(c["x"]):
            c["sure"] = True   # its picture matched one already learned, closely
        if learn and c["x"] in learnable and c["name"] != "?" and not c["name"].startswith("Unknown") \
                and not (c.get("match") is not None and c["match"] <= 0.45):   # already known well
            learn_art(c["name"], scr.crop_img(*boxes[c["x"]]))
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
        near = sorted(targets, key=lambda tg: abs(tg[3] - tx) + 2 * abs(tg[4] - ty))
        best = near[0]
        if len(near) > 1:
            pair = _merged_names(t, tx, ty, near[0], near[1], b, deck_list)
            if pair:
                for tg, part in pair:
                    texts.setdefault(tg[:3], []).append((ty, tx, part))
                continue
        if abs(best[3] - tx) <= 80 and abs(best[4] - ty) <= 45:
            texts.setdefault(best[:3], []).append((ty, tx, t))
    for (side, i, k), parts in texts.items():
        text = " ".join(t for _, _, t in sorted(parts))
        if side == "me":
            c = b.my_cards[i][k]
            nm, sim = card_by_name(text, None, c["power"], deck_list)
            fits_now = not c["name"].startswith("Unknown") and name_similarity(text, c["name"]) >= 0.6
            if nm and deck_list and not _could_be_mine(nm, deck_list, b.locations):
                nm = None   # your cards come from your deck (or were made by something in play)
            if fits_now:
                c["weak"] = False   # the name on it agrees with the picture
            if nm and nm != c["name"] and not fits_now and (c["name"].startswith("Unknown") or sim >= 0.8):
                c["name"] = nm
                c["weak"] = sim < 0.75
                b.problems = [p for p in b.problems
                              if not (p.startswith("didn't recognise one of your cards") and f"location {i + 1}" in p)]
        else:
            nm, sim = card_by_name(text, None, b.opp_cards[i][k], None)
            cur = b.opp_named[i][k]
            if nm and cur and nm != cur and (sim < 0.85 or name_similarity(text, cur) >= 0.5):
                continue   # its picture named it: a different name has to be read clearly
            # A loose match ("Seinte" read as Selene) only counts if that card's own Power
            # is close to what's on screen; a close match always counts.
            if nm and (sim >= 0.75 or (sim >= 0.6 and _power_fits(nm, b.opp_cards[i][k]))):
                b.opp_named[i][k] = nm
                b.opp_sure[i][k] = sim >= 0.75


def _merged_names(t, tx, ty, a, b_, b, deck_list):
    """The phone sometimes reads two cards' names side by side as one line
    ("STORAO NIGHTCRAWLER"), placed between the two cards: then the whole line would go
    to one card, naming it after its neighbour. Split such a line where its two halves
    best match two names, the left half for the left card. Returns [(target, text)]."""
    if a[0] != b_[0] or a[1] != b_[1] or abs(a[4] - b_[4]) > 40:
        return None   # not two cards side by side on the same side of one location
    left, right = sorted((a, b_), key=lambda tg: tg[3])
    if not (left[3] + 20 < tx < right[3] - 20) or max(abs(left[4] - ty), abs(right[4] - ty)) > 45:
        return None   # not sitting between them
    words = t.split()
    if len(words) < 2:
        return None
    lists = deck_list if a[0] == "me" else None
    best = None
    for j in range(1, len(words)):
        l_txt, r_txt = " ".join(words[:j]), " ".join(words[j:])
        (ln, ls), (rn, rs) = card_by_name(l_txt, None, None, lists), card_by_name(r_txt, None, None, lists)
        if ln and rn and ln != rn and (best is None or ls + rs > best[0]):
            best = (ls + rs, l_txt, r_txt)
    if best is None or best[0] < 1.2:
        return None
    return [(left, best[1]), (right, best[2])]


def _power_fits(name, power):
    from .cards import get_card
    try:
        base = get_card(name).power
    except Exception:
        return False
    return power is None or base is None or abs(power - base) <= 2


def _unlikely_power(b, side, i, k, p):
    """A Power far above what that card has (20+ for one the reader doesn't know)."""
    from .cards import get_card
    name = b.my_cards[i][k]["name"] if side == "me" else (
        b.opp_named[i][k] if k < len(b.opp_named[i]) else None)
    if not name or name.startswith("Unknown"):
        return p >= 20
    try:
        base = get_card(name).power
    except Exception:
        return p >= 20
    return base is None or p > base + 9


_LOOKALIKE = {frozenset(p) for p in ("89", "68", "38", "56", "08", "06", "17", "39", "69", "58")}


def _could_be_mine(name, deck_list, locations):
    from .extra import is_created
    if name in deck_list or name in TOKENS or is_created(name):
        return True
    from .session import _creatable
    return name in _creatable(deck_list, locations)


def _fix_lane_totals(b):
    """A location total whose first or last digit went missing ("22" read as "2"): when
    every card on that side was read and they add up to a number that starts or ends
    with what was read, the cards are right and the total was cut short."""
    for i in range(3):
        for side in ("me", "opp"):
            total = b.my_power[i] if side == "me" else b.opp_power[i]
            powers = [c["power"] for c in b.my_cards[i]] if side == "me" else list(b.opp_cards[i])
            if total is None or not powers or any(p is None for p in powers):
                continue
            known = sum(powers)
            st, sk = str(total), str(known)
            # One card picked up a stray digit ("6" read as "26", Hawkeye's "1" as "15"):
            # dropping it makes the cards add up exactly, and that number is unlikely for
            # that card. Then the total was right and the card is fixed. This comes before
            # deciding the total lost a digit: both explain cards adding up to more than the
            # total, but only this one makes them add up exactly.
            stray = None
            if known > total:
                for k, p in enumerate(powers):
                    if p >= 10 and _unlikely_power(b, side, i, k, p):
                        for alt in (p % 10, p // 10):
                            if known - p + alt == total:
                                stray = (k, p, alt)
                                break
            if stray:
                k, p, alt = stray
                if side == "me":
                    b.my_cards[i][k]["power"] = alt
                else:
                    b.opp_cards[i][k] = alt
                b.problems.append(f"a {alt} at location {i + 1} was read as {p}; worked it out from the total")
                continue
            if known > total and len(sk) > len(st) and (sk.startswith(st) or sk.endswith(st)):
                if side == "me":
                    b.my_power[i] = known
                else:
                    b.opp_power[i] = known
                b.problems.append(f"location {i + 1}'s total {known} was read as {total}; used its cards' sum")
                continue
            # A one-digit total well under the cards lost its first digit too, with a small
            # bonus on top ("29" read as "9" for cards adding up to 26 with Mister Fantastic
            # next door): the smallest "_9" that fits the cards plus a bonus of up to 10.
            if 0 <= total < 10 and known >= 10 and known > total:
                fits = [total + 10 * d for d in range(1, 10) if 0 <= total + 10 * d - known <= 10]
                if fits:
                    if side == "me":
                        b.my_power[i] = fits[0]
                    else:
                        b.opp_power[i] = fits[0]
                    b.problems.append(f"location {i + 1}'s total {fits[0]} was read as {total}; "
                                      "its first digit was cut off")


def _lookalike(read, real):
    """Could `real` have been read as `read`: same length, one digit swapped for a look-alike."""
    a, b = str(read), str(real)
    if real < 0 or len(a) != len(b):
        return False
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diff) == 1 and frozenset(diff[0]) in _LOOKALIKE


def _fix_over(powers, total):
    """The opponent's cards add up to more than their total: a number picked up a stray
    digit ("3" read as "35"). Drop the digit that brings them closest without going over."""
    known = [p for p in powers if p is not None]
    if sum(known) - total < 10:
        return
    best = None
    for k, p in enumerate(powers):
        if p is None or p < 10:
            continue
        for alt in (p // 10, p % 10):
            new = sum(known) - p + alt
            if new <= total and (best is None or total - new < best[0]):
                best = (total - new, k, alt)
    if best:
        powers[best[1]] = best[2]


def _doubled(b, i, side):
    """Iron Man (or the like) on that side of the location: its total is doubled."""
    if side == "me":
        here = [c["name"] for c in b.my_cards[i]]
    else:
        here = [n for n in (b.opp_named[i] if i < len(b.opp_named) else []) if n]
    return any(n in ("Iron Man", "Champion") for n in here)


def _lane_bonus(b, i, side, powers):
    """Power a location's total shows beyond its cards because of recognised Ongoing
    cards: Iron Man doubling it, Mister Fantastic next door, Klaw on the left."""
    from .cards import get_card
    def names(j):
        if side == "me":
            return [c["name"] for c in b.my_cards[j]]
        return [n for n in (b.opp_named[j] if j < len(b.opp_named) else []) if n]
    bonus = 0
    for j in (i - 1, i + 1):
        if 0 <= j < 3:
            for n in names(j):
                if n == "Mister Fantastic":
                    m = re.search(r"\+(\d+) Power", get_card(n).text or "")
                    bonus += int(m.group(1)) if m else 2
                if n == "Klaw" and j == i - 1:
                    bonus += 6
    return bonus


def _reconcile_lanes(b):
    """Make each side's cards add up to its location total. A card whose number
    couldn't be read gets what's left over; a card read as "1" in a location that's
    10-18 short was a "1x" with its second digit hidden; and a location still 5 or more
    short has a card whose badge is hidden altogether (behind the name of the card above
    it), so it counts as a card: that location has one space fewer."""
    for i in range(3):
        for side in ("me", "opp"):
            total = b.my_power[i] if side == "me" else b.opp_power[i]
            if side == "me":
                powers = [c["power"] for c in b.my_cards[i]]
            else:
                powers = list(b.opp_cards[i])
            if total is not None and _doubled(b, i, side):
                total = total // 2
            if total is None:
                powers = [p if p is not None else 0 for p in powers]
            else:
                if side == "opp":
                    _fix_over(powers, total)
                unread = [k for k, p in enumerate(powers) if p is None]
                rest = total - sum(p for p in powers if p is not None)
                for n, k in enumerate(unread):
                    share = rest // len(unread) + (1 if n < rest % len(unread) else 0)
                    powers[k] = max(0, share)
                rest = total - sum(powers)
                ones = [k for k, p in enumerate(powers) if p == 1]
                zeros = [k for k, p in enumerate(powers) if p == 0]
                if 9 <= rest <= 18 and len(ones) == 1:
                    powers[ones[0]] = 1 + rest
                    b.problems.append(f"a {1 + rest} at location {i + 1} was read as 1; worked it out from the total")
                elif rest == 10 and len(zeros) == 1:
                    powers[zeros[0]] = 10
                    b.problems.append(f"a 10 at location {i + 1} was read as 0; worked it out from the total")
                elif (short := rest - _lane_bonus(b, i, side, powers)) > 0 and \
                        len([k for k, p in enumerate(powers) if p is not None and _lookalike(p, p + short)]) == 1:
                    # one number with a look-alike digit ("9" read as "3") makes it add up
                    k = next(k for k, p in enumerate(powers) if p is not None and _lookalike(p, p + short))
                    powers[k] += short
                    b.problems.append(f"a card's Power at location {i + 1} didn't add up; worked it out from the total")
                elif rest - _lane_bonus(b, i, side, powers) >= 5 and len(powers) < 4:
                    powers.append(rest)
                    who = "your" if side == "me" else "their"
                    b.problems.append(f"one of {who} cards at location {i + 1} is hidden; counted it from the total")
                    if side == "me":
                        b.my_cards[i].append({"name": f"Unknown ({rest})", "power": rest, "match": None,
                                              "bx": None, "by": None, "hidden": True})
                    else:
                        b.opp_named[i].append(None)
                        b.opp_sure[i].append(False)
            if side == "me":
                for c, p in zip(b.my_cards[i], powers):
                    c["power"] = p
            else:
                b.opp_cards[i] = powers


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
        fixed = total - (known - worst["power"])
        if fixed < 0 and base(worst) + shift >= 0:
            # Making them add up would take a card below zero where nothing makes Power
            # negative: it's the total that's wrong. Say so rather than invent a card.
            b.my_power[i] = None
            b.problems.append(f"couldn't read power at location {i + 1}")
            continue
        worst["power"] = fixed
        b.problems.append(f"a card's Power at location {i + 1} didn't add up; worked it out from the total")


def read_board(img: Image.Image, allowed_cards=None, deck_stats=None, ocr_cache=None,
               read_location_text=True, deck_list=None, learn=True, location_names=None,
               button_text=None, hand_text=None, board_text=None, ocr=None, on_turn=None) -> Board:
    """Read everything on screen. Pass the same ocr_cache dict between calls to
    skip re-reading location names that haven't changed. location_names: text
    already read from the three name bands by another OCR (the Android app uses
    Google's); then Tesseract isn't needed. on_turn(turn, final): told as soon as the
    screen is known to be your turn, before the slow part (cards and hand)."""
    scr = Screen(img)
    ocr_cache = ocr_cache if ocr_cache is not None else {}
    b = Board()
    deck_stats = deck_stats or {}
    if not scr.aspect_ok:
        b.problems.append("screen shape differs from the one this was tuned on; positions may be off")

    if _phase(scr) == "game_over" and _end_screen_text(button_text):
        b.phase = "game_over"
    elif _phase(scr) == "game_over":
        # No energy orb or Retreat button, but no "Collect Rewards" either: something is
        # covering the bottom of the screen (the phone's screenshot bar, a notification).
        b.phase = "not_my_turn"
        return b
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
        lit = button_active(scr)
        if lit and b.turn is None and not b.final:
            # Lit, but the number on it couldn't be read (something over the button, a
            # misread): still your turn. The session works out which turn from the match.
            b.phase = "my_turn"
            b.turn_guessed = True
            b.turn_conf = 0.0
        else:
            b.phase = "my_turn" if (b.turn is not None or b.final) and lit else "not_my_turn"
    if b.turn is not None and b.energy is not None and b.energy > b.turn + 1 and (
            b.energy_conf < 0.8 or b.energy > b.turn + 4):
        # Bonus energy (Altar of Death, Djinn...) is believed when the number is clear;
        # an unclear one that's well over the turn is likelier a misread digit.
        b.problems.append(f"read energy as {b.energy} on turn {b.turn}; used {b.turn}")
        b.energy = b.turn
    if b.phase == "my_turn" and b.turn is None and not b.final:
        if b.energy is not None:
            b.turn = min(6, b.energy)
        b.turn_guessed = True
        b.problems.append("couldn't read the turn number; worked out from the match")
    if on_turn is not None and b.phase == "my_turn":
        try:
            on_turn(None if b.turn_guessed else b.turn, b.final)
        except Exception:
            pass

    opp_pos = []
    for i in range(3):
        b.opp_power[i], _ = read_badge(scr, "lane", *LANE_OPP[i])
        b.my_power[i], _ = read_badge(scr, "lane", *LANE_ME[i])
        # A total of 100+ doesn't fit the usual crop ("112" read as "11"): look wider, and
        # take it only if it's really three digits (a wider look can pick up the frame).
        for side, pos in (("opp", LANE_OPP[i]), ("me", LANE_ME[i])):
            v, c = read_badge(scr, "lane_wide", *pos)
            if v is not None and v >= 100 and c >= 0.6:
                if side == "opp":
                    b.opp_power[i] = v
                else:
                    b.my_power[i] = v
        if b.opp_power[i] is None or b.my_power[i] is None:
            b.problems.append(f"couldn't read power at location {i + 1}")

        x0, x1, yc = LOC_NAME[i]
        band = scr.crop(x0, yc - 28, x1, yc + 28)
        key = (i, _band_key(band))
        if location_names is not None:
            raw = (location_names[i] or "").strip()
            # The phone also reads the board's text: the name again, and the effect below it
            # (a second chance when the name itself is misread: "Xandar" as "Jepuex").
            near_name, effect = _location_board_text(board_text, i)
            name = match_location(raw) if raw else None
            from .locations import is_known as _known
            if not (name and _known(name)):
                for alt in (near_name, ""):
                    alt_name = match_location(alt, effect) if (alt or effect) else None
                    if alt_name and _known(alt_name):
                        name = alt_name
                        break
            if name and "reveal" in name.lower():
                name = None
            b.unrevealed[i] = name is None and "reveal" in " ".join((raw, near_name, effect)).lower()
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
                if name is None and "reveal" in raw.lower():
                    name = ""   # still to be revealed (kept apart from an unread name)
                if read_location_text and name and not is_known(name):
                    tx0, tx1, ty0, ty1 = LOC_TEXT[i]
                    text = _tesseract(_white_text(scr.crop(tx0, ty0, tx1, ty1)), psm=6) or ""
            ocr_cache[key] = (name, text)
        if location_names is None:
            b.locations[i], b.location_text[i] = ocr_cache[key]
            if b.locations[i] == "":
                b.locations[i], b.unrevealed[i] = None, True

        for bx, by, power in find_lane_cards(scr, MY_SLOTS[i], LANE_ME[i]):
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
            # A match past 0.7 is a guess (a Namor copy came out as Iron Man at 0.7-0.8):
            # what the session knows (this card last turn, the card that left your hand)
            # comes first.
            weak = not nm.startswith("Unknown") and d > BOARD_SURE_MATCH
            b.my_cards[i].append({"name": nm, "power": power, "match": round(d, 2), "bx": bx, "by": by,
                                  "weak": weak})
        found = find_lane_cards(scr, OPP_SLOTS[i], LANE_OPP[i])
        for bx, by, power in found:
            b.opp_cards[i].append(power)
            # Their card, if its art is one the reader knows
            nm, d = identify(scr.crop_img(*board_art_box(bx, by)), "full", None)
            b.opp_named[i].append(nm if nm is not None and d <= BOARD_MATCH_MAX else None)
            b.opp_sure[i].append(nm is not None and d <= BOARD_SURE_MATCH)
            opp_pos.append((i, len(b.opp_cards[i]) - 1, bx, by))
        # Their cards kept face down (Lemuria's turn, Dark Dimension): a card back, no badge.
        # They aren't in the total yet; the advice counts them as cards about to be revealed.
        # Card backs can be any design the player picked: the blue default is seen by its
        # colour, any other by the SNAP logo on it, read by the phone.
        b.opp_face_down[i] = sum(
            1 for sx, sy in OPP_SLOTS[i]
            if not any(abs(sx - x) < 60 and abs(sy - y) < 60 for x, y, _ in found)
            and (_face_down_card(scr, sx, sy) or _snap_logo_at(board_text, sx, sy)))

    if board_text:
        _name_board_cards(b, board_text, opp_pos, deck_list)
    # Mojoworld: whoever has more cards there gets +100. Take it off that total while the
    # cards are checked against it, and put it back after. A total under 100 there lost
    # a digit ("112" read as "11"): it's left unread rather than trusted.
    mojo = []
    for i in range(min(3, len(b.locations))):
        if b.locations[i] != "Mojoworld":
            continue
        mine, theirs = len(b.my_cards[i]), len(b.opp_cards[i])
        if mine == theirs:
            continue
        side = "me" if mine > theirs else "opp"
        t = b.my_power[i] if side == "me" else b.opp_power[i]
        if t is None:
            continue
        new = t - 100 if t >= 100 else None
        if new is None:
            b.problems.append(f"couldn't read power at location {i + 1}")
        if side == "me":
            b.my_power[i] = new
        else:
            b.opp_power[i] = new
        mojo.append((i, side))
    _fix_lane_totals(b)
    _check_card_powers(b, deck_stats)
    _reconcile_lanes(b)
    for i, side in mojo:
        if side == "me" and b.my_power[i] is not None:
            b.my_power[i] += 100
        elif side == "opp" and b.opp_power[i] is not None:
            b.opp_power[i] += 100
    b.hand, probs = read_hand(scr, allowed_cards, deck_stats, deck_list, learn, hand_text=hand_text,
                              locations=b.locations, ocr=ocr)
    b.problems += probs
    b.doubts = doubts_from(b)
    return b
