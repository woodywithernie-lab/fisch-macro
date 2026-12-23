"""
Reads the little icons above "Max Level" in Fisch: event, weather and sun/moon.

Every icon is compared with the examples in sky_icons.json. An icon it doesn't know is
reported as "unknown" and saved to sky_unknown.json so it can be named and added later.
The icons are hidden while a fish is being reeled in; then every value is None.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ICONS = os.path.join(HERE, "sky_icons.json")
UNKNOWN = os.path.join(HERE, "sky_unknown.json")

# Boxes in a 1000 x 665 game area. The HUD sits in the bottom-right corner.
REF_W, REF_H = 1000.0, 665.0
TOP, SIZE = 571, 22
SLOTS = {"event": 907, "weather": 929, "time": 950, "season": 972}
EVENT_2 = 885                         # a second event at the same time shows left of the first
STRIP = (882, 569, 115, 26)           # what to capture, covering all slots with a margin
MATCH = {"event": 0.5, "weather": 0.72, "time": 0.72}
LEAD = 0.1                            # how much better than the next best icon it must be


def patch(px, x0, y0):
    """SIZE x SIZE brightness values (brightest channel). px(x, y) -> (r, g, b)."""
    return [max(px(x0 + i, y0 + j)) for j in range(SIZE) for i in range(SIZE)]


def _lines(p):
    """Only what is brighter than its surroundings, so a lit background doesn't count."""
    out = []
    for j in range(SIZE):
        rows = range(max(0, j - 2) * SIZE, min(SIZE, j + 3) * SIZE, SIZE)
        for i in range(SIZE):
            a, b = max(0, i - 2), min(SIZE, i + 3)
            mean = sum(sum(p[r + a:r + b]) for r in rows) / float(len(rows) * (b - a))
            out.append(min(70.0, max(0.0, p[j * SIZE + i] - mean)))
    return out


def _norm(p):
    m = sum(p) / float(len(p))
    d = [v - m for v in p]
    n = sum(v * v for v in d) ** 0.5
    return [v / n for v in d] if n > 1e-6 else None


def has_icon(p):
    """An icon is thin lines clearly brighter than what is on BOTH sides of them. The edge of
    a plank or a wall behind the icons is darker on one side only."""
    n = 0
    for j in range(3, SIZE - 3):
        for i in range(3, SIZE - 3):
            v = p[j * SIZE + i]
            thin = sum(1 for a, b in ((3, 0), (0, 3), (3, 3), (3, -3))
                       if v - max(p[(j + b) * SIZE + i + a], p[(j - b) * SIZE + i - a]) > 25)
            if thin >= 2:
                n += 1
    return n >= 20


def match(px, x0, y0, icons):
    """(name, score, lead over the next best) for the icon box at x0, y0, allowing a 1 px shift."""
    best = {}
    for dx, dy in ((0, 0), (0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        q = _norm(_lines(patch(px, x0 + dx, y0 + dy)))
        if q is None:
            continue
        for name, t in icons:
            best[name] = max(best.get(name, 0.0), sum(a * b for a, b in zip(q, t)))
        if best and max(best.values()) > 0.9:
            break
    ranked = sorted(((v, n) for n, v in best.items()), reverse=True)
    if not ranked:
        return None, 0.0, 0.0
    return ranked[0][1], ranked[0][0], ranked[0][0] - (ranked[1][0] if len(ranked) > 1 else 0.0)


def load_icons(path=ICONS):
    try:
        with open(path) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    return {slot: [(e["name"], _norm(_lines(e["pixels"]))) for e in items] for slot, items in raw.items()}


def surge(px, icons):
    """
    "shiny", "sparkling" or None. The Shiny Surge and the Night of the Luminous have the same
    star, in yellow or green, left of the aurora when there is one. Both are looked for in the
    green part of the picture: over sunlit wood the green star is no brighter than the wood.
    """
    def green(x, y):
        return (px(x, y)[1],) * 3

    for x in (SLOTS["event"], EVENT_2):
        for look in (green, px):
            name, score, lead = match(look, x, TOP, icons.get("event", []))
            if name == "shiny surge" and score >= MATCH["event"] and lead >= LEAD:
                lines = _lines(patch(green, x, TOP))
                best = sorted(range(len(lines)), key=lambda i: -lines[i])[:20]
                spots = [px(x + i % SIZE, TOP + i // SIZE) for i in best]
                return "sparkling" if sum(p[1] - p[0] for p in spots) > 0 else "shiny"
    return None


def read(px, icons):
    """px works in reference coordinates. Returns ({slot: name / "unknown" / None}, {slot: pixels}).
    The first also says under "surge" which star is out, if any."""
    def look(slot, x):
        name, score, lead = match(px, x, TOP, icons.get(slot, []))
        if score >= MATCH[slot] and lead >= LEAD:
            return name, None
        p = patch(px, x, TOP)
        return ("unknown", p) if has_icon(p) else (None, None)

    out, raw = {}, {}
    for slot in ("time", "weather", "event"):
        out[slot], p = look(slot, SLOTS[slot])
        if p:
            raw[slot] = p
        if out["time"] is None:
            break
    if out.get("event") not in (None, "aurora"):    # two at once: the aurora is what matters
        if look("event", EVENT_2)[0] == "aurora":
            out["event"] = "aurora"
    if out["time"] is None:                      # HUD hidden: nothing here can be trusted
        return {"event": None, "weather": None, "time": None, "surge": None}, {}
    out["surge"] = surge(px, icons)
    if out["event"] != "aurora":                 # it shows up best in the green part, too
        for x in (SLOTS["event"], EVENT_2):
            name, score, lead = match(lambda a, b: (px(a, b)[1],) * 3, x, TOP, icons.get("event", []))
            if name == "aurora" and score >= MATCH["event"] and lead >= LEAD:
                out["event"] = "aurora"
                raw.pop("event", None)
                break
    if out["event"] in (None, "unknown", "shiny surge") and out["surge"]:
        out["event"] = "luminous" if out["surge"] == "sparkling" else "shiny surge"
        raw.pop("event", None)
    return out, raw


_last = {}


def remember_unknown(raw):
    """Keep a copy of new icons (at most 20 different ones). Returns how many were added."""
    try:
        with open(UNKNOWN) as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = []
    added = 0
    for slot, p in raw.items():
        q = _norm(p)
        if q is None or len(seen) >= 20:
            continue
        before, _last[slot] = _last.get(slot), q
        if before is None or sum(a * b for a, b in zip(q, before)) < 0.9:
            continue                             # icons slide in: wait until it looks the same twice
        if any(e["slot"] == slot and sum(a * b for a, b in zip(q, _norm(e["pixels"]))) >= 0.72 for e in seen):
            continue
        seen.append({"slot": slot, "pixels": p})
        added += 1
    if added:
        with open(UNKNOWN, "w") as f:
            json.dump(seen, f)
    return added
