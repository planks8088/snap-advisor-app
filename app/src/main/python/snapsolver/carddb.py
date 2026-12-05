"""The full card and location list, from Marvel Snap Zone.

`update()` downloads the current lists (the same feed marvelsnapzone.com's own
card pages use) and saves them in snapsolver/data/. Until a download has
worked, a copy bundled with the advisor is used instead.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.request

DATA = os.path.join(os.path.dirname(__file__), "data")
# Where downloads and learned data go (the package folder can be read-only, e.g. in the app).
WRITE = os.environ.get("SNAP_DATA_DIR") or DATA
FEED = "https://marvelsnapzone.com/getinfo/?searchtype={kind}&searchcardstype=true"
FILES = {
    "cards": ("db_cards.json", "snapshot_cards.json"),
    "locations": ("db_locations.json", "snapshot_locations.json"),
}

_cache: dict = {}


def clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    text = html.unescape(text).replace("’", "'").replace("‘", "'").replace(" ", " ")
    return re.sub(r"\s+", " ", text).strip()


def _slim(kind, raw):
    out = []
    for r in raw:
        name = r.get("name") or ""
        if not name or name.startswith("<"):
            continue
        rec = {"id": r.get("carddefid") or r.get("cid") or name, "name": name.strip(),
               "ability": clean(r.get("ability", "")), "status": r.get("status", "")}
        if kind == "cards":
            if r.get("type") not in (None, "Character"):
                continue
            try:
                rec["cost"], rec["power"] = int(r.get("cost")), int(r.get("power"))
            except (TypeError, ValueError):
                continue
            rec["source"] = r.get("source", "")
            rec["art"] = r.get("art", "")
        out.append(rec)
    return out


def download(kind, timeout=30):
    req = urllib.request.Request(FEED.format(kind=kind),
                                 headers={"User-Agent": "Mozilla/5.0 (snap-advisor; personal use)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8-sig"))
    raw = (payload.get("success") or {}).get("cards") or []
    rows = _slim(kind, raw)
    if len(rows) < (100 if kind == "cards" else 50):
        raise ValueError(f"only {len(rows)} {kind} in the download")
    return rows


def update(max_age_hours=24.0, force=False):
    """Refresh both lists if they're older than max_age_hours. Returns a short status line."""
    msgs = []
    for kind, (live_file, _) in FILES.items():
        path = os.path.join(WRITE, live_file)
        age = (time.time() - os.path.getmtime(path)) / 3600 if os.path.exists(path) else None
        if not force and age is not None and age < max_age_hours:
            continue
        try:
            rows = download(kind)
            with open(path + ".tmp", "w") as f:
                json.dump({"source": FEED.format(kind=kind), "retrieved": time.strftime("%Y-%m-%d"),
                           kind: rows}, f, separators=(",", ":"))
            os.replace(path + ".tmp", path)
            msgs.append(f"{len(rows)} {kind}")
            _cache.pop(kind, None)
        except Exception as e:  # offline, site changed, etc.: keep what we have
            msgs.append(f"couldn't update {kind} ({e.__class__.__name__}); using {info(kind)}")
    return "Card list: " + ("; ".join(msgs) if msgs else "up to date")


def _load(kind):
    if kind not in _cache:
        live_file, snap_file = FILES[kind]
        for path in (os.path.join(WRITE, live_file), os.path.join(DATA, snap_file)):
            if os.path.exists(path):
                with open(path) as f:
                    d = json.load(f)
                _cache[kind] = (d.get("retrieved", "?"), {r["name"]: r for r in d[kind]})
                break
        else:
            _cache[kind] = ("none", {})
    return _cache[kind]


def info(kind):
    retrieved, rows = _load(kind)
    return f"list from {retrieved}"


def _key(name):
    return "".join(ch for ch in name.lower() if ch.isalnum())


def card(name):
    rows = _load("cards")[1]
    if name in rows:
        return rows[name]
    k = _key(name)
    for n, r in rows.items():
        if _key(n) == k:
            return r
    return None


def location(name):
    rows = _load("locations")[1]
    if name in rows:
        return rows[name]
    k = _key(name)
    for n, r in rows.items():
        if _key(n) == k:
            return r
    return None


def card_names(released_only=True):
    rows = _load("cards")[1]
    return [n for n, r in rows.items() if not released_only or r.get("status") == "released"]


def location_names():
    return list(_load("locations")[1])
