#!/usr/bin/env python3
"""
Travel helper for the Fisch macro. Reads the game's own text (GPS line, menus) with the
Mac's built-in text recognition, so it can move the character without anybody steering.

  python fisch_travel.py where                 print the GPS position
  python fisch_travel.py sunstone              Mystic Mirror (goes to wherever it is set)
  python fisch_travel.py home                  the same, then faces the water with the rod out
  python fisch_travel.py moosewood             Magic Mirror
  python fisch_travel.py whistle "Atlantis" "Zeus"   Traveler's Whistle: tab, place
  python fisch_travel.py boat                  spawn the boat and sit in it
  python fisch_travel.py goto "grand reef"     drive there (a name below, or X Z numbers)
  python fisch_travel.py read                  print all text on the game screen
Add --focus to bring Roblox to the front first. F10 or Ctrl-C stops it.
"""
import difflib
import heapq
import functools
import json
import math
import os
import re
import sys
import threading
import time

import objc
import Quartz

import fisch_macro as fm

_ns = {}
objc.loadBundle("Vision", _ns, bundle_path="/System/Library/Frameworks/Vision.framework")

BOAT = "Dutchman"
HOME_SPOT, HOME_EXIT = (-922, -1330), (-1456, -1604)
SWIM_BELOW = 126                           # height of the sea, roughly
RAILING = (-913.5, -1100.5)                # where it stands to fish
HOME_FACING = 168                          # looks over the railing at the water
HOME_TRAIL = [(-955, -1040), (-938, -1078), (-918, -1117)]     # Merlin -> harbour deck (seen)
FOOT = (-936, -1080)                       # the foot of the deck: only from here it can jump up (seen)
BUFFS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "buffs.json")
BUFF_HOURS = fm.BUFF_HOURS                  # when to buy again; they last 8 hours
TOP_UP_HOURS = 1.0                          # at Merlin anyway: fill up whatever is older than this
BUFF_ICONS = (0.0, 0.70, 0.185, 0.27)      # bottom left: "Lucky V" and "Lure IV" are Merlin's
BUFF_NAMES = {"luck": r"l[uv]c[kr]y\s*v\b", "lure": r"l[uv]re\s*[il1|]v\b"}
SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_settings.json")
ANGLER_TALK = (0.0, 0.07, 1.0, 0.68)        # his question can be anywhere across the screen
MERLIN_TALK = (0.3, 0.15, 0.69, 0.6)        # his words and the answers: wide, for they are drawn
ANSWERS = (0.38, 0.2, 0.61, 0.55)           # bigger the closer the camera is
BOOST_WORDS = {"luck": r"[li1|]uck", "lure": r"[li1|]ure"}
COMPASS = {"N": 0, "NW": 45, "W": 90, "SW": 135, "S": 180, "SE": 225, "E": 270, "NE": 315}
WHISTLE_KEY, MYSTIC_KEY = "6", "8"
KEY = {"left": 123, "right": 124, "a": 0, "s": 1, "d": 2, "g": 5, "w": 13, "e": 14, "i": 34, "o": 31, "1": 18, "6": 22, "8": 28, "space": 49}
GPS_BAND = (0.36, 0.830, 0.28, 0.062)      # where the XYZ line is, as part of the game area
GPS_LINE = (0.36, 0.8455, 0.28, 0.0217)    # just that line, without "Press (G) To Open"
GPS_LOOKS = ((GPS_LINE, 2), (GPS_BAND, 1), (GPS_LINE, 3))
# On an ordinary (non-Retina) screen the numbers are only 7 dots high: several looks, compared.
GPS_WIDE = (0.30, 0.80, 0.40, 0.10)
GPS_SOFT = (((0.36, 0.838, 0.28, 0.036), 2), (GPS_WIDE, 1.5), (GPS_WIDE, 3), (GPS_LINE, 1.5))
MERLIN = (-950, 222, -985)                 # where the Mystic Mirror lands
MERLIN_FACING = 303                        # all his words on screen; behind the camera he has no Talk button

# X, Z. From guides (droidgamers.com, stealthygaming.com), except those marked "seen".
PLACES = {
    "sunstone": (-933, -1111), "sunstone spot": (-922, -1286),   # spot: seen
    "grand reef": (-3575, 524), "moosewood": (360, 264), "roslit bay": (-1462, 717),
    "desolate deep": (-787, -3104), "tidefall": (3223, 850), "castaway cliffs": (690, -1693),
    "lost jungle": (-2680, -2078), "mushgrove": (2444, -680), "terrapin": (-196, 1945),
    "statue": (38, -1013), "forsaken shores": (-2485, 1562), "snowcap": (2612, 2397),
    "ancient isle": (6000, 300), "birch cay": (1650, -2350), "earmark": (1200, 530),
    "haddock rock": (-500, -505), "the arch": (1100, -1250), "harvester spike": (-1260, 1550),
    # from fischipedia.org
    "everturn forest": (2365, -2330), "cursed isle": (1860, 1210), "scoria reach": (-4781, -1378),
    "drylands": (-6200, -1500), "open sea": (-1456, -1604),
}
# What the signs out at sea say, where that isn't just the name above.
SIGNS = {"mushgrove": "mushgrove swamp", "terrapin": "terrapin island", "statue": "statue of sovereignty",
         "snowcap": "snowcap island", "sunstone": "sunstone island", "moosewood": "moosewood island",
         "earmark": "earmark island"}
NO_SIGN = ("sunstone spot", "open sea")
# Where the Traveler's Whistle goes: (its tab, what to look for there, the steps before it).
# Its places only open up from certain spots (fischipedia.org).
WHISTLE = {}
for _tab, _from, _names in (
        ("Mariana", ["drive:roslit bay"], ("Volcanic Vents", "Challenger's Deep", "Abyssal Zenith", "Calm Zone",
                                           "Veil of the Forsaken")),
        ("Atlantis", ["drive:grand reef"], ("Sunken Depths", "Ethereal Abyss", "Poseidon Temple", "Kraken Lair",
                                            "Olympian Fissure", "Bellona's Frenzy of War", "Apollo's Song of Light",
                                            "Poseidon's Storm of Floods", "Zeus' Thunder of Chaos",
                                            "Hades' Underworld of Indefinite")),
        ("Vertigo", ["drive:open sea"], ("Vertigo",)),
        ("Vertigo", ["drive:open sea", "whistle:Vertigo:Vertigo"], ("The Depths", "Crystal Cove")),
        ("Lost Jungle", ["drive:lost jungle"], ("Toxic Grove", "Living Garden", "Nectar Den")),
        ("Desolate Deep", ["drive:desolate deep"], ("Desolate Deep", "Brine Pool", "Crimson Cavern",
                                                    "Luminescent Cavern")),
        ("Cultist Lair", ["drive:terrapin"], ("Cultist Lair", "Passage of Oaths", "Hall of Whispers", "The Sanctum")),
        ("Tidefall", ["drive:tidefall"], ("Collapsed Ruins", "Coral Bastion", "Crowned Ruins", "Sunken Reliquary")),
        ("Others", [], ("Treasure Island",)),
        ("Others", ["drive:castaway cliffs"], ("Above The Clouds",))):
    for _name in _names:
        WHISTLE[_name] = (_tab, re.split("['\u2019]", _name)[0], _from)
# Things that take you somewhere: {way: (what to search for in the inventory, its name, what to press in its menu)}
ITEMS = {"Magical Snow Globe to Merrylight Meadow": ("snow globe", "snow globe", r"merry\s?light"),
         "Conception Conch to your home point": ("conception", "conception conch", "")}
FASTEST = 75                                        # studs per second: faster than this is a boat or a teleport
WALKABLE = 260                                      # studs from the deck that it simply walks


def sign_place(text):
    """(place, metres or None) from a sign out at sea: "1824m \u2022 Tidefall", or only "Mushgrove Swamp".
    The letters stand in front of waves and clouds, so a few of them may be wrong."""
    m = re.match(r"\W*(\d[\d,.]{0,6})\s*m\b\W*(.*)", text)
    far, name = (int(re.sub(r"\D", "", m.group(1))), m.group(2)) if m else (None, text)
    name = re.sub(r"[^a-z]", "", name.lower())
    if len(name) < 6:
        return None
    best = (0, None)
    for place in PLACES:
        if place in NO_SIGN:
            continue
        for full in {place, SIGNS.get(place, place)}:
            best = max(best, (difflib.SequenceMatcher(None, name, full.replace(" ", "")).ratio(), place))
    return (best[1], far) if best[0] >= 0.69 else None


def sign_angle(x, aspect):
    """How many degrees to the right of the middle something is, from where it is on the screen."""
    return math.degrees(math.atan((2 * x - 1) * math.tan(math.radians(35)) * aspect))


def nearest_place(x, z, within=700):
    """The named island by this position, for the signs. None if there is none."""
    far, name = min((math.hypot(x - a, z - b), n) for n, (a, b) in PLACES.items() if n not in NO_SIGN)
    return name if far <= within else None


def walking_pace(seen):
    """Studs per second between two looks while you walked."""
    pace = [math.hypot(b[1] - a[1], b[3] - a[3]) / max(0.05, b[0] - a[0]) for a, b in zip(seen, seen[1:])]
    pace = sorted(v for v in pace if 20 < v < FASTEST) or [32.0]
    return pace[len(pace) // 2]


def last_walk(seen):
    """The part of a recording [(seconds, x, y, z), ...] after the last boat ride or teleport: only that
    has to be walked again. Its last look has to be right. Of the others it keeps as many as somebody
    on foot could have passed one after the other, so a misread one falls out, wherever it is."""
    pace = walking_pace(seen)
    most = min(FASTEST, max(40.0, 1.3 * pace))
    best, came = [1] * len(seen), [None] * len(seen)
    for i, p in enumerate(seen):
        for j in range(max(0, i - 12), i):
            q, dt = seen[j], p[0] - seen[j][0]
            if best[j] + 1 > best[i] and math.hypot(p[1] - q[1], p[3] - q[3]) <= most * dt + 3 \
                    and abs(p[2] - q[2]) <= 120 * dt + 8:
                best[i], came[i] = best[j] + 1, j
    walk, i = [], len(seen) - 1
    while i is not None:
        walk.append(seen[i])
        i = came[i]
    walk.reverse()
    i = 1
    while i < len(walk) - 1:                        # and one look off to the side, just slow enough to pass
        a, p, b = walk[i - 1:i + 2]
        to, on, past = math.dist(p[1:], a[1:]), math.dist(b[1:], p[1:]), math.dist(a[1:], b[1:])
        quick = max(to / max(0.05, p[0] - a[0]), on / max(0.05, b[0] - p[0])) > 1.15 * pace
        if past < 3 and min(to, on) > 8 or to + on - past > 10 and quick:
            del walk[i]
            i = max(1, i - 1)
        else:
            i += 1
    return walk


def thin(seen, leaps=(), slack=2.0):
    """Only the points that matter of a recorded walk: [[x, y, z, 1 if you jumped there], ...].
    `leaps`: when you pressed the space bar. A character is in the air for half a second then."""
    pts, hops, i = [seen[0]], set(), 1
    leaps = sorted(t for t in leaps if seen[0][0] <= t)
    speed = walking_pace(seen)
    while i < len(seen):
        p, was = seen[i], seen[i - 1]
        jumped = next((t for t in leaps if was[0] < t <= p[0]), None)
        if jumped is not None:                      # it left the ground between two looks
            flew, went = speed * (p[0] - jumped), math.hypot(p[1] - was[1], p[3] - was[3])
            share = 1 - min(1.0, flew / went) if went else 0.0     # you may have stood still before it
            pts.append((jumped, was[1] + (p[1] - was[1]) * share, was[2], was[3] + (p[3] - was[3]) * share))
            hops.add(len(pts) - 1)
            while i < len(seen) - 1 and seen[i][0] < jumped + 0.55:
                i += 1                              # leave out the air
            leaps = [t for t in leaps if t > seen[i][0]]
            pts.append(seen[i])
        elif math.dist(p[1:], pts[-1][1:]) > 1.5 or i == len(seen) - 1:
            pts.append(p)
        i += 1
    fixed = sorted({0, len(pts) - 1} | hops | {h + 1 for h in hops if h + 1 < len(pts)})
    keep, todo = set(fixed), list(zip(fixed, fixed[1:]))
    while todo:                                     # Douglas-Peucker: drop what lies on a straight line
        a, b = todo.pop()
        far, k = max(((off_line(pts[j][1:], pts[a][1:], pts[b][1:])[0], j) for j in range(a + 1, b)), default=(0, 0))
        if far > slack:
            keep.add(k)
            todo += [(a, k), (k, b)]
    return [[round(v, 1) for v in pts[j][1:]] + [1 if j in hops else 0] for j in sorted(keep)]


def no_loops(trail):
    """The same walk without the loops where you came back to almost the same place, as when you look for the best spot."""
    out, i = [], 0
    while i < len(trail):
        out.append(trail[i])
        for j in range(len(trail) - 1, i + 1, -1):
            a, b, way = trail[i], trail[j], trail[i:j + 1]
            if math.hypot(a[0] - b[0], a[2] - b[2]) < 9 and all(abs(p[1] - a[1]) < 1.5 for p in way) \
                    and not any(p[3] for p in way[:-1] if len(p) > 3) and trail_length(way) > 2 * math.dist(a[:3], b[:3]):
                i = j - 1
                break
        i += 1
    return out


def lands(pts, i):
    """The recorded points of a run off an edge lie in the air: steeper and steeper down. Which point is
    the landing, when point i is the first of them? i itself if it is no such fall."""
    def slope(k):
        return (pts[k - 1][1] - pts[k][1]) / max(0.5, math.hypot(pts[k][0] - pts[k - 1][0], pts[k][2] - pts[k - 1][2]))
    if i < 1 or i + 1 >= len(pts) or slope(i) < 0.5 or slope(i + 1) < 1.3 * slope(i):
        return i
    k = i + 1
    while k + 1 < len(pts) and slope(k + 1) > 0.5 and math.hypot(pts[k + 1][0] - pts[i - 1][0], pts[k + 1][2] - pts[i - 1][2]) < 45:
        k += 1
    return k if pts[i - 1][1] - pts[k][1] > 12 else i


def off_line(p, a, b):
    """(how far p is from the stretch a-b, how far along it, 0 to 1). For points of any size."""
    d = [v - u for u, v in zip(a, b)]
    size = sum(v * v for v in d)
    t = 0.0 if not size else min(1.0, max(0.0, sum((q - u) * v for q, u, v in zip(p, a, d)) / size))
    return math.dist(p, [u + t * v for u, v in zip(a, d)]), t


def trail_length(trail):
    return sum(math.dist(a[:3], b[:3]) for a, b in zip(trail, trail[1:]))


def admin_left(now=None):
    """Minutes left of the Saturday admin hour, 11 to 12 in New York. 0 at any other time."""
    now = time.time() if now is None else now
    try:
        import datetime
        import zoneinfo
        t = datetime.datetime.fromtimestamp(now, zoneinfo.ZoneInfo("America/New_York"))
        day, hour, minute, second = t.weekday(), t.hour, t.minute, t.second
    except Exception:                               # no list of time zones: this Mac's own clock
        t = time.localtime(now)
        day, hour, minute, second = t.tm_wday, t.tm_hour, t.tm_min, t.tm_sec
    return 60 - minute - second / 60.0 if day == 5 and hour == 11 else 0


def angler_says(words):
    """What the Angler is saying, from the texts on the screen: ("job",), ("want", fish, place), ("have", fish),
    ("wait", seconds), ("where", fish): it isn't in your hand, ("done",), ("gone",), or None."""
    asked = any(re.search(r"\byeah\W|n[o0]t\s?[yv]et", w, re.I) for w in words)     # only "Did you get the ...?" has these
    words = [w for w in words if not re.search(r"here it is|n[o0]t\s?[yv]et|never\s?mind", w, re.I)]     # your answers
    text = re.sub(r"\s+", " ", " ".join(words)).replace("\u2019", "'")
    m = re.search(r"come\s?back\s?i+n\W*(\d+)", text, re.I)
    if m or re.search(r"any\s?new\s?jobs", text, re.I):
        return ("wait", int(m.group(1)) if m else 120)
    if re.search(r"went extinct", text, re.I):
        return ("gone",)
    m = re.search(r"hold out the (.+?) so I can", text, re.I)
    if m:
        return ("where", m.group(1).strip())
    m = re.search(r"\byou to\s*find\s*(?:an?\b\s*)?(.+?)\s+in\s+((?:the\s+)?\w+)", text, re.I)     # tiny words: "Incod you to"
    if m:
        return ("want", m.group(1).strip(), m.group(2).strip())
    # the reader swallows spaces ("anotherjob?"), and up close the end is off the screen ("Why don't you come back la")
    if re.search(r"\b(?:beautiful|good)\s?work\b|look at (?:her|this ol)|think you'?d get it"
                 r"|another\s?jo|ter\s\w{2,3}\s?anot|don'?t\s?you\s?come\s?back", text, re.I):
        return ("done",)
    m = re.search(r"\byou get\s*the ([^?.\[\]]+?)\s*\?", text, re.I)
    if m:
        return ("have", m.group(1).strip())
    m = re.search(r"([^?.\[\]]+)\?", text) if asked else None
    if m:                                           # close up the beginning is off the screen: "e Sweetfish?"
        return ("have", " ".join(m.group(1).split()[-4:]))
    return ("job",) if re.search(r"have a\s?job\s?for you|what'?s the\s?job", text, re.I) else None


def way_to(spot):
    """The steps to a saved spot, as Night.go() takes them. After them it walks the rest. With a
    recorded walk they lead to where that begins."""
    way = spot.get("way") or ""
    if spot.get("cove"):
        return ["cove"]
    if way in ITEMS:
        return ["item:" + way]
    if spot.get("trail"):
        x, y, z = spot["trail"][0][:3]
        if not way and math.dist((x, y, z), MERLIN) < 45:
            return ["mirror"]
        spot = {"x": x, "y": y, "z": z}
    if way in WHISTLE:
        tab, name, before = WHISTLE[way]
        return (["deck"] if before else []) + before + ["whistle:%s:%s" % (tab, name)]
    if math.hypot(spot["x"] - RAILING[0], spot["z"] - RAILING[1]) < WALKABLE and spot["y"] < 330 or way == "walk":
        return ["deck"]
    return ["deck", "drive:%d,%d" % (spot["x"], spot["z"])]


BUMPS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "travel_bumps.json")
NOT_LAND = ("sunstone spot", "grand reef", "desolate deep", "tidefall")
ISLAND_R, BUMP_R, STEP = 450, 200, 100


