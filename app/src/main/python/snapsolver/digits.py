"""Read the numbers Snap draws in its badges (power, cost, energy, turn).

The numbers are white (or green when buffed) with a dark outline, on badges
whose colour and brightness vary. Each crop is thresholded on its own, split
into glyphs, and each glyph is matched against templates learned from real
screenshots (snapsolver/data/digits.npz).
"""
from __future__ import annotations

import os

import numpy as np

DATA = os.path.join(os.path.dirname(__file__), "data")
TEMPLATE_FILE = os.path.join(DATA, "digits.npz")
GLYPH_H, GLYPH_W = 28, 22

_templates = None


def _otsu(values: np.ndarray) -> float:
    hist, edges = np.histogram(values, bins=64, range=(0, 256))
    total = hist.sum()
    if total == 0:
        return 128.0
    sum_all = (hist * edges[:-1]).sum()
    w0 = s0 = 0.0
    best, best_t = -1.0, 128.0
    for i in range(64):
        w0 += hist[i]
        if w0 == 0 or w0 == total:
            continue
        s0 += hist[i] * edges[i]
        m0 = s0 / w0
        m1 = (sum_all - s0) / (total - w0)
        between = w0 * (total - w0) * (m0 - m1) ** 2
        if between > best:
            best, best_t = between, edges[i + 1]
    return best_t