def load_bumps():
    try:
        with open(BUMPS_PATH) as f:
            return [tuple(b) for b in json.load(f)]
    except (OSError, ValueError):
        return []


def route(start, goal, bumps):
    """Corner points of a cheap way from start to goal that keeps off the known islands and
    the spots where the boat got stuck before (A* on a coarse grid)."""
    circles = [(x, z, ISLAND_R) for n, (x, z) in PLACES.items() if n not in NOT_LAND]
    circles += [(b[0], b[1], BUMP_R) for b in bumps]
    lo = [min(start[i], goal[i]) - 1800 for i in (0, 1)]
    hi = [max(start[i], goal[i]) + 1800 for i in (0, 1)]
    circles = [c for c in circles if lo[0] - c[2] < c[0] < hi[0] + c[2] and lo[1] - c[2] < c[1] < hi[1] + c[2]]
    known = {}

    def cost(cx, cz):
        if (cx, cz) not in known:
            x, z = lo[0] + cx * STEP, lo[1] + cz * STEP
            # Never forbidden, only expensive: a harbor is inside its own island's circle.
            known[cx, cz] = 1 + sum(6 + 14 * (1 - math.hypot(x - a, z - b) / r)
                                    for a, b, r in circles if math.hypot(x - a, z - b) < r)
        return known[cx, cz]

    def cell(p):
        return int(round((p[0] - lo[0]) / STEP)), int(round((p[1] - lo[1]) / STEP))
    a, b = cell(start), cell(goal)
    size = cell(hi)
    best, came, todo = {a: 0.0}, {}, [(0.0, a)]
    while todo:
        _, c = heapq.heappop(todo)
        if c == b:
            break
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                n = (c[0] + dx, c[1] + dz)
                if n == c or not (0 <= n[0] <= size[0] and 0 <= n[1] <= size[1]):
                    continue
                g = best[c] + math.hypot(dx, dz) * cost(*n)
                if g < best.get(n, 1e18):
                    best[n], came[n] = g, c
                    heapq.heappush(todo, (g + math.hypot(n[0] - b[0], n[1] - b[1]), n))
    cells = [b]
    while cells[-1] != a and cells[-1] in came:
        cells.append(came[cells[-1]])
    cells.reverse()

    def line(p, q):                                 # cost of sailing straight from p to q
        k = max(1, int(math.hypot(q[0] - p[0], q[1] - p[1]) * 2))
        pts = [cost(int(round(p[0] + (q[0] - p[0]) * i / k)), int(round(p[1] + (q[1] - p[1]) * i / k)))
               for i in range(1, k + 1)]
        return sum(pts) / len(pts) * math.hypot(q[0] - p[0], q[1] - p[1])
    out, i = [], 0
    while i < len(cells) - 1:
        j = len(cells) - 1
        while j > i + 1 and line(cells[i], cells[j]) > (best[cells[j]] - best[cells[i]]) * 1.02:
            j -= 1
        out.append((lo[0] + cells[j][0] * STEP, lo[1] + cells[j][1] * STEP))
        i = j
    return out[:-1] + [tuple(goal)]


def around(start, goal):
    """Corner points to another side of the place the boat is right in front of: a quarter of the
    way around it. Always the same way around, so that the next try is a new side again."""
    far = max(330.0, min(460.0, math.hypot(start[0] - goal[0], start[1] - goal[1]) + 70))
    at = math.atan2(start[1] - goal[1], start[0] - goal[0])
    return [(goal[0] + far * math.cos(at + a), goal[1] + far * math.sin(at + a))
            for a in (0.0, math.pi / 6, math.pi / 3, math.pi / 2)] + [tuple(goal)]


def time_left(text):
    """Seconds from the timer under a buff icon, or None if it isn't clear. The colons are often
    read as digits or dashes: 6:37222 is 6:37:22, and 4326:52 is 4:26:52."""
    t = re.sub(r"\s", "", text).upper().replace("S", "5").replace("O", "0")
    m = (re.match(r"(\d)[:;.,\-=](\d\d)", t) or re.fullmatch(r"(\d)\d(\d\d)[:;.,\-=]\d\d", t)
         or re.fullmatch(r"(\d)\d(\d\d)\d\d\d", t))
    if m and int(m.group(2)) < 60 and len(re.sub(r"\D", "", t)) >= 5:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60
    m = re.fullmatch(r"(\d\d)[:;.,\-=](\d\d)", t)
    return int(m.group(1)) * 60 + int(m.group(2)) if m and int(m.group(1)) < 60 else None


def buffs_in(words):
    """{"luck": [seconds, ...], "lure": [...]} from the words around the buff icons; an icon
    whose timer can't be read counts as None. The result is None if no icons are to be seen."""
    if not any(re.search(r"invite|[il1|]v\b|season|insight|" + BUFF_NAMES["luck"], t, re.I) for t, _, _ in words):
        return None
    out = {}
    for name, pattern in BUFF_NAMES.items():
        out[name] = [next((time_left(t) for t, tx, ty in words
                           if abs(tx - x) < 0.02 and 0.03 < ty - y < 0.07 and re.search(r"\d\D?\d", t)), None)
                     for label, x, y in words if re.search(pattern, label, re.I)]
    return out


def names_boost(name):
    """The boost's name in an offer. Its end is often read together with the next line, which is
    drawn over it while it fades: "Temporary Lure Bodstould use 5,000CS."."""
    word = BOOST_WORDS[name]
    return r"temp\w*\W*%s|%s\W*b[o0]" % (word, word)


def is_offer(text, name):
    """Is this Merlin's offer for the boost `name`? True, False (another offer) or None (no offer)."""
    if not re.search(r"\bdeal\b", text, re.I):
        return None
    if re.search(r"mirror|relic|staff|\bxp\b", text, re.I):
        return False
    if re.search(names_boost("lure" if name == "luck" else "luck"), text, re.I):
        return False
    if re.search(names_boost(name), text, re.I) and re.search(r"(?<![\d.,])5[.,]?000", text):
        return True
    return None                                     # his words are still appearing


def offered(words):
    """The words of an offer that is still appearing: nothing while his list is on the screen,
    whose lines have a number or brackets and name every boost."""
    text = " ".join(words)
    if re.search(r"never\s?mind|see your sh|thinking", text, re.I) and not re.search(r"\bdeal\b", text, re.I):
        return ""
    if len(re.findall(r"[li1|]u(?:ck|re)\W*b[o0]|\bxp\b", text, re.I)) > 1:
        return ""
    return " ".join(w for w in words if not re.match(r"\W*\d\s*\.|\W*[\[\"]", w))


def beside(words, name):
    """Where the line of the boost `name` is in Merlin's list, going by its neighbours, or None.
    His question can be drawn right over the first line. offer() still checks what opened."""
    at = {}
    for key, line in dict(BOOST_WORDS, xp=r"\bxp").items():
        for t, x, y in words:
            if re.search(line + r"\W*b[o0]{2}", t, re.I):
                at[key] = (x, y)
    if name == "luck" and "lure" in at and "xp" in at:
        x, y, step = at["lure"][0], 2 * at["lure"][1] - at["xp"][1], at["xp"][1] - at["lure"][1]
    elif name == "lure" and "luck" in at and "xp" in at:
        x, y, step = at["xp"][0], (at["luck"][1] + at["xp"][1]) / 2, (at["xp"][1] - at["luck"][1]) / 2
    else:
        return None
    return (name, x, y) if 0.02 < step < 0.13 else None


def parse_gps(text):
    """(x, y, z) from the GPS line, or None. The line reads "XYZ: -920.3, 129.9, -1360.0 | 0 s/s"."""
    t = re.sub(r"[\u2013\u2014\u2212~=_]+(?=\s?\d)", "-", text).replace("O", "0")
    t = re.sub(r"(\d)-(\d)(?!\d)", r"\1.\2", t)                 # 1096-4 is 1096.4
    t = re.sub(r"[|/Il1]?\s*\d+\.\d\s*[sS5]\s*/+\s*[sS5]", " ", t)      # the speed
    t = re.sub(r"[|/]\s*\d+\.\d", " ", t)
    n = [float(v.replace(" ", "")) for v in re.findall(r"-?\s?\d{1,6}\.\s?\d(?!\d)", t)
         if not re.match(r"0\d", v.strip())]
    if len(n) == 4 and n[1] == n[3]:                # a piece of the line read twice
        n = n[:3]
    elif len(n) == 4 and n[0] == n[2]:
        n = n[1:]
    return tuple(n) if len(n) == 3 and -3000 < n[1] < 3000 else None


# letters the reader sees in small digits (the \u04.. ones are Cyrillic)
LOOKS_LIKE = str.maketrans({
    "O": "0", "o": "0", "\u041e": "0", "\u043e": "0", "D": "0", "d": "0", "Q": "0", "\u0417": "3",
    "\u0437": "3", "\u0412": "8", "\u0432": "8", "B": "8", "\u0411": "6", "\u0431": "6", "S": "5", "s":
    "5", "I": "1", "l": "1", "|": " ", "/": " ", "\u0442": "1", "\u0422": "7", "\u041b": "7", "\u042b":
    "3", "\u044b": "3", "\u0439": "3", "\u044c": "6", "\u042c": "6", ":": ".", "\xf7": ".", "%": "7",
    "$": "9", "\u0433": "1", "L": "1", "E": "6", "\u0415": "6", "\u2014": "-", "\u2013": "-", "\u2212":
    "-", "~": "-"})
ALIKE = {frozenset(p) for p in "59 08 38 17 56 68 25 27 09 06 35 89 69 58 49".split()}


@functools.lru_cache(maxsize=20000)
def differ(a, b):
    """How unlike two rows of digits are. Digits that look alike in small print count half."""
    row = [0.9 * j for j in range(len(b) + 1)]
    for i, x in enumerate(a, 1):
        new = [0.9 * i]
        for j, y in enumerate(b, 1):
            swap = 0 if x == y else 0.5 if frozenset((x, y)) in ALIKE else 1
            new.append(min(row[j - 1] + swap, row[j] + 0.9, new[j - 1] + 0.9))
        row = new
    return row[-1]


def numbers(text):
    """The whole parts of all numbers in a GPS line, as digits without a sign."""
    text = re.sub(r"press.*", "", text, flags=re.I).translate(LOOKS_LIKE)
    text = re.sub(r"(\d)\s*\.\s*(\d)(?!\d)", r"\1.\2", text)
    out = []
    for t in re.findall(r"\d[\d.\-]*", text):
        whole = re.sub(r"[.\-]+\d?$", "", t) if re.search(r"[.\-]\d?$", t) else t
        whole = re.sub(r"\D", "", whole)
        if 2 <= len(whole) <= 6:
            out.append(whole)
    return out


def best_position(texts, last, box=None, low=110, high=265):
    """(x, y, z) that fits several unsure readings of the GPS line best, near `last`. A single
    reading of small print has wrong digits, but not the same ones each time. None if unsure."""
    box = box or (last[0] - 40, last[0] + 40, last[2] - 40, last[2] + 40)
    spans = [range(int(box[0]), int(box[1]) + 1), range(int(low), int(high) + 1), range(int(box[2]), int(box[3]) + 1)]
    MISS, sums, seen = 1.6, [dict.fromkeys(s, 0.0) for s in spans], [0, 0, 0]
    for text in texts:
        found = numbers(text)
        if not found:
            continue
        costs = [[{v: min(differ(w, str(abs(v))), differ(w[1:], str(abs(v))) + (0.2 if v < 0 else 0.9)) for v in s}
                  for w in found] for s in spans]
        least = [[min(c.values()) for c in cs] for cs in costs]
        best = (9e9, None)
        idx = [None] + list(range(len(found)))
        for a in idx:                               # which number is which: they keep their order
            for b in idx:
                for c in idx:
                    order = [i for i in (a, b, c) if i is not None]
                    if order != sorted(set(order)):
                        continue
                    total = sum(MISS if i is None else least[k][i] for k, i in enumerate((a, b, c)))
                    if total < best[0]:
                        best = (total, (a, b, c))
        for k, i in enumerate(best[1]):
            if i is not None and least[k][i] < 1.3:
                seen[k] += 1
                for v in spans[k]:
                    sums[k][v] += min(costs[k][i][v], MISS)
    if seen[0] < 2 or seen[2] < 2:
        return None
    out = []
    for k, s in enumerate(sums):
        if not seen[k]:
            out.append(last[k])
            continue
        span = spans[k]
        mid, reach = (span[0] + span[-1]) / 2.0, max(1.0, (span[-1] - span[0]) / 2.0)
        v = min(s, key=lambda v: s[v] / seen[k] + (0.25 * abs(v - mid) / reach if k != 1 else 0))
        if s[v] / seen[k] > (0.75 if k != 1 else 0.95):
            return None
        out.append(float(v))
    return tuple(out)


def bearing(dx, dz):
    """Degrees clockwise from north (north is -Z), so D raises it and A lowers it."""
    return math.degrees(math.atan2(dx, -dz)) % 360


def turn_error(want, have):
    """Shortest turn in degrees: positive means turn right."""
    return (want - have + 180) % 360 - 180


# --------------------------------------------------------------------------- the GPS, dot by dot

# The GPS line on an ordinary (non-Retina) screen. Its characters are only 5 dots high there, too
# small for the Mac's text reader, but always drawn the same way: 4 dots apart, in the middle of the
# game. So this compares the dots with those of each character, learned from the MacBook Air.
DOT_WIDE, DOT_HIGH, DOT_STEP = 5, 7, 4      # dots compared per character; from one to the next
DOT_ROW = 565                               # the first of them, in a game 1000 x 665 points big
# Each dot, row by row, as two times two hex digits: how bright it is on black, and how much of
# the brightness behind it (in hundredths) shows through. White numbers with a dark edge can be
# read on white sand, too, that way.
DOT_CHARS = {
    ",": ("20231b2b1f3520361f386316202a1d361d361e35600d21231e331f3320324c111e1e1f30"
          "1d31203240161b1c2b2a17261f2f301a291980132b1f1f311b21321a7b15271e2131"),
    "-": ("223b1d3e1e3c1d3b1c36213b1b39193a1a371a311f351c292522251e212025362f2f8116"
          "89105d1c23331a2c2821251e231d233a1c3a1c3b1b391d39223b213d1f3e1e3d1d38"),
    ".": ("1f241b2f1e3a1e3b1d37621a23281d391f381f315b161f271d371e371e2d4f141c1f2032"
          "1d301c264e131e1f3e2624241f222d222625771946232528172718262a2b1c28182c"),
    "0": ("1f1c1823271f2b1c221b35112a1b820e8f09651236094b0e81096a087f08310b670c9306"
          "8d077c0a320c6a0c75087c045d0b28185415910b860c37171d211e1e281a27191a1a"),
    "1": ("20291c2d1e262a251b21242425265d1587102a192b19281e60109c09290f4216201e4312"
          "830c231223201c2353166d132216222e232d5e1c591d232220331931232f202b182a"),
    "2": ("1f221b20271b291c1f1c34243c19830c930b57163b1e4212540d6f0c660c292422134612"
          "7e0a3d132817450f8709520e260e37178c0ba509870d4419161f271b251627181c1c"),
    "3": ("1e261627232527211f23422232208111910d66184e1730144d0e670c760d3b1a2b1b5d0f"
          "9c09511334154413420d7a0a540f3221621b8f0c8610371c1a222021261d24211824"),
    "4": ("1b30183117282a222221551c1c252e1c850e65135117271e680d9f08570e4d114f117d06"
          "9905420c411b850e9f07b8045c0c271e251c3e11880c2f15152c1b3019242f281821"),
    "5": ("290a1f0931072e072f08590a37049d03aa037d04650a5103a4029d024b06461530043e03"
          "71035e053a115b064e047a055a0646006204900389033808220926092f092d09230a"),
    "6": ("1542133720292929163123311d28601a7819372c2e214a19890d611029172a1d74118b0a"
          "8b0b541734167410610b740a531622285123900e84103521122e152a21221f251229"),
    "7": ("23191c1d261721142b194d0e4f1a8a0c9f09900a53022314300d74075a0d4f021d183f15"
          "7d0c2e193c092917780f4f131f19311c43177711291c192618211e20272218221e29"),
    "8": ("1c2b1724241f281c1b23391e2d1c870f930a5e193f1743118d077407700d51074e10a706"
          "a6064a173614770c6a0882094d142b1d6619930c890f371f18281d24261d22201529"),
    "9": ("1839162a212327211b2530263c2287118c0e4c1e3f155e11790971086d0e4126491c9309"
          "a6076f0d2b1820164a109609481029333f288212651a23211c351d282e261e261a26"),
    ":": ("2c1e12271c361f3a1d39a10c33202027262e192a5e11221f4923811a2b2d281e10262723"
          "39231d2620181d203b232b23202b57222d2b761e4e2325341f241b242e2a1d2b212e"),
    "X": ("1c381e2c2e2c17202d2927383f238f125214960e1b343119a9099a09640f1f302719960a"
          "ab0630121f2a5617aa07af0a3c13352d8a1658158212541a1e2b302c1f2124282328"),
    "Y": ("2e271c20272a191f2b25970e620f85153d148b13640f320fa608740b740d30121e139a0a"
          "9d0a35183c131d16800f69102215541a301f7d184e1e312024281a242a2d1e291324"),
    "Z": ("2b251f1c281c25182c1f8b136516930dae0aa20c740d29103d0f8b0a5e11351823176512"
          "6c11291e2215570f900a470f2018311f9b0eaf0a910d57221323281f2c16241c1f24"),
    "|": ("1c3e193e16362a3717351641173c292b5528212b193d19362e245e2120261a3c1a304022"
          "4b221a2d163d1b2b571e36241534163c1d26681b26251739193e232c5f25202d163f"),
}


def dot_flat(v):
    """The same dots without the background's brightness and contrast."""
    m = sum(v) / float(len(v))
    v = [a - m for a in v]
    size = math.sqrt(sum(a * a for a in v))
    return [a / size for a in v] if size > 1e-6 else [0.0] * len(v)


def dot_fit(v, w):
    """1 for the same dots, 0 or less for others."""
    return 1 - sum(n * (a - b) * (a - b) for n, a, b in zip(DOT_COUNTS, v, w)) / 2.0


# how much each dot counts: those between two characters say little
DOT_COUNTS = [0.4, 0.7, 0.9, 0.9, 0.8,
              0.2, 1.0, 1.2, 0.9, 1.2,
              0.2, 1.6, 1.3, 1.0, 1.5,
              0.2, 1.4, 1.5, 1.1, 1.4,
              0.4, 1.5, 1.4, 1.3, 1.2,
              0.7, 1.1, 1.9, 1.5, 0.9,
              0.5, 0.8, 1.0, 0.8, 0.7]
DOT_LEVEL = 16                              # steps of brightness behind it


def dot_shapes():
    """[{character: dots}, ...], one for each brightness behind it."""
    pairs = {c: [(int(s[i:i + 2], 16), int(s[i + 2:i + 4], 16) / 100.0) for i in range(0, len(s), 4)]
             for c, s in DOT_CHARS.items()}
    return [{c: dot_flat([a + m * b for a, m in p]) for c, p in pairs.items()} for b in range(0, 257, DOT_LEVEL)]


DOT_SHAPES = dot_shapes()


def dot_cell(rows, x, y):
    """The dots of the character at x, y, and the shapes to compare them with."""
    behind = sorted(rows[r][x + c] for r in (y - 3, y - 2, y - 1, y + 8) for c in range(DOT_WIDE))[4:-4]
    v = dot_flat([rows[y + r][x + c] for r in range(DOT_HIGH) for c in range(DOT_WIDE)])
    return v, DOT_SHAPES[int(sum(behind) / len(behind) / DOT_LEVEL + 0.5)]


def dot_rows(img):
    """rows[y][x] of a picture's brightness, or None."""
    if img is None:
        return None
    w, h, line = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img), Quartz.CGImageGetBytesPerRow(img)
    b = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(img))      # blue, green, red, nothing
    b = bytes(b) if b is not None else b""
    if len(b) < line * h or Quartz.CGImageGetBitsPerPixel(img) != 32:
        return None
    return [[(b[k] + 6 * b[k + 1] + 3 * b[k + 2]) / 10.0 for k in range(y * line, y * line + 4 * w, 4)] for y in range(h)]


# The compass at the top, dot by dot, on an ordinary screen: the Mac's text reader misses most of it
# when the background is bright. Each dot as in DOT_CHARS; 23 wide and 11 high around a label's middle.
COMPASS_ROWS = 5, 6, 4                      # the labels' first row, give or take one, in a game 1000 x 665 points big
COMPASS_CHARS = {
    "N": (
        "02620261016302620162026301630062016201620361025f02610062026101600064006401630163016401630163"
        "0162026301630262026202610161025c035a13460f4f055a025c035c134708540060006302610062006301630163"
        "026201630163016302620161035f055a1a4e542e5526204809572148492f2f3e095d026401640163006501650164"
        "026102620263026202620261035f08562747762077153634144c33405e283c36095e016601650262016400640163"
        "026102620262036203610360035d0d54364171237619472925413a3d5d28333e0562026500660064006500650065"
        "036003610262026103610360055b134f4637602b6326562238364338552f29490363006702650067006500650066"
        "035f0360026103610361045f075920485929522b49325e245426582b4a311f500466006902690068006600680068"
        "055d045f036104600360055e0a562c4060233e2f2a3f5a2c69246126403617570368016900680066006600680168"
        "045e0161016201610260055c0c53353c5f2332361a4c4c327e1e741c363a0c5d0369016900670065006500660068"
        "025f02600160035f035e045b1050433556292c3e134f3c3a79266e222e4407620369036800670065006500660067"
        "15581459135a145a155811581c51443b4e322a47165734445d355c2d2b4b0e600a670c640d600864086507690769"),
    "NW": (
        "00640162035e035f035f015f026001610061075b035d006102610060015f045f026000610060065d045f00630164"
        "0063025f06540f52204a14510756015a0b5317480c4e07530e52065506560c53184d08540a530e51135000600062"
        "0261085a174a354169296d2624460d512e4061264235373c6d23353e104f314371244a341d4830405c2e3c42085f"
        "03600958194b3e4197159911333f164c41387c1c47334836841a3c3c1e4b622f9a13562f2a4450326a2a26500162"
        "055e0c561d4c4b3b911a8d1746351e484d3372213b3a493487173f382d4479249016533034435933453f115b0064"
        "055d0c55234b57347b217f1c6e22363e5531612b2e40483582184f2f48377b218419592c3e3e622f304b00640064"
        "085b115231445c2e5f2b652675205a2e6c275a2f24474937811b592d662a68297620642955345a33235100640064"
        "0458124e3e3e72214a333142652e8023881d4639194c403d831e7c1e6329413d63307c23821e3c43066101630264"
        "0656154c4939741f40371d4a4d3c951b9e14423b1b4c433f921a991149352f4362328d1d7e22284e006300640164"
        "09561d4b433d66283a3b1b4c444189218c1e3d3e174f4540931b921437402e466730862265311a57006301630562"
        "0e5718523e4354352b4810562c4d5c375b362a4c18533d46762c682d254c1b54523d712d4544086200640662115c"),
    "W": (
        "0064026300640262006300640063026200630064006100620060015f065e006300620060035e0262046000630461"
        "006401630063016300640064036107600560006100600a59194a035c015e055a134f035b0559016001620460065c"
        "0064006400630263006500640e5a4438413c145a14545728731c1a560065492e76141a550064095a085a00630262"
        "00640164006400650065006516575e28632b22532e45761fa2052a560c6277106320115e045f0d57095a01640164"
        "01640064016400640064016313575d2e5b332e49463a7e19960a2d5328518b013a42016501620062055f04610066"
        "02640164006400640064036014555e2d61303b435e2e6c24851241445d2a6e1f1c58006400640061026105600165"
        "02640064006400640064055f1454622a692d53375c3165258d094b3f751f453b07610a5a00640062006504620064"
        "03640165006600660064065e1c52711d7f1f71273f3b48349609742a75222251035b00640066006501670b580064"
        "0265016500660066006202611b537f0f9113712921503447a6009f0c4c400d5c0852006300680068075f0b590065"
        "01650165006600660166016318548407950b503713583f41a3059f0e2d57006409500755006600640263085c0064"
        "0467026902690569026803661f525f2765232e4f06661f5b93127329136003690064006403690469026804690369"),
    "SW": (
        "0164006401640064006402630263006300600060005f006000620160005f00620162006200610160036101620160"
        "0163026201630064026304600161085a184d25442542154c0951124b17470b51065710501748114c0a550d521447"
        "016402620263026402620261075d3642692b8c1e8c1e54322e3c512c5e2b29431a494b34682a3a3d174b3d3a5630"
        "0164006302630362016301601f4d672a71274a334b33483541336e1e7126333e323d78228b21493925435d2c612f"
        "01650164016201630063045d244c71266a2a1f440b4f0a51214368246e283739493281207c234935403664294e36"
        "0263036202630163026201601a4f602c7d25573124440a51135162296f2946325c2c77256a2951315a2c612c3241"
        "00650064036301640163006400611f4c5e2d8b1b72283240204561296f2a5f2a602b5e2d6728632a6b2657312048"
        "00650065006400630163035f025c0359184b53328320613034385f2978256f2656314930652779236e283e3c1154"
        "0065006500630062005f0f521b48134b00571f477223692c353961288e1e6b2c3d383b356c27911d682d26460b59"
        "0065006500650162065c333f5e2c5b2d4035592a7e1f55332a3b6f239c1b672f2641313e7624931d54371651075c"
        "0165026502640065016118514d377f26951f8c215f3226471c4a51367e2a4b3d154f264a6a2f762b35471157095e"),
    "S": (
        "0260026002600260026002600261016303600260025f036001620061005e005c005f00610262046001620161035f"
        "016101610260026002610260026001610260036002620260065b11542147274421460d54045d0360036101610063"
        "026002600260026002600260035f035e045d03600062035e1a52543381259217761e3c3911510062026301640163"
        "02600261026002600260035f025f01610361026101620e59433e79225e2c41374e32463311530260006400650261"
        "01610161016101600160025f035e026000620360026010594b387a2137440b5207580e53055c006300640162045c"
        "026002600260035f02600261035f035d01610360045d0c5737457b26742434401050015e006201640164065b045b"
        "026001610260025f0161025f035f0260036100640161026209613c47732a8321542f1b4b0460006500640163035c"
        "02600260035e025f025f025f026101620260025f045d005d005c07582c44662e7e2335420d56006800660062035b"
        "01600160025f025e025f025f035e035b045c025f0a55184a19480d521053483c7d27403a0c580067006700640064"
        "0160015f025e025e035d035c025d0160035d035c174e4f3065264d343e405e347425323f0a590065006700640061"
        "0569056905690569056804690667046807640c5f105e364c68379420951f7b2b4a3b205008670669056904690469"),
    "SE": (
        "0162036102620063006300640163006300630061005d005d015f045d005e045e045f0060005e006000600061045f"
        "016302620163006200610162055f055b045a13502049234722431d411b41353039312d3e1b520e5b065e005f035d"
        "0261035f0360006200620361045f055a26405e23821e8c24613a106713625a3b742578155d3030492b480d580559"
        "00640360016300630260075c095519485422831459373e4251343c363439641e691a44321a55225016540a580a54"
        "0162045f006400620160075a065a2243512c77252e530d541a4d164545317015353c045d00560056005b025c0954"
        "0261055d02610062006208580f510f4f432c7a1e5e3d2f511d4b0e4c5d229b0072172d44095c005e005d005d0754"
        "03610a5608590659065a0a5403580854144b4d2a8118842454320e68752a920d850b60261a551f4f0d570c560b52"
        "045e065c065b055a09520f490a4e015701590e4e3e2e76149108432b6a1b452c174b08590f57085a0b580e550d51"
        "06590c500c4e09530b500f4918411c401b42144b1744561d900453236d183839035d005e025e055d085a075a0954"
        "01610062055b09520a520f4c3a1f5d1864244936433472197b13611f90046f163a38224a19500c5708580a560b50"
        "055d065a0b5208560a54114e1e3e4823741a85228e2370384923404d981282183c3b204e3c3a1b500c5610530f4e"),
    "E": (
        "0d59065e055f045f045f0363046200610460036007550057085913500e550c571353105602620062006500650065"
        "0660065e0c57065d055f075e075e006300600856005b03561c4c412e462b4e2554183a2e21480165006400610062"
        "0760065f046004600460065e0d590f55095e03690069066921693b695842664064276410343828411057085c0262"
        "066003620460045f055f065e0d5812571358046900690669354f7a127c00571d452b23460a601355165211550d59"
        "066103620460045f04600560075e085c0461005f0057055f5323800058221b4f0061005d005c0060006400660063"
        "056203630460055f055f04600362035e0162005e005a165555409c0081004636204b0063005f0061006000610060"
        "075f03620460055e065e0460065f0e560b5c0068046924697436a41c9a207935593a363a1c4e14540c5f06600065"
        "0a5b0460055f0c580c59055f1f4222481153005e03673554860678001951075d0c550560095f1455165308620067"
        "075b065e0063075d085c006403620a59015d0053065b424287006b0a0e59025f006000600063006600650062005e"
        "0d560a59055e0c590d580d590f58085a035c005a086553389f008e006c003b3c2849195106620066006400640062"
        "1955204b214a1f4c204d224b24462c432447175415694067a3058633950073174d443e3c2b431b54185717591b55"),
    "NE": (
        "055d0c57075b0260055c045f026201620260035f035f035e045d065b025e005e005f035e0161006201630162045c"
        "055f065d095a0b560956035d14570a5a06560a520b520a53075405570b531d4a1e4a1c4c1651025f00620360045e"
        "085b075c0a580d5307581c506d306233174d0f4f2f406b262e4319505e2f9e10a50b9e0f861f463f0a5d0260065c"
        "085b03600c57164c0c582c4a9e19991b2846134e4037981233402248811a8b1547362f44244f0d5c0261045e085a"
        "095a065d0c55154b1a49483d98199a173f3b174a512e8e152745234486145e2908560059005a005e0360045e065c"
        "0d550c560959105023436130811f801f602e26455c2b7a2019502749991069262944145500630063055f055e065c"
        "154c134f0859075a284473256b27592f7528463a73255a3314583a49c207bf03a20e7d242c4f0462075e075d075c"
        "11510c560a5814502f40891848362a467927782197123e3d1551652893103a3a1550096003650364065f055e065c"
        "134f085a0d5618493f348a1b324214515533a10ab2042e42184e6f256e2512520059005c0061006501630361065d"
        "144e0f521e421c47522c8124204e0b57373da804b30326481f4d8e1b80233e42275015600069006403610360055d"
        "18500b5b174d2942611f6630214f0f582e448517841b1f502750991eb114a517991c7931205d066210570e570e56"),
}