def digit_mask(crop: np.ndarray, floor: int = 150) -> np.ndarray:
    """Pixels that belong to the number: bright white-ish, or bright green."""
    c = crop.astype(np.int16)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    mn = c.min(axis=2)
    h, w = mn.shape
    inner = mn[h // 6: h - h // 6, w // 6: w - w // 6]
    t = max(floor, _otsu(inner.ravel()))
    white = mn > t
    green = (g - np.maximum(r, b) > 60) & (g > 150)
    red = (r > 190) & (g < 65) & (b < 95)        # reduced Power is shown in red
    return white | green | red


def _components(mask: np.ndarray):
    """4-connected components, returned as a list of (ys, xs) arrays.

    Works on horizontal runs of pixels rather than single pixels (pure Python,
    no scipy), which is many times faster on these small masks."""
    h, w = mask.shape
    padded = np.zeros((h, w + 2), np.int8)
    padded[:, 1:-1] = mask
    d = np.diff(padded, axis=1)
    sy, sx = np.nonzero(d == 1)      # run starts, row by row (row-major order)
    _, ex = np.nonzero(d == -1)      # run ends, in the same order
    runs = list(zip(sy.tolist(), sx.tolist(), ex.tolist()))   # (y, x0, x1)
    rows = [[] for _ in range(h)]    # run indexes per row
    for i, y in enumerate(sy.tolist()):
        rows[y].append(i)
    parent = list(range(len(runs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for y in range(1, h):
        above = rows[y - 1]
        if not above:
            continue
        for i in rows[y]:
            _, a, b = runs[i]
            for j in above:
                _, pa, pb = runs[j]
                if a < pb and pa < b:  # the two runs touch vertically
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[ri] = rj
    groups = {}
    for i in range(len(runs)):
        groups.setdefault(find(i), []).append(runs[i])
    comps = []
    for rs in groups.values():
        ys = np.concatenate([np.full(b - a, y) for y, a, b in rs])
        xs = np.concatenate([np.arange(a, b) for y, a, b in rs])
        comps.append((ys, xs))
    return comps


def _open(mask: np.ndarray) -> np.ndarray:
    """Erode then dilate by one pixel: thin lines (badge outlines, sparkles, the edge of
    a name logo) that touch a digit and join it to the frame fall away; strokes stay."""
    h, w = mask.shape
    p = np.pad(mask, 1)
    er = np.ones_like(mask)
    for dy in range(3):
        for dx in range(3):
            er &= p[dy:dy + h, dx:dx + w]
    p = np.pad(er, 1)
    out = np.zeros_like(mask)
    for dy in range(3):
        for dx in range(3):
            out |= p[dy:dy + h, dx:dx + w]
    return out & mask


def glyphs(crop: np.ndarray, min_h: float = 0.3, max_h: float = 0.95, floor: int = 150, with_sign=False,
           opened=False):
    """Split a badge crop into glyph images (left to right). With with_sign, also
    says whether a minus sign stands before the number: (glyphs, negative).
    opened: clean thin lines off the number first (a second try, when the plain one fails)."""
    mask = digit_mask(crop, floor)
    if opened:
        mask = _open(mask)
    h, w = mask.shape
    out = []
    comps = _components(mask)
    boxes = {}
    for ys, xs in comps:
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        gh, gw = y1 - y0, x1 - x0
        if gh < min_h * h or gh > max_h * h or len(ys) < 12:
            continue
        if y0 == 0 or x0 == 0 or y1 == h or x1 == w:
            continue  # touches the edge: badge border or background, not a digit
        cx = (x0 + x1) / 2
        if not (0.12 * w <= cx <= 0.88 * w):
            continue  # the glowing rim of the badge, not a digit
        if gw < 0.3 * gh:
            continue  # a thin sliver of rim or frame
        if gw < 0.42 * gh and not (0.3 * w <= cx <= 0.7 * w) and len(ys) < 0.45 * gh * gw:
            continue  # the curved glowing rim at the badge's side (thin arc, mostly empty box)
        g = np.zeros((gh, gw), dtype=bool)
        g[ys - y0, xs - x0] = True
        boxes[x0] = (y0, y1)
        # Two digits fused together: split at the thinnest column.
        if gw > 1.05 * gh:
            cols = g.sum(axis=0)
            lo, hi = int(gw * 0.3), int(gw * 0.7)
            cut = lo + int(np.argmin(cols[lo:hi]))
            out.append((x0, g[:, :cut]))
            out.append((x0 + cut, g[:, cut:]))
        else:
            out.append((x0, g))
    out.sort(key=lambda t: t[0])
    if out:
        # Digits of one number share a height; drop shorter specks.
        tallest = max(g.shape[0] for _, g in out)
        out = [(x, g) for x, g in out if g.shape[0] >= 0.8 * tallest]
    if not with_sign:
        return [g for _, g in out]
    return [g for _, g in out], bool(out) and _minus_before(comps, out[0][0], boxes.get(out[0][0]), mask.shape)


def _minus_before(comps, fx0, ybox, shape):
    """A short flat bar just left of the first digit, at mid height: a minus sign."""
    if ybox is None:
        return False
    fy0, fy1 = ybox
    dh = fy1 - fy0
    h, w = shape
    for ys, xs in comps:
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        gh, gw = y1 - y0, x1 - x0
        if x0 == 0 or y0 == 0 or y1 == h:
            continue
        if not (x1 <= fx0 + 2 and fx0 - x1 < 0.8 * dh):
            continue
        if gh > 0.35 * dh or not (0.22 * dh <= gw <= 1.0 * dh):
            continue
        cy = (y0 + y1) / 2
        if fy0 + 0.25 * dh <= cy <= fy0 + 0.75 * dh and len(ys) >= 0.5 * gh * gw:
            return True
    return False


def normalize(g: np.ndarray) -> np.ndarray:
    """Scale a glyph to a fixed height, keep its aspect, centre it in a fixed box."""
    gh, gw = g.shape
    scale = GLYPH_H / gh
    nw = max(1, min(GLYPH_W, int(round(gw * scale))))
    yi = np.clip((np.arange(GLYPH_H) / scale).astype(int), 0, gh - 1)
    xi = np.clip((np.arange(nw) * gw / nw).astype(int), 0, gw - 1)
    small = g[yi][:, xi]
    box = np.zeros((GLYPH_H, GLYPH_W), dtype=np.float32)
    off = (GLYPH_W - nw) // 2
    box[:, off:off + nw] = small
    return box


def holes(g: np.ndarray):
    """Enclosed holes of a glyph: (count, centre y of the biggest, its height), both as fractions."""
    h, w = g.shape
    bg = ~np.pad(g, 1)
    comps = _components(bg)
    inner = []
    for ys, xs in comps:
        if ys.min() == 0 or xs.min() == 0 or ys.max() == h + 1 or xs.max() == w + 1:
            continue
        if len(ys) < max(4, 0.01 * h * w):
            continue
        inner.append((len(ys), ys))
    if not inner:
        return 0, 0.5, 0.0
    inner.sort(key=lambda t: -t[0])
    ys = inner[0][1] - 1
    return len(inner), float(ys.mean() / h), float((ys.max() - ys.min() + 1) / h)


def _blur(a):
    p = np.pad(a, 1, mode="edge")
    return sum(p[dy:dy + a.shape[0], dx:dx + a.shape[1]] for dy in range(3) for dx in range(3)) / 9.0


def _load():
    global _templates
    if _templates is None:
        if os.path.exists(TEMPLATE_FILE):
            d = np.load(TEMPLATE_FILE)
            _templates = (d["glyphs"], d["labels"], d["aspects"], d["holes"])
        else:
            _templates = (np.zeros((0, GLYPH_H, GLYPH_W), np.float32), np.zeros(0, int), np.zeros(0),
                          np.zeros((0, 3)))
    return _templates


def classify(g: np.ndarray):
    """Return (digit, distance). Lower distance = more confident."""
    glyph_set, labels, aspects, hole_f = _load()
    if len(labels) == 0:
        return None, 1.0
    n = _blur(normalize(g))
    asp = g.shape[1] / g.shape[0]
    hc, hy, hh = holes(g)
    dist = (np.abs(glyph_set - n).mean(axis=(1, 2)) + 0.5 * np.abs(aspects - asp)
            + 0.25 * (hole_f[:, 0] != hc) + 0.3 * np.abs(hole_f[:, 1] - hy) + 0.3 * np.abs(hole_f[:, 2] - hh))
    i = int(np.argmin(dist))
    return int(labels[i]), float(dist[i])


def read_number(crop: np.ndarray, max_digits: int = 2, floor: int = 150, max_dist: float = 0.35,
                min_h: float = 0.3, max_h: float = 0.95, signed=False, retry=True):
    """Read a number (-99 to 99 with signed) from a badge crop. Returns (value or None, confidence 0-1).
    retry=False skips the second, cleaned-up try (for callers that search many spots)."""
    v, c = _read_number(crop, max_digits, floor, max_dist, min_h, max_h, signed, False)
    if v is None and retry:
        # Something thin (the badge's outline, a logo's edge) may be joined to the digits
        v, c = _read_number(crop, max_digits, floor, max_dist, min_h, max_h, signed, True)
    return v, c


def _read_number(crop, max_digits, floor, max_dist, min_h, max_h, signed, opened):
    neg = False
    if signed:
        gs, neg = glyphs(crop, min_h=min_h, max_h=max_h, floor=floor, with_sign=True, opened=opened)
    else:
        gs = glyphs(crop, min_h=min_h, max_h=max_h, floor=floor, opened=opened)
    if not gs:
        return None, 0.0
    if len(gs) > max_digits:
        # keep the tallest glyphs (stray specks are smaller), in reading order
        keep = sorted(sorted(range(len(gs)), key=lambda i: -gs[i].shape[0])[:max_digits])
        gs = [gs[i] for i in keep]
    digits, worst = [], 0.0
    for g in gs:
        d, dist = classify(g)
        if d is None or dist > max_dist:
            return None, 0.0
        digits.append(d)
        worst = max(worst, dist)
    value = int("".join(str(d) for d in digits))
    return (-value if neg else value), max(0.0, 1.0 - worst / max_dist)


def _shift(a, dy, dx):
    out = np.zeros_like(a)
    h, w = a.shape
    out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] = a[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
    return out


def _variants(g):
    """Small distortions of a glyph so a few samples cover more renderings."""
    yield g
    p = np.pad(g, 1)
    grown = p | _shift(p, 1, 0) | _shift(p, -1, 0) | _shift(p, 0, 1) | _shift(p, 0, -1)
    yield grown[1:-1, 1:-1]
    thin = p & _shift(p, 1, 0) & _shift(p, -1, 0) & _shift(p, 0, 1) & _shift(p, 0, -1)
    if thin.sum() > 0.4 * g.sum():
        yield thin[1:-1, 1:-1]
    h, w = g.shape
    for k in (-0.08, 0.08):  # more or less italic
        extra = int(abs(k) * h) + 1
        sheared = np.zeros((h, w + extra), dtype=bool)
        for y in range(h):
            off = int(abs(k) * ((h - y) if k > 0 else y))
            sheared[y, off:off + w] = g[y]
        cols = np.nonzero(sheared.any(axis=0))[0]
        yield sheared[:, cols.min():cols.max() + 1]


def save_templates(samples):
    """samples: list of (glyph bool array, label)."""
    os.makedirs(DATA, exist_ok=True)
    samples = [(v, l) for g, l in samples for v in _variants(g)]
    gl = np.stack([_blur(normalize(g)) for g, _ in samples]).astype(np.float32)
    lb = np.array([l for _, l in samples], dtype=int)
    asp = np.array([g.shape[1] / g.shape[0] for g, _ in samples])
    hf = np.array([holes(g) for g, _ in samples], dtype=np.float32)
    np.savez_compressed(TEMPLATE_FILE, glyphs=gl, labels=lb, aspects=asp, holes=hf)
    global _templates
    _templates = None