def compass_shapes():
    """{label: ([(row, column, own brightness, share of what is behind), ...] all dots that count, and those that tell most)}"""
    out = {}
    for k, s in COMPASS_CHARS.items():
        dots = [(i // 4 // 23, i // 4 % 23 - 11, int(s[i:i + 2], 16), int(s[i + 2:i + 4], 16) / 100.0)
                for i in range(0, len(s), 4)]
        dots.sort(key=lambda d: -abs(d[2] + (d[3] - 1) * 50) - abs(d[2] + (d[3] - 1) * 200))
        out[k] = dots[:160], dots[:50]
    return out


COMPASS_SHAPES = compass_shapes()
VIEWS = 0, 1.2, 0.6                         # how long to zoom out from first person, in seconds


def compass_place(angle):
    """Points from the middle to a label so many degrees away from the heading, or None if it is out
    of sight. The compass is drawn like a drum: towards its ends the labels move closer together."""
    x = 93.5 * math.sin(math.radians(1.187 * angle)) if abs(angle) < 57 else 99.0
    return int(round(x)) if abs(x) <= 86 else None


def compass_angle(x):
    """The other way round: how many degrees away from the heading a label is, x points from the middle."""
    return math.degrees(math.asin(max(-1.0, min(1.0, x / 93.5)))) / 1.187


def compass_fit(rows, behind, top, middle, label, few, places):
    """{place: how much better this label there explains the dots than the bare background does}"""
    total = dict.fromkeys(places, 0.0)
    for r, c, own, share in COMPASS_SHAPES[label][few]:
        line, loss = rows[top + r], 1.0 - share
        for x in places:
            at = x + c
            if -87 < at < 87 and (r < 6 or not -6 < at < 6):    # else hidden there, or under the pointer
                bare = line[middle + at] - behind[middle + at]
                off = bare - own + loss * behind[middle + at]
                bare *= bare
                off *= off
                total[x] += (bare if bare < 2025.0 else 2025.0) - (off if off < 2025.0 else 2025.0)
    return total


def compass_labels(heading):
    """[(label, its place)] in sight at a heading."""
    seen = ((k, compass_place(turn_error(deg, heading))) for k, deg in COMPASS.items())
    return [(k, x) for k, x in seen if x is not None]


COMPASS_VIEWS = [(h / 2.0, compass_labels(h / 2.0)) for h in range(720)]


def read_compass(rows, middle, tops, least=10, ahead=10):
    """rows[y][x]: brightness of the strip with the compass; middle: the game's middle in it; tops:
    rows where the labels may begin. Returns (heading, fit, lead over the next best, row) or None."""
    best = None
    for top in tops:
        near = [sum(c) / 3.0 for c in zip(*rows[top - 2:top + 1])]      # what is behind: the rows just above
        behind = [sum(near[max(0, i - 1):i + 2]) / len(near[max(0, i - 1):i + 2]) for i in range(len(near))]
        every = range(-86, 87)
        fits = {k: compass_fit(rows, behind, top, middle, k, 1, every) for k in COMPASS}
        picks = []
        for f, h in sorted(((sum(fits[k][x] for k, x in seen), h) for h, seen in COMPASS_VIEWS), reverse=True):
            if all(abs(turn_error(h, p)) > 10 for p in picks):
                picks.append(h)
                if len(picks) == 6:
                    break
        fine = []
        for p in picks:
            views = [COMPASS_VIEWS[int(2 * p + d) % 720] for d in range(-6, 7)]
            fits = {}
            for k in COMPASS:
                places = sorted(set(x for _, seen in views for label, x in seen if label == k))
                if places:
                    fits[k] = compass_fit(rows, behind, top, middle, k, 0, places)
            fine.append(max((sum(fits[k][x] for k, x in seen) / 2025.0, h) for h, seen in views))
        fine.sort(reverse=True)
        if not best or fine[0][0] > best[1]:
            best = fine[0][1], fine[0][0], fine[0][0] - fine[1][0], top
    return best if best and best[1] > least and best[2] > ahead else None


def dot_layouts(sy="", xs=(1, 2, 3, 4), ys=(2, 3), zs=(1, 2, 3, 4)):
    """{length: [layout, ...]} of all lines there can be, d for a digit. sy: the height's minus sign."""
    out = {}
    for sx in ("-", ""):
        for nx in xs:
            for ny in ys:
                for sz in ("-", ""):
                    for nz in zs:
                        s = sx + "d" * nx + ".d, " + sy + "d" * ny + ".d, " + sz + "d" * nz + ".d | dd.d"
                        out.setdefault(len(s), []).append(s)
    return out


DOT_LAYOUTS = dot_layouts()
DEEP_LAYOUTS = dot_layouts("-")             # below sea level: The Depths is at -700
BOTH_LAYOUTS = {n: DOT_LAYOUTS.get(n, []) + DEEP_LAYOUTS.get(n, []) for n in sorted({*DOT_LAYOUTS, *DEEP_LAYOUTS})}
# The islands of an event are far out, at five digits (Merrylight Meadow: 14562, -23, -11647).
FAR_OUT = 9000
FAR_LAYOUTS = {}
for _sy in ("", "-"):
    for _n, _all in dot_layouts(_sy, (4, 5), (1, 2, 3), (4, 5)).items():
        FAR_LAYOUTS.setdefault(_n, []).extend(s for s in _all if "ddddd" in s)
ALL_LAYOUTS = {n: BOTH_LAYOUTS.get(n, []) + FAR_LAYOUTS.get(n, []) for n in sorted({*BOTH_LAYOUTS, *FAR_LAYOUTS})}


def read_dots(rows, middle, top=3, at=None, layouts=DOT_LAYOUTS):
    """rows: brightness of the dots, rows[y][x], with the numbers' first row at `top`, give or take
    3; middle: the game's middle in them; at: where it was last time, looked at first. Returns
    ((x, y, z), how well it fits, least lead of a digit that matters over the next best one,
    where), or None if there is no such line."""
    if at:
        got = read_dots_at(rows, middle, [at[0]], [at[1]], layouts)
        if got and got[1] > 0.6 and got[2] > 0.02:
            return got
    return read_dots_at(rows, middle, range(max(3, top - 3), min(len(rows) - 9, top + 3) + 1), (-1, 0, 1), layouts)


def read_dots_at(rows, middle, ys, dxs, layouts=DOT_LAYOUTS):
    found = []
    for y in ys:
        for n in layouts:
            for dx in dxs:
                x = middle - 2 * n + 11 + dx
                if x < 25 or x + DOT_STEP * n + 1 > len(rows[0]):
                    continue
                near = 0.0
                for i, c in enumerate("XYZ:"):
                    v, shapes = dot_cell(rows, x - 24 + DOT_STEP * i, y)
                    near += dot_fit(v, shapes[c]) / 4
                found.append((near, y, x, n, dx))
    best = (0, None, 0, None)
    for near, y, x, n, dx in sorted(found, reverse=True)[:3]:
        if near < 0.45:
            break
        fits = []
        for i in range(n):
            v, shapes = dot_cell(rows, x + DOT_STEP * i, y)
            fits.append({c: dot_fit(v, s) for c, s in shapes.items()})
        for s in layouts[n]:
            total, count, text, lead = 0.0, 0, "", 9.0
            for i, c in enumerate(s[:-7]):          # without the speed at the end
                if c == " ":
                    text += c
                    continue
                if c == "d":
                    two = sorted(((fits[i][d], d) for d in "0123456789"), reverse=True)[:2]
                    value, d = two[0]
                    text += d
                    if s[i - 1] != "." or i == 0:   # tenths don't matter
                        lead = min(lead, two[0][0] - two[1][0])
                else:
                    value = fits[i][c]
                    text += c
                total += value
                count += 1
            if total / count > best[0]:
                best = (total / count, text, lead, (y, dx))
    if not best[1]:
        return None
    return tuple(float(p) for p in best[1].split(", ")), best[0], best[2], best[3]


def typed_right(name, text):
    """What the search box says, against what was typed: 2 = the same, 1 = maybe (letters misread, as in
    "onchant rolic", or the end can't be seen), 0 = no."""
    want, got = (re.sub(r"\W", "", t.lower()) for t in (name, text))
    if want and want in got:
        return 2
    n = len(want)
    near = any(sum(a != b for a, b in zip(want, got[i:i + n])) <= n // 6 for i in range(len(got) - n + 1))
    return 1 if near or n > 9 and want[:9] in got else 0


CAUGHT_LINE = (0.33, 0.715, 0.5, 0.085)              # "You just caught a Red Tang at 0.4kg! (1/8)"


def caught_line(texts):
    return any(re.search(r"cau[a-z]{1,3}t|just\s*ca|\d\s*k[gq]", t, re.I) for t, _, _ in texts)


class Traveler(fm.Macro):
    here = None                                     # where the last walk ended
    home_slots = {}                                 # item -> the hotbar slot where the macro keeps it
    soft = False                                    # an ordinary screen, half as sharp as Retina
    dots_ok = False                                 # the GPS could be read dot by dot there (read_dots)
    dots_at = None                                  # where in the picture
    heights = (110, 265)                            # readings outside these heights are misread
    sea = SWIM_BELOW                                # below this it is swimming
    far, far_at = None, 0.0
    dots_missed = 0                                 # looks in a row in which the dots couldn't be read
    slip = None                                     # the point where the last recorded walk went wrong
    why = ""                                        # why the last trip failed, in plain words
    def __init__(self, cfg):
        fm.Macro.__init__(self, cfg)
        self.down = set()
        self.far = None                             # a far-off GPS reading, waiting to be confirmed
        self.far_at = 0.0                           # and when it was seen
        self.slots = {}                             # hotbar slot -> item last seen there
        self.known_slots = {}
        self.unreadable = set()                     # items in the hotbar whose names can't be read
        self.in_hotbar = False
        self.unread = ""
        self.boost_rest = 0.0                       # no boosts are bought before this time

    # --- reading
    def read(self, area=(0, 0, 1, 1), zoom=1, fast=False):
        """[(text, x, y)] with x, y as parts of the game area (middle of each text)."""
        x, y, w, h = self.win
        # Full Retina sharpness (the fishing part uses a quicker, coarser grab).
        img = Quartz.CGWindowListCreateImage(
            Quartz.CGRectMake(round(x + w * area[0]), round(y + h * area[1]), round(w * area[2]), round(h * area[3])),
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID, Quartz.kCGWindowImageBestResolution)
        if img is not None and Quartz.CGImageGetWidth(img) < 1.5 * w * area[2]:
            zoom *= 2                               # an ordinary screen (MacBook Air): half as sharp
            self.soft = True
        return self.read_image(img, area, zoom, fast)

    @staticmethod
    def read_image(img, area=(0, 0, 1, 1), zoom=1, fast=False):
        if img is None:
            return []
        iw, ih = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
        space = Quartz.CGColorSpaceCreateDeviceRGB()
        info = Quartz.kCGImageAlphaNoneSkipFirst | Quartz.kCGBitmapByteOrder32Little
        if zoom > 1:
            iw, ih = int(iw * zoom), int(ih * zoom)
            ctx = Quartz.CGBitmapContextCreate(None, iw, ih, 8, 0, space, info)
            Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationHigh)
            Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, iw, ih), img)
            img = Quartz.CGBitmapContextCreateImage(ctx)
        req = _ns["VNRecognizeTextRequest"].alloc().init()
        req.setRecognitionLevel_(1 if fast else 0)
        req.setUsesLanguageCorrection_(False)
        handler = _ns["VNImageRequestHandler"].alloc().initWithCGImage_options_(img, None)
        handler.performRequests_error_([req], None)
        out = []
        for r in req.results() or []:
            best = r.topCandidates_(1)
            if best:
                b = r.boundingBox()
                out.append((str(best[0].string()),
                            area[0] + area[2] * (b.origin.x + b.size.width / 2.0),
                            area[1] + area[3] * (1 - b.origin.y - b.size.height / 2.0)))
        return out

    def catch_line(self, area=None):
        """The game's own words about the fish just caught, with its mutation. "" if it can't be read."""
        for wait in (0, 0.3):
            time.sleep(wait)
            if self.interrupted():
                break
            words = self.read(area or CAUGHT_LINE, 2)
            if caught_line(words):
                return " ".join(t for t, _, _ in words)[:160]
        return ""

    def says_caught(self):
        """True if the game says "You just caught a ..." after a reel. The line is hidden while
        reeling, so it can't be the one of the fish before."""
        for wait in (0, 0.3, 0.4):
            time.sleep(wait)
            if self.interrupted():
                return False
            if caught_line(self.read(CAUGHT_LINE, 2)):
                return True
        return False

    def find(self, pattern, area=(0, 0, 1, 1)):
        for t, x, y in self.read(area):
            if re.search(pattern, t, re.I):
                return t, x, y
        return None

    def wait_for(self, pattern, seconds=5, area=(0, 0, 1, 1)):
        end = time.time() + seconds
        while time.time() < end and not self.interrupted():
            hit = self.find(pattern, area)
            if hit:
                return hit
            time.sleep(0.2)
        return None

    def gps(self):
        for area, zoom in GPS_LOOKS:
            line = " ".join(t for t, _, _ in self.read(area, zoom))
            pos = parse_gps(line)
            if pos:
                return pos
        self.unread = line
        return None

    # --- keys
    def key(self, name, down):
        if down == (name in self.down) or (down and not self.gate()):
            return
        (self.down.add if down else self.down.discard)(name)
        if name in ("left", "right", "a", "d", "w", "s"):
            self.looking = None                     # the camera may turn
        elif name in ("i", "o"):
            self.zoomed = None
        # If macOS thinks a key is already down (left over from something else), pressing
        # it does nothing in the game. So let go of it first.
        for state in ((False, True) if down else (False,)):
            event = Quartz.CGEventCreateKeyboardEvent(None, KEY[name], state)
            Quartz.CGEventSetFlags(event, 0)        # never combine with a held Cmd, Fn, ...
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            if down and not state:
                time.sleep(0.02)

    def press(self, name, seconds=0.06):
        self.key(name, True)
        end = time.time() + seconds
        while time.time() < end and not self.interrupted():
            time.sleep(0.01)
        self.key(name, False)

    def release_all(self):
        for k in list(self.down):
            self.key(k, False)
        self.hold(False)

    # --- items
    def seated(self):
        return self.find(r"speed\s*:|\ds/ps|\d\s*S/p", (0.3, 0.78, 0.4, 0.12)) is not None

    def leave_seat(self):
        """Inventory clicks don't work from a boat seat, so stand up first."""
        for _ in range(3):
            if not self.seated():
                return True
            self.press("space", 0.5)
            time.sleep(1.5)
        return not self.seated()

    def _search(self, name, hold):
        """The macro's inventory search, but it reads back the text and types it again if
        letters got lost (that happens when the game runs slowly)."""
        found = (False, False)
        for wait in (hold, 0.1, 0.15, 0.2):         # an old Mac can lose letters that come too quickly
            found = fm.Macro._search(self, name, wait)
            typed = typed_right(name, " ".join(w[0] for w in self.read((0.45, 0.425, 0.32, 0.055), 2)))
            count = " ".join(w[0] for w in self.read((0.16, 0.445, 0.25, 0.06), 2)) if typed else ""
            some = bool(re.search(r"\b[1-9][\d,.]*\s*items?\b", count, re.I))
            if self.interrupted() or typed == 2 or typed and some:
                self.in_hotbar = not any(found) and some
                break
        return found

    def slot_text(self, slot):
        return " ".join(t for t, _, _ in self.read(
            (0.190 + (slot - 1) * fm.SLOT_STEP, 0.905, fm.SLOT_STEP - 0.002, 0.09), 3)).lower()

    def slot_of(self, name):
        """The hotbar slot (2 to 9) that holds this item, or None."""
        want = [re.sub(r"\W", "", part) for part in name.lower().split()]
        for slot in range(2, 10):
            if self.slots.get(slot) == want:
                order = [slot]
                break
        else:
            order = range(2, 10)
        for slot in order:
            if all(part in re.sub(r"\W", "", self.slot_text(slot)) for part in want):
                self.slots[slot] = want
                return slot
        self.slots = {k: v for k, v in self.slots.items() if v != want}
        return None

    def hold_slot(self, name):
        """Take an item out of the hotbar. False if it isn't there."""
        known = self.known_slots.get(name)          # seen there before in this run
        slot = None if self.inventory_open() else self.slot_of(name)
        for _ in range(6 if known and not slot else 0):
            time.sleep(1.0)                         # the hotbar is hidden for a while after a reel
            slot = None if self.inventory_open() else self.slot_of(name)
            if slot or self.interrupted():
                break
        if not slot and known and name in self.unreadable and not self.interrupted():
            return self.light_up(name, known)
        if not slot:
            if known:
                print("   %s was in slot %d, can't read it now" % (name, known), flush=True)
            return False
        self.known_slots[name] = slot
        return self.light_up(name, slot)

    def hold_unread(self, name):
        """The inventory has this item, but shows no box for it: so it is in the hotbar, with a name
        that can't be read (dark red letters). Take it from its usual slot, unless that slot
        clearly holds something else."""
        slot = self.known_slots.get(name) or self.home_slots.get(name)
        if not slot or self.inventory_open() or self.interrupted():
            return False
        text = re.sub(r"\W", "", self.slot_text(slot))
        if any(other != name and all(part in text for part in other.split()) for other in self.home_slots):
            return False
        if not self.light_up(name, slot):
            return False
        self.known_slots[name] = slot
        self.unreadable.add(name)
        return True

    def light_up(self, name, slot):
        """Press a hotbar slot's key until the slot shows that it is in your hand."""
        for _ in range(2):
            if self.rod_held(slot):
                return True
            self.tap(str(slot), 0.06)
            for _ in range(8):                      # look a while before tapping again, because
                time.sleep(0.25)                    # a second tap puts it away
                if self.rod_held(slot):
                    return True
        print("   %s is in slot %d, but it doesn't light up" % (name, slot), flush=True)
        return False

    def use_item(self, name):
        """From the hotbar when it is there, otherwise through the inventory."""
        if not self.hold_slot(name):
            self.in_hotbar = False
            if fm.Macro.use_item(self, name):
                return True
            if not self.in_hotbar or not self.hold_unread(name):
                return False
        self._click(fm.OPEN_WATER)
        time.sleep(1.5)
        self.hold_rod()
        return True

    def take(self, name):
        """Put an item in your hand (without using it)."""
        if not self.leave_seat():
            print("   can't take %s: still sitting in the boat" % name, flush=True)
            return False
        if self.hold_slot(name):
            return True
        if name in self.known_slots and self.hold_unread(name):
            print("   can't read %s in the hotbar, took it from its usual slot" % name, flush=True)
            self.unreadable.discard(name)           # next time it may be readable again
            return True
        if self.walking:                            # in first person the game keeps the pointer in the middle
            self.set_zoom()
            try:
                return self.take_out(name)
            finally:
                self.look_from(self.view)
        return self.take_out(name)

    def take_out(self, name):
        """Put an item in your hand from the inventory."""
        if not self.inventory_open():
            self.hold_rod()      # picking an item you already hold would put it away
        for _ in range(2):
            if self.inventory_open():
                break
            self.press("g")
            time.sleep(1.0)
        else:
            if not self.inventory_open():
                print("   can't take %s: the inventory didn't open" % name, flush=True)
                return False
        ok, tile = False, ""
        for hold in (0.05, 0.11):
            self._search(name, hold)
            tile = " ".join(w[0] for w in self.read((0.185, 0.485, 0.082, 0.115), 2)).lower()
            if all(part.rstrip("s") in tile for part in name.lower().split()):
                self._click(fm.FIRST_ITEM)
                time.sleep(0.6)
                ok = True
                break
        if not ok:
            print("   can't take %s: the search showed %r" % (name, tile), flush=True)
        for _ in range(2):
            if self.inventory_open():
                self._click(fm.CLOSE_BTN)
                time.sleep(0.8)
        return ok and not self.inventory_open() and not self.interrupted()

    def open_with(self, key, title):
        """Hold a hotbar item and click, until its menu shows `title`."""
        for _ in range(2):
            self.press(key)
            time.sleep(1.0)
            self._click(fm.OPEN_WATER)
            hit = self.wait_for(title, 4)
            if hit:
                return hit
        return None

    def mystic(self):
        """Teleport with the Mystic Mirror. "Replace" would overwrite the saved place: never click it."""
        if not self.open_with(MYSTIC_KEY, r"calibrated"):
            return False
        hit = self.find(r"^\W*teleport\W*$", (0.3, 0.3, 0.4, 0.4))
        if not hit:
            return False
        self._click(hit[1:])
        time.sleep(4)
        return self.find(r"calibrated", (0.3, 0.3, 0.4, 0.4)) is None

    def mystic_up(self, again=0):
        """mystic(). It doesn't work under water: out there it first swims up, longer each time, and
        keeps swimming up while the mirror opens."""
        if not (self.wet or again):
            return self.mystic()
        self.press("space", (1.5, 2.5, 4.0)[min(again, 2)])
        if not self.wet:
            return self.mystic()
        self.key("space", True)
        try:
            return self.mystic()
        finally:
            self.key("space", False)

    def moosewood(self):
        if not self.take("magic mirror"):
            return False
        self._click(fm.OPEN_WATER)
        return self.wait_for(r"moosewood", 8, (0.3, 0.14, 0.4, 0.09)) is not None   # the arrival banner

    def heading(self):
        """Which way the camera looks, in degrees like bearing(). The game's compass has
        its east and west labels swapped compared with the GPS numbers."""
        if self.soft:
            got = self.dots_heading()
            if got is not None:
                self.compass_missed = 0
                return got
            self.compass_missed += 1
            if self.compass_at is not None and self.compass_missed % 6:     # the text reader is slow and sees less
                return None
        for area, zoom in (((0.41, 0.004, 0.2, 0.029), 3), ((0.3, 0, 0.4, 0.035), 2)):
            got = self._labels(area, zoom)
            if got:
                return min(got)[1]
        return None

    compass_at, compass_missed = None, 0            # the labels' first row, once it was read dot by dot

    def dots_heading(self):
        x, y, w, h = self.win
        if abs(w - 1000) > 2 or abs(h - 665) > 3:
            self.refresh_window()                   # remembered wrongly, or moved in the meantime
            x, y, w, h = self.win
        if abs(w - 1000) > 2 or abs(h - 665) > 3:
            self.compass_why = "the window is %d x %d" % (w, h)
            return None
        img = Quartz.CGWindowListCreateImage(
            Quartz.CGRectMake(round(x + w / 2.0) - 110, round(y), 220, 22),
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID, Quartz.kCGWindowImageNominalResolution)
        rows = dot_rows(img)
        if not rows or len(rows) != 22 or len(rows[0]) != 220:
            self.compass_why = "no picture" if not rows else "a picture of %d x %d" % (len(rows[0]), len(rows))
            return None
        for y in COMPASS_ROWS:
            got = read_compass(rows, 110, (y,), 10, 10 if y == COMPASS_ROWS[0] else 20)
            if got:
                if self.compass_at is None:
                    print("   reading the compass dot by dot", flush=True)
                self.compass_at = y
                return got[0]
        self.compass_rows = rows
        self.compass_why = ""
        return None

    compass_why, compass_rows = "", None

    def compass_doubt(self):
        """Why the compass couldn't be read just now, in one line for the log."""
        rows = self.compass_rows
        if self.compass_why or not rows:
            return self.compass_why or "no picture"
        got = [(y, read_compass(rows, 110, (y,), -9e9, -9e9)) for y in range(2, 10)]
        return "window %s; %s; bright %d to %d" % (
            [round(v) for v in self.win], " ".join("%d:%.0f/%.0f/%.0f" % ((y,) + tuple(g[:3])) for y, g in got if g),
            min(map(min, rows)), max(map(max, rows)))

    def _labels(self, area, zoom):
        got = []
        for t, x, _ in self.read(area, zoom):
            deg = COMPASS.get(re.sub(r"[^NESW]", "", t.upper()))
            # Labels are 0.075 apart. Near the edges they get cut off (SW looks like S), so a
            # single letter only counts near the middle.
            if deg is not None and (abs(x - 0.5) < 0.05 or len(re.sub(r"[^NESW]", "", t.upper())) == 2):
                got.append((abs(x - 0.5), (deg - compass_angle((x - 0.5) * 1000)) % 360))
        return got

    looking = None                                  # the last sure heading, while nothing has turned it since
    zoomed = None                                   # how far set_zoom() went out, while nothing has changed it since
    turn_rate = 120.0                               # degrees per second, corrected as it turns

    def set_zoom(self, out=0.6):
        """Camera at the same distance every time: all the way in, then out a bit."""
        self.press("i", 1.6)
        self.press("o", out)
        time.sleep(0.3)
        self.zoomed = out

    # How steeply the camera looks down while fishing: mouse points up from straight down, see tilt().
    # Looking up (420) it shows the sky, and the compass can't be read against that.
    VIEWS = {"steep": 60, "down": 100, "flat": 170, "level": 220, "own": None}
    WALKING = 200                                   # the slope the game itself starts with, about
    VIEW = (0.6, VIEWS["down"])                     # zooming out, in seconds; then the slope

    def chosen_view(self):
        """The view picked in the app's settings. None: leave the camera as it is."""
        try:
            with open(SETTINGS_PATH) as f:
                up = self.VIEWS.get(json.load(f).get("camera", "down"), self.VIEW[1])
        except (OSError, ValueError, AttributeError, TypeError):
            up = self.VIEW[1]
        return None if up is None else (self.VIEW[0], up)

    def fishing_view(self, view=None):
        """The same view for every reel: this far away, looking down this steeply."""
        out, up = view or self.VIEW
        self.set_zoom(out)
        self.tilt(up)
        self.zoomed = None                          # it looks down more steeply than usual

    def tilt(self, up):
        """Look straight down (as far as the game goes), then this many mouse points up again: about
        a third of a degree each (seen in the game: 100 looks 45 degrees down, 260 a little up). Moving the mouse with the right button held turns the camera."""
        if not self.gate():
            return
        x, y, w, h = self.win
        at = Quartz.CGPointMake(x + w * 0.5, y + h * 0.4)
        self.mouse.position = (at.x, at.y)
        time.sleep(0.05)
        self.mouse.move(1, 0)
        time.sleep(0.05)

        def send(kind, dy=0):
            e = Quartz.CGEventCreateMouseEvent(None, kind, at, Quartz.kCGMouseButtonRight)
            Quartz.CGEventSetIntegerValueField(e, Quartz.kCGMouseEventDeltaX, 0)
            Quartz.CGEventSetIntegerValueField(e, Quartz.kCGMouseEventDeltaY, int(dy))
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
        send(Quartz.kCGEventRightMouseDown)
        try:
            time.sleep(0.1)
            for way, much in ((1, 900), (-1, up)):
                while much > 0 and not self.interrupted():
                    step = min(20, much)
                    send(Quartz.kCGEventRightMouseDragged, way * step)
                    much -= step
                    time.sleep(0.012)
                time.sleep(0.1)
        finally:
            send(Quartz.kCGEventRightMouseUp)
        time.sleep(0.2)

    view = 0

    def look_from(self, view=0):
        """On an ordinary screen, for walking: first person. Your name above your head and the glow
        of the rod would cover the compass and the GPS. If it can't read there either: from further away."""
        self.view = view % len(VIEWS)
        self.press("i", 1.6)
        if VIEWS[self.view]:
            self.press("o", VIEWS[self.view])
        time.sleep(0.3)

    def face(self, want):
        """Turn the camera to a heading with the arrow keys. While walking always back to first person:
        from further away the glow of some rods is right behind the compass."""
        if self.walking and self.view:
            self.look_from(0)
        ok = self.face_(want)
        if self.walking and self.view and not self.interrupted():
            self.look_from(0)                       # the GPS is best read there too
        return ok

    def weak_heading(self):
        """The likeliest heading in the last picture, however unsure. Only to back up a guess."""
        rows = self.compass_rows
        if self.compass_why or not rows:
            return None
        got = [read_compass(rows, 110, (y,), -9e9, -9e9) for y in COMPASS_ROWS]
        got = [g for g in got if g]
        return max(got, key=lambda g: g[1])[0] if got else None

    def sure_heading(self, looks=4):
        """heading(), but one unreadable moment doesn't count: something flies past, or it is still turning.
        Dot by dot a look takes no time. What it reads stays true until something turns the camera."""
        for i in range(looks if self.soft and self.compass_at is not None else 1):
            if i:
                time.sleep(0.12)
            have = self.heading()
            if have is not None or self.interrupted():
                break
        if have is not None:
            self.looking = have
        return have

    def face_(self, want):
        rate, checks = self.turn_rate, 0
        dead = blind = 0
        guess, since = self.looking, 0.0            # where it should look now; degrees turned since it was sure
        for _ in range(24 if self.compass_at is not None else 12):
            have = self.sure_heading()
            if have is None and guess is not None and since < 80:
                # Something is behind the compass, like Merlin's hat: go on from the last sure reading.
                weak = self.weak_heading()
                if weak is not None and abs(turn_error(weak, guess)) < 12:
                    guess = weak
                err = turn_error(want, guess)
                if abs(err) < 8 and since and checks < 3:       # never settle for a guess before some more looks
                    checks += 1
                    time.sleep(0.3)
                    continue
                if abs(err) < 8:
                    print("   can't read the compass here, by the turning it should be %d degrees" % guess, flush=True)
                    return True
                self.press("right" if err > 0 else "left", max(0.02, min(abs(err) / rate, 0.6)))
                turned = min(abs(err), 0.6 * rate)
                guess, since = (guess + (turned if err > 0 else -turned)) % 360, since + turned
                time.sleep(0.3)
                if self.interrupted():
                    return False
                continue
            if have is None:
                guess = None
                blind += 1
                if self.walking and blind >= (3 if self.view else 8) and not self.interrupted():
                    self.look_from(self.view + 1)
                    blind = 0
                self.press("right", 0.1 if blind % 4 else 0.3)      # another background, maybe a better one
                time.sleep(0.2)
                continue
            blind = 0
            err = turn_error(want, have)
            if abs(err) < 8:
                if not self.soft:
                    return True
                time.sleep(0.12)                    # it may still have been turning
                have = self.heading()
                if have is None or abs(turn_error(want, have)) < 12:
                    return True
                err = turn_error(want, have)
            hold = max(0.02, min(abs(err) / rate, 1.5))
            self.press("right" if err > 0 else "left", hold)
            since = hold * rate
            guess = (have + (since if err > 0 else -since)) % 360
            time.sleep(0.3)
            now = self.sure_heading()
            if now is not None and hold >= 0.08:
                dead = dead + 1 if abs(turn_error(now, have)) < 2 else 0
                if dead == 3 and not self.free_keys():
                    return False
            if now is not None and abs(err) > 25:
                turned = abs(turn_error(now, have))
                if turned > 5:
                    rate = self.turn_rate = max(30.0, min(400.0, turned / hold))
            if self.interrupted():
                return False
        return False

    def turn_to(self, way):
        """face(), checked: True only if it really looks that way, more or less. Never take a step
        without it: next to the water, one step the wrong way is a swim."""
        if self.face(way):
            return True
        have = None if self.interrupted() else self.heading()
        return have is not None and abs(turn_error(way, have)) < 20

    def lost_direction(self, turned, way):
        """Counts the tries in a row that didn't turn it the right way. After four, `why` says so."""
        if turned:
            self.askew = 0
            return False
        self.askew += 1
        have = self.heading()
        print("   not turned to %d degrees (%s)" % (way, "looking %d" % have if have is not None else
                                                     "can't read the compass: " + self.compass_doubt()), flush=True)
        if self.askew < 4:
            time.sleep(0.4)
            return False
        self.why = "it couldn't turn the right way"
        print("   couldn't turn to %d degrees (looking %s), not walking on" % (way, self.heading()), flush=True)
        self.askew = 0
        return True
    askew = 0
    wet = False                                     # it was in the sea when it last knew where it was
    SWIM_MOST = 25                                  # seconds: it can't climb out next to the deck, and the air runs out

    def free_keys(self):
        """The keys do nothing: Roblox's UI navigation is on and moves its highlight instead.
        Opening and closing the game's menu ends that. False if it was interrupted."""
        if self.interrupted() or not self.gate():
            return False
        print("   the walking keys do nothing, opening and closing the menu", flush=True)
        self.tap(53)                                # Escape
        time.sleep(1.2)
        if self.find(r"respawn", (0, 0.6, 1, 0.4)):    # open now; if not, that just closed it
            self.tap(53)
            time.sleep(1.0)
        return not self.interrupted()

    def soft_gps(self, last, low=110, high=265, box=None):
        """GPS on an ordinary screen: dot by dot, or else two looks of the Mac's text reader that
        agree, or what fits all looks best. `box` is (x from, x to, z from, z to), where it can be
        at all; anything else is misread."""
        pos = self.dots_gps(last, low, high, box)
        if pos:
            self.dots_missed = 0
            return pos
        self.dots_missed += 1
        if self.dots_ok and self.dots_missed % 4:   # mostly the text reader can't read it then either
            return None
        texts, sure = [], []
        if last and not box:
            box = (last[0] - 40, last[0] + 40, last[2] - 40, last[2] + 40)
        for area, zoom in GPS_SOFT:
            texts.append(" ".join(t for t, _, _ in self.read(area, zoom)))
            pos = parse_gps(texts[-1])
            if pos and low <= pos[1] <= high and (
                    not box or (box[0] <= pos[0] <= box[1] and box[2] <= pos[2] <= box[3])):
                for other in sure:
                    if math.hypot(pos[0] - other[0], pos[2] - other[2]) < 3:
                        return pos
                sure.append(pos)
        self.unread = " // ".join(texts)
        if self.dots_ok:                            # a guess is worse than another look at the dots
            return None
        return best_position(texts, last, box, low, high) if last else None

    def dots_gps(self, last, low, high, box=None):
        x, y, w, h = self.win
        self.unread = "dots"
        if abs(w - 1000) > 2 or abs(h - 665) > 3:
            return None
        img = Quartz.CGWindowListCreateImage(
            Quartz.CGRectMake(round(x + w / 2.0) - 200, round(y) + DOT_ROW - 6, 400, 19),
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID, Quartz.kCGWindowImageNominalResolution)
        rows = dot_rows(img)
        layouts = DOT_LAYOUTS if low >= 0 else DEEP_LAYOUTS if high < 0 else BOTH_LAYOUTS
        if not rows or len(rows[0]) != 400:
            return None
        near = last or (box and (box[0], 0, box[2]))
        if near is None and low < -2000:            # it can be anywhere, also out there
            layouts = ALL_LAYOUTS
        elif near and max(abs(near[0]), abs(near[2])) > FAR_OUT:
            layouts = FAR_LAYOUTS
        got = read_dots(rows, 200, 6, self.dots_at, layouts)
        if not got:
            return None
        pos, fits, lead, at = got
        self.unread = "%s fit %.2f lead %.2f" % (pos, fits, lead)
        if not low <= pos[1] <= high or lead < 0.02 or fits < 0.45:
            return None
        if last and not box:
            box = (last[0] - 40, last[0] + 40, last[2] - 40, last[2] + 40)
        def fits_in(p):
            return not box or (box[0] <= p[0] <= box[1] and box[2] <= p[2] <= box[3])
        if last and not fits_in(pos):               # a minus is only a faint dash: -937 can look like 937
            west, north = -abs(pos[0]), -abs(pos[2])
            other = next((p for p in ((west, pos[1], pos[2]), (pos[0], pos[1], north), (west, pos[1], north))
                          if fits_in(p)), None)
            if other:
                pos = other
        inside = fits_in(pos)
        if not (inside and last) and (fits < 0.8 or lead < 0.03):
            return None                             # somewhere unexpected: only if it's very clear
        if last and not inside:                     # and only if two looks in a row say so
            was, self.far = self.far if time.time() - self.far_at < 5 else None, pos
            self.far_at = time.time()
            if not was or math.hypot(pos[0] - was[0], pos[2] - was[2]) > 45:
                return None
        else:
            self.far = None
        if fits > 0.8 and not self.dots_ok:
            print("   reading the GPS dot by dot", flush=True)
        self.dots_ok, self.dots_at = self.dots_ok or fits > 0.8, at
        return pos

    @property
    def blurry(self):
        """The GPS can only be read roughly here."""
        return self.soft and not self.dots_ok

    def near_gps(self, last, low=110, high=265, box=None):
        """GPS, but a sudden far jump (a misread digit) only counts when it is read twice."""
        if self.soft:
            return self.soft_gps(last, low, high, box)
        for area, zoom in GPS_LOOKS:
            pos = parse_gps(" ".join(t for t, _, _ in self.read(area, zoom)))
            if not pos:
                continue
            for known in (last, self.far):
                if not known or math.hypot(pos[0] - known[0], pos[2] - known[2]) < 45:
                    if known is not None or last is None:
                        self.far = None
                        return pos
            self.far = pos
        return None

    @staticmethod
    def can_reach(last, way, seconds, spare):
        """The box it must be in after walking `seconds` toward `way` degrees: anywhere between
        not moving at all and the fastest it goes, with some room to spare around it."""
        far = 40.0 * seconds                        # it walks 27 to 37 studs a second
        x = last[0] + far * math.sin(math.radians(way))
        z = last[2] - far * math.cos(math.radians(way))
        return min(last[0], x) - spare, max(last[0], x) + spare, min(last[2], z) - spare, max(last[2], z) + spare

    walking, astern = False, 0

    def on_foot(self, go, *how, **more):
        """walk(), follow() or the last steps with the view that is best for reading the compass and the GPS."""
        if not self.soft or self.walking:
            return go(*how, **more)
        self.walking, self.astern = True, 0
        try:
            self.look_from(0)
            return go(*how, **more)
        finally:
            self.walking = False
            if self.interrupted() != "stop":
                self.set_zoom()

    def wrong_way(self, last, pos, way):
        """It went somewhere else than it was facing: the compass was misread. Look from elsewhere."""
        dx, dz = pos[0] - last[0], pos[2] - last[2]
        if not self.walking or math.hypot(dx, dz) < 7 or abs(turn_error(bearing(dx, dz), way)) < 60:
            return False
        self.astern += 1
        print("   went %d degrees instead of %d" % (bearing(dx, dz), way), flush=True)
        if self.astern % 2 == 0:
            self.look_from(self.view + 1)
        return True

    def walk(self, *how, **more):
        return self.on_foot(self.walk_, *how, **more)

    def follow(self, *how, **more):
        return self.on_foot(self.follow_, *how, **more)

    def walk_(self, points, near=5, limit=240, start=None, dry=False):
        """Walk, jump and swim along [(x, z), ...] by GPS. Returns the positions it passed;
        self.walked says whether it got to the last point. `start`: where it stands now, if known.
        `dry`: the way is on land only, so stop when it swims for a few steps."""
        self.askew = 0
        trail, self.walked, last, blind, stuck, side = [], False, start, 0, 0, "a"
        if not self.gps() and not self.take("gps"):
            self.why = "it couldn't take the GPS out"
            return trail
        end = time.time() + limit * (1.5 if self.soft else 1)     # reading takes longer on an older Mac
        wet = None                                  # since when it swims
        way, took = 0, 0.0                          # the last stretch it walked
        for n, (tx, tz) in enumerate(points):
            final, swims = n == len(points) - 1, 0
            onto = dry and final and n and math.dist(points[n - 1], FOOT) < 5      # from the foot onto the deck
            goal = tx, tz
            while True:
                if self.interrupted() == "stop" or time.time() > end:
                    self.why = "something was in the way" if stuck else "the walk took too long"
                    return trail
                if self.soft and start and not trail:
                    pos = start                     # just teleported: no need to read it
                elif self.soft and last:
                    pos = self.near_gps(last, *self.heights, box=self.can_reach(last, way, took, min(40, 8 + 4 * blind)))
                else:
                    pos = self.near_gps(last, *self.heights)
                if pos is None:                     # labels or bright sand behind the numbers
                    blind += 1                      # look elsewhere, but never walk without it
                    if blind > (24 if self.soft else 12):
                        print("   can't read the GPS: %s" % self.unread[:200], flush=True)
                        self.why = "the GPS couldn't be read"
                        return trail
                    if last is None or last[1] < self.sea + 3:
                        self.press("space", 0.4)    # up for air, in case it is in the water
                    if not any(self.rod_held(k) for k in self.slots) and blind % 4 == 3:
                        self.take("gps")
                    self.press("right", 0.15)
                    time.sleep(0.4)
                    continue
                blind = 0
                went = math.hypot(pos[0] - last[0], pos[2] - last[2]) if last and trail else 99
                stuck = stuck + 1 if went < (3 if self.soft else 2) else 0
                if took and last and not stuck:
                    self.wrong_way(last, pos, way)
                last = pos
                trail.append(tuple(round(v) for v in pos[:3]))
                # The jump up failed, and it is under the planks: back to the foot of the deck.
                under = onto and pos[1] < self.sea + 2 and math.dist((pos[0], pos[2]), FOOT) > (9 if self.blurry else 6)
                tx, tz = (FOOT if under else goal) if onto else (tx, tz)
                dist = math.hypot(tx - pos[0], tz - pos[2])
                print("   %s, %d studs to go%s" % (trail[-1], dist, ", stuck %d" % stuck if stuck else ""), flush=True)
                close = (8 if self.blurry else near) if final else 14
                if dry and not final and pos[1] < self.sea and math.hypot(tx - FOOT[0], tz - FOOT[1]) < 5:
                    # In the water at the foot of the deck: only right there it can jump up. From
                    # further off it ends up under the planks.
                    tx, tz = FOOT
                    dist, close = math.hypot(tx - pos[0], tz - pos[2]), 7 if self.blurry else 4
                if dist < close and not (onto and pos[1] < self.sea + 2):
                    break
                swims = swims + 1 if pos[1] < self.sea else 0
                self.wet = pos[1] < self.sea and self.sea == SWIM_BELOW
                wet = (wet or time.time()) if swims else None
                if dry and (swims >= (6 if final and not onto else 12) or wet and time.time() - wet > self.SWIM_MOST):
                    print("   fell into the water, going back", flush=True)
                    self.why = "it fell into the water"
                    return trail
                way, took = bearing(tx - pos[0], tz - pos[2]), 0.0
                turned = self.turn_to(way)
                if self.lost_direction(turned, way):
                    return trail
                if not turned:
                    stuck = 0                       # it stands still on purpose
                    continue
                if pos[1] < self.sea:               # swim up first, or it dives under the deck
                    self.press("space", 1.0)
                if stuck >= 2:                      # around it, left and right in turn
                    self.together((side, "space"), 0.3 * stuck)
                    side = "d" if side == "a" else "a"
                jump = dist > 15 or stuck or pos[1] < self.sea
                took = max(0.08, min(0.9, dist / 27.0))
                self.together(("w", "space") if jump else ("w",), took)
                time.sleep(0.35)
        self.walked, self.here = True, last
        return trail

    def watch_walk(self, done, limit=1800):
        """Write down where you go while you play, until done(). It presses no keys.
        Returns [(seconds, x, y, z), ...] and when you jumped: [seconds, ...]"""
        out, leaps, last, at, odd = [], [], None, 0.0, None
        began = told = time.time()
        over = threading.Event()

        def ears():                                 # only the space bar: the GPS is too slow to see a jump
            while not over.wait(0.02):
                now = time.time() - began
                if Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateHIDSystemState, KEY["space"]) \
                        and (not leaps or now - leaps[-1] > 0.55):
                    leaps.append(round(now, 2))
        threading.Thread(target=ears, daemon=True).start()
        while not done() and self.interrupted() != "stop" and time.time() - began < limit:
            if self.interrupted():                  # another app is in front: the GPS isn't on screen
                time.sleep(0.2)
                continue
            now = time.time()
            if last and now - at < 2.5:
                room = 40 * (now - at) + 12
                box = (last[0] - room, last[0] + room, last[2] - room, last[2] + room)
                pos = self.near_gps(last, last[1] - 60, last[1] + 60, box if self.soft else None)
            else:                                   # lost for a while: a boat, a teleport, or no GPS in hand
                pos, was = self.soft_gps(None, -3000, 4000) if self.soft else self.gps(), odd
                odd = pos or odd
                if pos and not (was and math.dist(pos[:3], was[:3]) < 60):
                    pos = None                      # only once two looks agree
            if pos:
                last, at, odd = pos, now, None
                out.append((round(now - began, 2),) + tuple(round(v, 1) for v in pos[:3]))
            if now - told > 1.5:
                told = now
                print("TRACE %d %s" % (len(out), "%d, %d, %d" % last[:3] if pos else "no GPS"), flush=True)
            time.sleep(0.05)
        over.set()
        return out, leaps

    def follow_(self, trail, hops=()):
        """Walk a recorded way again, point by point. When it slips off, it goes back to the nearest
        point it can reach. True at the end; if not, self.slip is the point where it went wrong."""
        pts, n = [tuple(p[:3]) for p in trail], len(trail)
        jumps = {i for i, p in enumerate(trail) if len(p) > 3 and p[3]} | set(hops)
        low, high = min(p[1] for p in pts) - 40, max(p[1] for p in pts) + 40
        end = time.time() + (60 + trail_length(trail) / 8.0 + 4 * n) * (1.6 if self.soft else 1)
        i, last, way, took = 1 if n > 1 else 0, None, 0, 0.0
        blind = stuck = off = back = self.askew = 0
        side, self.slip, fresh = "a", 0, True
        coming = False                              # on its way to the recorded way, not yet along it
        level, dives, deep, climbs = None, 0, None, 0   # while swimming: the height you swam at
        water = None                                # the point it swam to, and that height
        air, edge = {}, {}                          # points in the air -> the landing, the landing -> the edge
        for k in range(1, n):
            if k not in air and lands(pts, k) > k:
                edge[lands(pts, k)] = k - 1
                air.update((j, lands(pts, k)) for j in range(k, lands(pts, k)))
        wet = time.time()
        best, since = -1, time.time()               # the furthest point so far, and when it got there
        while self.interrupted() != "stop" and time.time() < end:
            box = self.can_reach(last, way, took, min(40, 8 + 4 * blind)) if self.soft and last else None
            pos = self.near_gps(last, low, high, box)
            if pos is None:
                blind += 1
                if blind > (24 if self.soft else 12):
                    print("   can't read the GPS: %s" % self.unread[:200], flush=True)
                    self.why = "the GPS couldn't be read"
                    return False
                if not any(self.rod_held(k) for k in self.slots) and blind % 4 == 3:
                    self.take("gps")
                self.press("right", 0.15)
                time.sleep(0.4)
                continue
            blind = 0
            went = math.dist(pos[:3], last[:3]) if last and took else 99
            if last and took:
                self.wrong_way(last, pos, way)
            last = pos
            if fresh:                               # it may already be further along
                fresh = False
                near = min(range(n), key=lambda k: math.dist(pos[:3], pts[k]))
                i = max(i, near) if math.dist(pos[:3], pts[near]) < 12 else 0
                coming = True
            while i < n - 1 and self.at_point(pos, pts[i], 2.5 if i in jumps else 5):
                i, stuck, went, coming, dives = i + 1, 0, 99, False, 0
            if water and i < n - 1 and pts[i][1] <= water[1] + 4 and -20 < pos[1] - pts[i][1] < 0 \
                    and math.hypot(pts[i][0] - pos[0], pts[i][2] - pos[2]) < 2.5:
                i, stuck, went, coming, dives = i + 1, 0, 99, False, 0      # right below a point at the surface
            if not water or pos[1] > water[1] + 4:
                wet = time.time()
            elif time.time() - wet > 150:           # the air lasts for about three minutes
                self.slip = max(0, i - 1)
                print("   too long in the water at point %d, out of here before the air runs out" % i, flush=True)
                self.why = "it was in the water for too long"
                return False
            if i > best:
                best, since = i, time.time()
            elif time.time() - since > (100 if self.soft else 60):
                self.slip = max(0, i - 1)
                print("   no further than point %d at %s" % (i, "(%d, %d, %d)" % pos[:3]), flush=True)
                self.why = "it got stuck on the way"
                return False
            i = air.get(i, i)                       # never aim at a point in the air: it can't get back up to it
            here, to = pos[:3] if coming else pts[max(0, edge.get(i, i - 1))], pts[i]
            dist = math.hypot(to[0] - pos[0], to[2] - pos[2])
            if i == n - 1 and self.at_point(pos, to, 8 if self.blurry else 4):
                self.here = pos
                return True
            aside, _ = off_line((pos[0], pos[2]), (here[0], here[2]), (to[0], to[2]))
            fell = pos[1] < min(here[1], to[1]) - 9
            if (level is not None or climbs) and pos[1] > min(here[1], to[1]) + 4:
                level = None                        # out of the water, maybe a few points further on
                on = [k for k in range(i, min(n, i + 5)) if math.dist(pos[:3], pts[k]) < 14]
                if climbs and on:
                    i, climbs, coming = min(on, key=lambda k: math.dist(pos[:3], pts[k])), 0, True
                    continue
            if fell and aside <= 22 and dives < 40 and (deep is None or pos[1] > deep + 2):
                dives, took = dives + 1, 0.0        # a jump into water goes deeper than you swam
                if dives == 1:
                    continue                        # it may be misread: look again first
                if dives > 2:
                    level = min(here[1], to[1])
                    if water and level > water[1] + 4:
                        level = water[1]            # slipped back in at the bank: the water is lower than that
                    else:
                        water = i, level
                deep = pos[1]
                self.press("space", 1.2)
                continue
            if deep is not None and not fell and pos[1] > deep + 8.5:   # higher than it can jump: that is water
                level = min(here[1], to[1])
                if water and level > water[1] + 4:
                    level = water[1]
                else:
                    water = i, level
            deep = None
            bank = [k for k in range(i + 1) if water and pts[k][1] <= water[1] + 4
                    and (k == i or math.hypot(pts[k][0] - pos[0], pts[k][2] - pos[2]) < 30)]
            if fell and aside <= 22 and bank:
                if i not in bank:                   # slipped back in while climbing out
                    i, coming = min(bank, key=lambda k: math.dist(pos[:3], pts[k])), True
                    here, to = pos[:3], pts[i]
                    dist = math.hypot(to[0] - pos[0], to[2] - pos[2])
                level, fell = water[1], False
            if fell:
                level = None
            if fell or aside > 22:
                off, took = off + 1, 0.0
                if off < 2:
                    continue                        # it may be misread: look again before believing it
                self.slip = max(0, i - 1)
                reach = [k for k in range(n) if abs(pts[k][1] - pos[1]) < 7 and k <= i
                         and math.hypot(pts[k][0] - pos[0], pts[k][2] - pos[2]) < 60]
                back += 1
                print("   off the recorded way at point %d (%s)" % (i, "fell" if fell else "%d studs aside" % aside), flush=True)
                sunk = pos[1] < self.sea < min(here[1], to[1])      # there is no way up from the water
                if sunk or not reach or back > 4:
                    self.why = ("it fell into the water" if sunk else "it missed a jump or fell off the way" if fell
                                else "it got off the recorded way")
                    return False
                i, stuck, coming = min(reach, key=lambda k: math.dist(pts[k], pos[:3])), 0, True
                here, to = pos[:3], pts[i]
                dist = math.hypot(to[0] - pos[0], to[2] - pos[2])
            off = 0
            if level is None and edge and i > min(edge) and pos[1] < min(here[1], to[1]) - 3:
                level = min(here[1], to[1])         # past a jump and lower than you were: under water, up for air
                if water and level > water[1] + 4:
                    level = water[1]
                else:
                    water = i, level
            stuck = stuck + 1 if went < 1.5 else 0
            past = bool(edge) and i > min(edge)     # past a jump into water
            if stuck >= (30 if climbs and past else 9):
                self.slip = max(0, i - 1)
                print("   can't get past point %d" % i, flush=True)
                self.why = "something was in the way"
                return False
            swims = level is not None and pos[1] < level + 2
            if swims and pos[1] < level - 4:
                self.press("space", min(2.5, (level - pos[1]) / 12.0))
            up = to[1] - pos[1]
            dry = past and (not water or to[1] > water[1] + 4)
            climb = dist < 12 and (to[1] > level + 4 if swims else stuck >= 3 and up > 4 or dry
                                   and (up > 4 and dist < 2.5 or up > 7.5 and dist < 6))    # out of the water: one long push up and ahead
            if climb:                               # where the walk goes on up there: a point right overhead has no direction
                at = pos if past else to
                to = next((p for p in pts[i:] if math.hypot(p[0] - at[0], p[2] - at[2]) > 6), to)
            way = bearing(to[0] - pos[0], to[2] - pos[2])
            if climb and past:
                way = (way + (0, 0, 30, 0, -30)[climbs % 5]) % 360
            turned = self.turn_to(way)
            if self.lost_direction(turned, way):
                return False
            if not turned:
                took = 0.0
                continue
            if climb:
                climbs, took = climbs + 1, 0.8 + 0.2 * (climbs % 5)
                self.together(("w", "space"), took)
                time.sleep(0.6)
                continue
            leap = edge.get(i, i - 1) in jumps and not coming and self.at_point(pos, here, 7)
            jump = leap or stuck or (to[1] - pos[1] > 2.5 and dist < 14)
            if stuck >= 3:                          # around it, left and right in turn
                self.together((side, "space"), 0.15 * stuck)
                side = "d" if side == "a" else "a"
            # It walks 27 to 37 studs a second. Rather too short than over the edge of a dock.
            took = max(0.06, min(0.9, min(dist, 20) / 28.0 if leap else dist / 38.0))
            self.together(("w", "space") if jump or swims else ("w",), took)
            time.sleep(0.6 if jump and not swims else 0.3)      # land first
        self.why = "the walk took too long"
        return False

    @staticmethod
    def at_point(pos, p, near):
        return math.hypot(p[0] - pos[0], p[2] - pos[2]) < near and abs(p[1] - pos[1]) < 7

    def together(self, names, seconds):
        for name in names:
            self.key(name, True)
        end = time.time() + seconds
        while time.time() < end and not self.interrupted():
            time.sleep(0.01)
        for name in names:
            self.key(name, False)

    def steady(self, pattern, wait=10, area=ANSWERS):
        """Where a line of a conversation is, once it has stopped moving. The answers appear
        one by one and push each other along, so an early look gives the wrong place.
        Only the height has to agree: the reader takes the quotes and brackets around a line along
        in one look and not in the next, which shifts its middle sideways. It also misses the line
        now and then, so looks without it don't count against it."""
        end, hits = time.time() + wait, []
        while self.interrupted() != "stop":
            hit = pattern(self.read(area)) if callable(pattern) else self.find(pattern, area)
            now = time.time()
            if hit:
                if hits and abs(hits[-1][2] - hit[2]) >= 0.012:
                    hits = []                       # it moved
                hits.append((now, hit[1], hit[2]))
                if len(hits) >= 3 and now - hits[0][0] > 0.7 or len(hits) == 2 and now - hits[0][0] > 1.0:
                    return hit[1:]
            if now >= end + (5 if hits else 0):     # seen, but not often enough yet: a bit longer
                return None
            time.sleep(0.2)
        return None

    def say_to(self, pattern, wait=10, pause=1.0):
        """Click the line of a conversation that matches. False if it never shows."""
        spot = self.steady(pattern, wait)
        if not spot or self.interrupted() == "stop":
            return False
        self._click(spot)
        time.sleep(pause)
        return True

    def merlin(self):
        """Refill the Luck and Lure boosts that are due (5,000 C$ per half hour, up to 8 hours
        each). Buys nothing else. Standing at Merlin, where the Mystic Mirror goes.
        Each boost gets a conversation of its own, and is only noted once it was bought.
        If one can't be bought, he is left alone for an hour: fishing works without boosts."""
        done, missed = [], False
        self.set_zoom()
        names = self.buffs_wanted()
        if names:                                   # the walk is long: fill up the other one too
            names = self.buffs_wanted(TOP_UP_HOURS)
        for name in names:
            for _ in range(3):
                self.face(MERLIN_FACING)
                step = self.buy_boost(name)
                if step is None:
                    done.append(name)
                    self.save_buff(name, time.time())
                    break
                seen = " | ".join(t for t, _, _ in self.read(MERLIN_TALK))
                print("   %s boost: no '%s' in: %s" % (name, step, seen[:300]), flush=True)
                if self.say_to(r"never\s?mind|see you\b", 8):
                    self.shop_open(4)               # after an offer he shows his list again
                if self.interrupted() == "stop":
                    return done
            else:
                missed = True
        if missed:
            self.boost_rest = time.time() + 3600
            print("   couldn't buy every boost, fishing without and trying again in an hour", flush=True)
        return done

    def shop_open(self, wait):
        """Is his list of boosts on the screen, within `wait` seconds?"""
        end = time.time() + wait
        while self.interrupted() != "stop":
            if self.find(r"b[o0]{2}st", ANSWERS) and not self.find(r"\bdeal\b", MERLIN_TALK):
                return True
            if time.time() >= end:
                return False
            time.sleep(0.3)
        return False

    def offer(self, name, wait=8):
        """Which offer Merlin is making: True if it is this boost for 5,000, False if it is
        anything else, None if none shows. Two looks have to agree. The boost's name fades while
        the price is still being spelled out, and it can be gone before "Deal" shows, so what
        earlier looks at the offer read counts too."""
        end, was, heard = time.time() + wait, None, ""
        while time.time() < end and self.interrupted() != "stop":
            words = [t for t, _, _ in self.read(MERLIN_TALK)]
            text = " ".join(words)
            heard += " " + (text if re.search(r"\bdeal\b", text, re.I) else offered(words))
            now = is_offer(heard, name)
            if now is not None and now == was:
                return now
            was = now
            time.sleep(0.1)
        print("   heard at Merlin: %s" % heard[:400], flush=True)
        return None

    def buy_boost(self, name):
        """None once bought, else the line of the conversation that didn't show. "Deal" is only
        pressed when the offer on the screen is this boost, never for the mirror or a relic."""
        line = BOOST_WORDS[name] + r"\W*b[o0]{2}"
        if not self.shop_open(0):
            self.press("e", 0.1)                    # else his list is still open
            if not self.say_to(r"see your sh") and not self.shop_open(2):
                return "see your shop"
        for _ in range(2):                          # too close, his list runs off the screen
            if self.find(r"never\s?mind", ANSWERS) or self.interrupted():
                break
            self.press("o", 0.3)
            time.sleep(0.6)
        if not self.say_to(line, pause=0) and not self.say_to(lambda words: beside(words, name), pause=0):
            return "temporary %s" % name
        right = self.offer(name)
        if not right:
            return "5,000" if right is None else "%s offer (another one opened)" % name
        if not self.say_to(r"\bdeal\b"):
            return "deal"
        if not self.say_to(r"entire\s?st|your entire"):
            return "entire stock"
        self.say_to(r"never\s?mind|see you\b", 6)
        time.sleep(1.0)
        return None

    def to_railing(self):
        return self.stand_at(RAILING[0], 131, RAILING[1], HOME_FACING, 110, 150)

    def stand_at(self, *how):
        return self.on_foot(self.stand_, *how)

    def stand_(self, x, y, z, facing, low, high):
        """Stand on one spot just behind the railing, looking at the water. Further back a short
        cast lands on the planks; walking on without the GPS can end in the sea.
        self.astray says whether the GPS clearly showed another place (not just unreadable)."""
        good, here, self.here = False, self.here, None
        self.astray, self.askew = False, 0
        if self.hold_slot("gps") or self.take("gps"):
            last, unread, far = (here if self.soft and here else (x, y, z)), 0, 0
            way, took, was, still = 0, 0.0, None, 0
            for _ in range(44 if self.dots_ok else 16):
                if self.interrupted() == "stop":
                    return False
                time.sleep(0.25)
                box = self.can_reach(last, way, took, min(40, 8 + 4 * unread)) if self.soft and here else None
                pos = self.near_gps(last, low, high, box)
                if pos is None:
                    unread += 1
                    if unread > (20 if self.dots_ok else 8 if self.soft else 4):
                        break
                    self.press("right", 0.12)
                    continue
                dx, dz = x - pos[0], z - pos[2]
                dist = math.hypot(dx, dz)
                self.wet = pos[1] < SWIM_BELOW <= y
                if pos[1] < min(SWIM_BELOW, y - 5) or dist > 40:
                    far += 1                        # in the water, somewhere else, or misread
                    if far > 2:
                        self.astray = True
                        break
                    continue
                last = pos
                if self.soft:
                    print("   at the railing: (%d, %d, %d), %d studs off" % (pos[0], pos[1], pos[2], dist), flush=True)
                if dist < (4 if self.blurry else 3 if (x, z) == RAILING else 2):
                    good = True
                    break
                still = still + 1 if was and math.hypot(pos[0] - was[0], pos[2] - was[2]) < 0.7 else 0
                was = pos
                if still >= 2:                      # a crate or a chair in the way: around it, no jumping
                    self.press("a" if still % 2 else "d", 0.25)
                way, took = bearing(dx, dz), max(0.04, min(0.4, (dist - 0.5) / 27.0))
                turned = self.turn_to(way)
                if self.lost_direction(turned, way):
                    self.astray = True              # not to be taken for "nearly there"
                    break
                if turned:
                    self.press("w", took)
                else:
                    took, was = 0.0, None
        if self.turn_to(facing) or self.turn_to(facing):
            self.press("w", 0.05)                   # the character only turns when it steps
        elif self.interrupted() != "stop":
            good, self.astray, self.why = False, True, "it couldn't turn the right way"
        self.hold_rod()
        return good

    @staticmethod
    def buff_times():
        """When each boost was last bought: {"luck": seconds, "lure": seconds}."""
        try:
            with open(BUFFS_PATH) as f:
                times = json.load(f)
            return {k: float(times.get(k, times.get("bought", 0))) for k in ("luck", "lure")}
        except (OSError, ValueError, AttributeError, TypeError):
            return {"luck": 0.0, "lure": 0.0}

    def buffs_wanted(self, hours=BUFF_HOURS):
        try:                                        # can be switched off in the app's settings
            with open(SETTINGS_PATH) as f:
                if not json.load(f).get("boosts", True):
                    return []
        except (OSError, ValueError, AttributeError):
            pass
        times = self.buff_times()
        return [k for k in ("luck", "lure") if time.time() - times[k] > hours * 3600]

    def save_buff(self, name, when):
        times = self.buff_times()
        times[name] = when
        with open(BUFFS_PATH, "w") as f:
            json.dump(times, f)

    def check_buffs(self):
        """Look at the icons at the bottom left which of Merlin's boosts are on and how long they
        last, also ones bought by hand or on another Mac, and set the timer for the next visit.
        If the icons can't be read, what it remembers stays."""
        seen, icon, looks = {"luck": [], "lure": []}, {"luck": 0, "lure": 0}, 0
        for turn in range(4):
            if self.interrupted() == "stop":
                return
            if turn:
                time.sleep(0.7)
            got = buffs_in(self.read(BUFF_ICONS, 2))
            if got is None:
                continue
            looks += 1
            hints = {k: [t + 8 * 3600 - time.time()] for k, t in self.buff_times().items()}
            hints["lure"] += got["luck"]            # both are usually bought together
            for name, times in got.items():
                icon[name] += bool(times)
                times = [t for t in times if t is not None]
                if times:                           # a potion can show the same icon: which is Merlin's?
                    near = [t for h in hints[name] for t in times if h is not None and abs(t - h) < 1200]
                    seen[name].append(near[0] if near else max(times))
            if looks >= 3:
                break
        if looks < 2:
            print("   buff icons not readable, going by the last purchase", flush=True)
            return
        said = []
        for name in ("luck", "lure"):
            if seen[name]:
                left = sorted(seen[name])[len(seen[name]) // 2]
                self.save_buff(name, time.time() - (8 * 3600 - left))
                said.append("%s %d h %02d min left" % (name, left // 3600, left % 3600 // 60))
            elif icon[name]:                        # it is on, but the time isn't clear: look again later
                again = time.time() - BUFF_HOURS * 3600 + 1800
                self.save_buff(name, max(self.buff_times()[name], again))
                said.append("%s is on" % name)
            else:
                self.save_buff(name, 0.0)
                said.append("%s is off" % name)
        print("   Merlin buffs: " + ", ".join(said), flush=True)

    def buffs_due(self):
        return time.time() > self.boost_rest and bool(self.buffs_wanted())

    def home(self):
        """To Merlin with the Mystic Mirror (refilling the boosts when due), then down to the
        harbour deck, facing the water, rod in hand."""
        tries, self.why = 6, ""
        for again in range(tries):
            if again == 3 and not self.free_keys():     # something is odd: start clean
                break
            if not self.mystic_up(again):
                self.why = "the Mystic Mirror didn't work"
                continue
            self.wet = False
            if self.buffs_due():
                self.check_buffs()                  # maybe you bought them yourself
            if self.buffs_due():
                print("   boosts bought: %s" % (", ".join(self.merlin()) or "none"), flush=True)
            self.set_zoom()
            # After a fall it looks where it really stands instead of taking it for granted.
            trail = self.walk(HOME_TRAIL, start=None if again and self.dots_ok else MERLIN, dry=True)
            if not self.walked and trail and self.dots_ok and trail[-1][1] < SWIM_BELOW \
                    and math.hypot(trail[-1][0] - FOOT[0], trail[-1][2] - FOOT[1]) < 90 and self.interrupted() != "stop":
                print("   next to the deck, going back to where it can climb up", flush=True)
                trail = self.walk([FOOT, HOME_TRAIL[-1]], near=6, limit=20, dry=True)
            if self.walked:
                if trail and trail[-1][1] < SWIM_BELOW - (4 if self.soft else 0) and again < tries - 1 and self.interrupted() != "stop":
                    print("   landed in the water next to the deck, going again", flush=True)
                    self.why = "it fell into the water"
                    continue
                ok = self.to_railing()
                if not ok and self.astray and self.interrupted() != "stop":
                    self.why = self.why or "it ended up somewhere else than the deck"
                    if again < tries - 1:
                        print("   not on the deck, going again", flush=True)
                        continue
                elif not ok and self.soft:          # the last steps can't be measured there, but
                    low = [p[1] for p in trail[-3:]]        # the deck is far below Merlin's hill
                    ok = len(low) == 3 and sorted(low)[1] < 150
                held = self.hold_rod() or self.hold_rod()
                if not (ok and held):
                    print("   facing %s, rod out: %s" % (self.heading(), held), flush=True)
                return ok and held
        return False

    def whistle(self, tab, place):
        if not self.open_with(WHISTLE_KEY, r"traveler.?s whistle"):
            return False
        ok, hit = False, self.find(re.escape(tab), (0.78, 0.25, 0.22, 0.65))
        if hit:
            self._click(hit[1:])
            time.sleep(1.0)
            panel = (0.19, 0.25, 0.62, 0.52)
            words = self.read(panel)
            # the shortest text with the name in it: another place's name may contain this one
            name = min((w for w in words if re.search(re.escape(place), w[0], re.I)), key=lambda w: len(w[0]), default=None)
            go = name and next((w for w in words if re.search(r"teleport\]?$", w[0], re.I) and w[2] > 0.6
                                and abs(w[1] - name[1]) < 0.06), None)
            if go:
                self._click(go[1:])
                time.sleep(4)
                ok = True
            else:
                print("   %s: %s" % (place, "locked from here" if name else "not in this tab"), flush=True)
        close = (0.8, 0.249)
        if self.find(r"traveler.?s whistle", (0.19, 0.2, 0.62, 0.15)):
            self._click(close)
            time.sleep(0.6)
        return ok

    @staticmethod
    def spawn_button(words, boat=BOAT):
        """(how far below the boat's name, the nearest Spawn button there). None if there is none."""
        name = next((w for w in words if boat.lower() in w[0].lower()), None)
        below = [(w[2] - name[2], w) for w in words
                 if name and w[2] > name[2] and re.search(r"^\W*spawn\W*$", w[0], re.I)]
        return min(below, key=lambda q: q[0]) if below else None

    def boat(self):
        """Spawn the boat (needs the spawn-boats-anywhere pass); the game seats you in it."""
        if self.seated():
            return True
        if not self.take("boats"):
            return False
        self._click(fm.OPEN_WATER)
        if not self.wait_for(r"despawn", 5):
            print("   the boat list didn't open", flush=True)
            return False
        words, spawn = [], None
        for zoom in (1, 2):                         # its own button may go unread once: then the next one's looks right
            words = self.read((0.33, 0.2, 0.34, 0.65), zoom) or words
            found = self.spawn_button(words)
            if found and (spawn is None or found[0] < spawn[0] - 0.01):
                spawn = found
        spawn = spawn and spawn[1]
        if not spawn:
            print("   no %s in the boat list: %s" % (BOAT, [w[0] for w in words][:12]), flush=True)
            return False
        self._click(spawn[1:])
        end = time.time() + 6
        while time.time() < end and not self.interrupted():
            if self.seated():
                return True
            time.sleep(0.3)
        print("   on screen: %s" % [w[0] for w in self.read((0.3, 0.1, 0.4, 0.75))][:12], flush=True)
        return False

    def sit(self):
        """Back into the boat's seat after standing up in it."""
        for _ in range(2):
            if self.seated():
                return True
            self.press("e", 0.8)
            time.sleep(1.0)
        return self.seated()

    def board(self):
        """Seated in the boat with the GPS showing. Never set off without both."""
        if not (self.seated() or self.boat()):
            return False
        if self.gps() is None:                      # the GPS has to be taken out standing up
            if not (self.take("gps") and self.sit()):
                print("   I couldn't sit down with the GPS out", flush=True)
                return False
        return self.seated() and self.gps() is not None

    # --- driving
    def fix(self, prev, prev_t):
        """A GPS reading that makes sense after `prev`. A big jump has to be read twice."""
        def far(p, q, t):
            return math.hypot(p[0] - q[0], p[2] - q[2]) > 350 * t + 60
        a, t = self.gps(), time.time()
        if a is None or not far(a, prev, t - prev_t):
            return a
        b = self.gps()
        return b if b and (not far(b, prev, time.time() - prev_t) or not far(b, a, time.time() - t)) else None

    def point(self, target, pos, rate):
        """Before moving, turn the boat towards the target (the camera follows the boat).
        False if the direction can't be read at all."""
        seen = False
        for _ in range(5):
            have = self.heading()
            if have is None:
                if self.interrupted():
                    break
                self.press("d", 0.15)               # something behind the compass: look a bit further round
                time.sleep(0.6)
                continue
            seen = True
            err = turn_error(bearing(target[0] - pos[0], target[1] - pos[2]), have)
            if abs(err) < 10:
                break
            self.press("d" if err > 0 else "a", min(abs(err) / rate, 1.5))
            time.sleep(1.2)
        return seen

    def remember_bump(self, x, z):
        bumps = load_bumps()
        if all(math.hypot(x - b[0], z - b[1]) > 60 for b in bumps):
            with open(BUMPS_PATH, "w") as f:
                json.dump(bumps + [(round(x), round(z))], f)

    def forget_bump(self, bumps, a, b):
        """The boat just went from a to b: whatever it bumped into there before isn't there any more."""
        gone = [p for p in bumps if off_line(p[:2], (a[0], a[2]), (b[0], b[2]))[0] < 18]
        if gone:
            bumps[:] = [p for p in bumps if p not in gone]
            left = [p for p in load_bumps() if all(math.hypot(p[0] - g[0], p[1] - g[1]) > 2 for g in gone)]
            with open(BUMPS_PATH, "w") as f:
                json.dump(left, f)
            print("   the way is free again at %s" % ", ".join("%d, %d" % g[:2] for g in gone), flush=True)

    def signs(self):
        """[(place, x, metres or None)]: the island names the game shows out at sea. They stand in
        the direction of the island; the one ahead also says how far it is."""
        out = []
        for text, x, _ in self.read((0.0, 0.1, 1.0, 0.5)):
            got = sign_place(text)
            if got:
                out.append((got[0], x, got[1]))
        return out

    def sail(self, place, limit=600, near=190):
        """Drive to an island by its sign, for when the GPS can't be read. True once it is there."""
        aspect = self.win[2] / float(self.win[3])
        end, lost, best, slow, far = time.time() + limit, 0, None, 0, None
        print("   the GPS can't be read, steering by the sign for %s" % place.title(), flush=True)
        try:
            while time.time() < end and not self.interrupted():
                mine = next((s for s in self.signs() if s[0] == place), None)
                if not mine:
                    self.key("w", False)
                    lost += 1
                    if lost >= 3 and far is not None and far < near * 2.5:  # the sign goes away right by the island
                        return True
                    if lost > 34:
                        print("   no sign for %s in sight" % place.title(), flush=True)
                        return False
                    if lost > 3:                    # once can be a misread: only then look around
                        self.press("d", 0.45)
                    time.sleep(0.5)
                    continue
                lost, err = 0, sign_angle(mine[1], aspect)
                if far is not None and far < near * 2.5 and abs(err) > 30:
                    return True                     # already passing it
                if mine[2] is not None:
                    far = mine[2]
                    if far <= near:
                        return True
                    slow = slow + 1 if best is not None and far > best - 15 else 0
                    best = far if best is None else min(best, far)
                    if slow >= 4:                   # not getting closer: around whatever it is
                        self.key("w", False)
                        self.press("s", 2.0)
                        self.press("d", 0.6)
                        self.press("w", 3.0)
                        best, slow = None, 0
                        continue
                self.key("w", abs(err) < 50)
                if abs(err) > 5:
                    self.press("d" if err > 0 else "a", min(abs(err) / 84.0, 1.0))
                time.sleep(0.5)
        finally:
            self.release_all()
            self.press("s", 1.0)                    # brake
        return False

    def goto(self, tx, tz):
        """Drive the boat to X, Z. The GPS has to be showing. Returns the last position."""
        pos = None
        for _ in range(4):                          # a fast boat can slide past: come back
            self.arrived = False
            pos = self.drive(tx, tz)
            if not pos or not self.arrived or math.hypot(tx - pos[0], tz - pos[2]) < 250:
                break
        return pos

    def drive(self, tx, tz, near=120, limit=600):
        start = last_print = time.time()
        pos = next((p for p in (self.gps() for _ in range(6)) if p), None)
        if not pos:
            print("   I can't read the GPS.", flush=True)
            self.why = "the GPS couldn't be read"
            return None
        bumps = load_bumps()

        def plan(p):
            way = route((p[0], p[2]), (tx, tz), bumps)
            if math.hypot(p[0] - HOME_SPOT[0], p[2] - HOME_SPOT[1]) < 200:
                way = [HOME_EXIT] + route(HOME_EXIT, (tx, tz), bumps)   # the one clear way out
            print("   route: " + " > ".join("%d, %d" % w for w in way), flush=True)
            return way
        way = plan(pos)
        speed = 0.0
        rate, misses, stuck, slow = 84.0, 0, 0, False     # rate: degrees per second of A or D
        cut = 200                                   # this close to a corner it heads for the next one
        shores = 0                                  # how often the shore of the place itself stopped it
        if not self.point(way[0], pos, rate):       # never set off without knowing where to
            print("   I can't read the direction, so the boat stays here", flush=True)
            self.why = "the direction couldn't be read"
            return None
        pos_t = ref_t = time.time()
        ref = pos
        try:
            while time.time() - start < limit and not self.interrupted():
                if math.hypot(tx - pos[0], tz - pos[2]) < near:
                    self.arrived = True
                    break
                while len(way) > 1 and math.hypot(way[0][0] - pos[0], way[0][1] - pos[2]) < cut:
                    way.pop(0)
                gx, gz = way[0]
                self.key("w", not slow)
                time.sleep(0.05)
                new = self.fix(pos, pos_t)
                now = time.time()
                if new is None:
                    misses += 1
                    if misses == 2:                 # never race on without knowing where we are
                        self.key("w", False)
                        slow = True
                        print("   can't place myself near %d, %d (read %s, saw %r)"
                              % (pos[0], pos[2], self.gps(), getattr(self, "unread", "")), flush=True)
                    if misses > 25:
                        print("   I lost the GPS.", flush=True)
                        self.why = "the GPS couldn't be read"
                        break
                    continue
                if 4 < math.hypot(new[0] - pos[0], new[2] - pos[2]) < 260 and bumps:
                    self.forget_bump(bumps, pos, new)
                misses, pos, pos_t = 0, new, now
                dx, dz = pos[0] - ref[0], pos[2] - ref[2]
                moved, dt = math.hypot(dx, dz), now - ref_t
                speed = moved / max(dt, 0.01)
                dist = math.hypot(tx - pos[0], tz - pos[2])
                slow = dist < near + speed * 1.2 and speed > 60
                if now - last_print > 5:
                    last_print = now
                    print("   at %d, %d  %d to go, %d s/s" % (pos[0], pos[2], dist, speed), flush=True)
                if moved > 20:
                    err = turn_error(bearing(gx - pos[0], gz - pos[2]), bearing(dx, dz))
                    if abs(err) > 6:
                        self.press("d" if err > 0 else "a", min(abs(err) / rate, 1.2))
                        time.sleep(0.25)            # let the boat follow before measuring again
                        new = self.fix(pos, pos_t)
                        if new:
                            pos, pos_t = new, time.time()
                    ref, ref_t = pos, pos_t
                elif dt > 3 and not slow:
                    if dist < 400:                  # shore or rocks right by the place
                        shores += 1
                        if dist < 170 or shores > 3:        # close enough, or as close as it gets
                            self.arrived = True
                            break
                        print("   the shore stops the boat %d studs away, trying another side" % dist, flush=True)
                        self.key("w", False)
                        self.press("s", 2.5)
                        time.sleep(0.5)
                        pos = self.gps() or pos
                        way, cut = around((pos[0], pos[2]), (tx, tz)), 70
                        self.point(way[0], pos, rate)
                        pos = self.gps() or pos
                        ref, pos_t = pos, time.time()
                        ref_t = pos_t
                        continue
                    # Something is in the way: remember it, back out and plan around it.
                    stuck += 1
                    if stuck > 15:
                        print("   I can't get past this.", flush=True)
                        self.why = "the boat couldn't get past something"
                        break
                    self.key("w", False)
                    look = self.heading()
                    if look is None:
                        look = bearing(gx - pos[0], gz - pos[2])
                    hit = (pos[0] + 60 * math.sin(math.radians(look)), pos[2] - 60 * math.cos(math.radians(look)))
                    print("   bumped into something at %d, %d" % hit, flush=True)
                    if math.hypot(hit[0] - HOME_SPOT[0], hit[1] - HOME_SPOT[1]) > 200:
                        bumps.append(hit)
                        self.remember_bump(*hit)
                    self.press("s", 2.0 + 0.5 * (stuck % 3))
                    time.sleep(0.5)
                    pos = self.gps() or pos
                    way, cut = plan(pos), 200
                    self.point(way[0], pos, rate)
                    pos = self.gps() or pos
                    ref, pos_t = pos, time.time()
                    ref_t = pos_t
        finally:
            self.release_all()
        self.press("s", max(0.4, min(speed / 110.0, 2.0)))      # brake
        time.sleep(1.0)
        return self.fix(pos, pos_t) or pos


def main(argv):
    args = [a for a in argv[1:] if a != "--focus"]
    if not args:
        print(__doc__)
        return
    missing = fm.missing_permissions()
    if missing:
        print("Missing permission: %s" % ", ".join(missing))
        return
    cfg = fm.load_config()
    cfg["speak"] = False
    t = Traveler(cfg)
    if "--focus" in argv:
        fm.focus_roblox()
        fm.standard_window()
    if not t.refresh_window():
        print("Error: no Roblox window")
        return
    what, rest, ok = args[0].lower(), args[1:], None
    try:
        if what == "where":
            print("gps", t.gps())
        elif what == "read":
            t0 = time.time()
            for w in t.read():
                print("%.3f %.3f  %s" % (w[1], w[2], w[0]))
            print("%.2fs" % (time.time() - t0))
        elif what in ("sunstone", "mirror"):
            ok = t.mystic()
        elif what == "home":
            ok = t.home()
        elif what == "merlin":
            ok = t.mystic() and t.merlin() is not None and not t.buffs_due()
        elif what == "walk":
            nums = [float(v) for v in rest]
            print("   trail %s" % t.walk(list(zip(nums[::2], nums[1::2]))))
            ok = t.walked
        elif what == "face":
            ok = t.face(float(rest[0]))
            print("   facing", t.heading())
        elif what == "moosewood":
            ok = t.moosewood()
        elif what == "whistle":
            ok = t.whistle(rest[0], rest[1])
        elif what == "gps":
            ok = t.take("gps")
            print("   taken: %s, reads %s" % (ok, t.gps()))
        elif what == "boat":
            ok = t.boat()
        elif what == "goto":
            tx, tz = PLACES[rest[0].lower()] if len(rest) == 1 else (float(rest[0]), float(rest[1]))
            pos = t.goto(tx, tz) if t.board() else None
            ok = bool(pos) and math.hypot(tx - pos[0], tz - pos[2]) < 420
            print("   ended at %s" % (pos,))
        else:
            print(__doc__)
        if ok is not None:
            print(">> %s: %s" % (what, "done" if ok else "FAILED"), flush=True)
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        t.release_all()


if __name__ == "__main__":
    main(sys.argv)
