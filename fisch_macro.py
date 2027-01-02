#!/usr/bin/env python3
"""
Fisch auto-fishing macro for macOS (built for a 2017 MacBook Air).

It only looks at the screen and sends ordinary mouse/keyboard input, the same
as you would. It finds the Roblox window and the reel bar by itself, so it works
with any rod and any window size without setup.

Every prompt is printed AND spoken aloud (turn voice off from the menu).

Run with no arguments for the menu, or directly:
    python3 fisch_macro.py run                 fish until you stop it
    python3 fisch_macro.py run --goal 50       stop after 50 catches (masteries)
    python3 fisch_macro.py run --rod "Flimsy"  label catches in the log
    python3 fisch_macro.py appraise --goal 50  appraise the held fish 50 times (costs C$;
                                               needs the gamepass and an open inventory)
    python3 fisch_macro.py test                live detection readout, no clicking

Hotkeys (change them in fisch_config.json):
    F8   pause / resume
    F10  stop
    Moving the mouse into the TOP-LEFT corner of the screen also stops it.
It also pauses by itself whenever Roblox is not the app in front.

On a MacBook the F-keys need the fn key held, unless you turn on
System Settings > Keyboard > "Use F1, F2, etc. keys as standard function keys".
"""

import collections
import csv
import ctypes
import faulthandler
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time

try:
    import mss
    import mss.tools
    import objc
    import Quartz  # comes with pynput
    from pynput import keyboard, mouse
    _IMPORT_ERROR = None
except ImportError as exc:  # handled in main() so the pure functions stay importable
    _IMPORT_ERROR = exc

import fisch_sky

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "fisch_config.json")
LOG_PATH = os.path.join(HERE, "catch_log.csv")

DEFAULTS = {
    # Accessibility
    "speak": True,                 # read prompts and status aloud with macOS "say"
    "voice_rate": 190,             # words per minute
    "announce_each_catch": True,

    # Hotkeys: names like "f8", or a single character like "]"
    "hotkey_capture": "f6",
    "hotkey_pause": "f8",
    "hotkey_stop": "f10",
    "return_after_idle": 0,          # seconds; see come_back()

    # Casting
    "cast_hold_seconds": 0.2,      # how long to hold the mouse to charge the cast
    "bite_timeout_seconds": 40,    # recast if no reel appears in this time (less once it knows
                                   #   how fast this rod gets bites)
    "after_catch_wait_seconds": 0.5,   # grows by itself if casts right after a catch don't take
    "give_up_after_no_bites": 12,  # stop after this many casts in a row with no bite

    # Shaking. "auto": turn on Roblox UI navigation when a rod needs shaking and press
    #   Enter only while the Shake button is selected. "off": never shake.
    "shake_mode": "auto",
    "shake_toggle_after_seconds": 3.5,  # no reel and no Shake button seen this long -> toggle navigation
    "shake_interval_seconds": 0.15,

    # Reel minigame
    "bar_min_bright": 236,         # your bar's brightest channel is above this; tracks stay below
    "controller": "adaptive",      # "adaptive" (learns each rod) or "simple"
    "horizon_seconds": 0.35,       # how far ahead the adaptive controller plans
    "lookahead_seconds": 0.15,     # simple controller only
    "deadzone_px": 8,              # simple controller only
    "reel_lost_seconds": 0.7,      # reel is over once the bar is gone this long
    "reel_unsure_seconds": 2.5,    # ...or this long if it vanished with the progress bar part-full
    "catch_progress": 0.5,         # progress-bar fill at the end that counts as a catch

    # Stopping
    "goal": 0,                     # stop after this many catches (0 = never)
    "keep_sky": "",                # "aurora", "night" or "day": use totems to keep it that way
    "keep_surge": "",              # "sparkling" or "shiny": keep that totem's event going too
    "rod_name": "",                # label written to catch_log.csv

    # Found automatically and remembered (relative to the Roblox window)
    "reel_rel": None,
    "reel_proved": None,           # the same, once a fish was caught there: never searched for again
}

MAC_KEYCODES = {"enter": 36, "return": 36, "\\": 42, "1": 18, "space": 49, "delete": 51}  # US-layout virtual keycodes
MAC_KEYCODES.update(zip("asdfhgzxcvbqweryt", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17)))
MAC_KEYCODES.update({"2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25, "'": 39})
MAC_KEYCODES.update(zip("oupljknmi", (31, 32, 35, 37, 38, 40, 45, 46, 34)))
MAC_KEYCODES.update({"0": 29, "=": 24, "-": 27, ",": 43, ".": 47})
SHIFTED = {":": 41, "<": 43, ">": 47}               # typed with Shift, for the inventory's filters


# --------------------------------------------------------------------------- config

def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH) as f:
                saved = json.load(f)
            cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
        except (OSError, ValueError) as exc:
            print("Could not read %s (%s); using defaults." % (CONFIG_PATH, exc))
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w") as f:
        json.dump({k: v for k, v in cfg.items() if not k.startswith("_")}, f, indent=2)


# --------------------------------------------------------------------------- speech

_voice = None


def say(cfg, text):
    """Print a message and, if voice is on, speak it (interrupting older speech)."""
    global _voice
    print("\n>> " + text, flush=True)
    if not cfg.get("speak"):
        return
    if _voice is not None and _voice.poll() is None:
        _voice.terminate()
    try:
        _voice = subprocess.Popen(
            ["say", "-r", str(cfg.get("voice_rate", 190)), text],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def key_label(name):
    return name.upper() if len(name) > 1 else '"%s"' % name


# --------------------------------------------------------------------------- pure logic
#
# The Fisch reel, measured on two rods with different reel styles:
#   light style  track light grey/cyan (<= ~232), bar cream->white->cyan (>= 240),
#                fish marker = 4 px white core with a grey outline
#   dark style   track near-black, bar f1f1f1,
#                fish marker = 4 px slate core with a light outline
# Shared: the bar is the only very bright run on the row; the fish marker is a
# narrow uniform core with a contrasting outline that sits at the same x on every
# row of the bar; the progress bar is centred ~0.072 track-widths below.

ROW_OFF = 0.015      # marker rows above/below the centre row, in track widths
PROG_OFF = 0.072     # progress-bar row below the centre row, in track widths
PROG_HALF = 0.24     # half-width of the progress bar that is sampled, in track widths


def _largest_run(hits, gap):
    """Group sorted indexes into runs (gaps <= gap); return the widest (start, end)."""
    if not hits:
        return None
    best = None
    start = prev = hits[0]
    for i in hits[1:]:
        if i - prev > gap:
            if best is None or prev - start > best[1] - best[0]:
                best = (start, prev)
            start = i
        prev = i
    if best is None or prev - start > best[1] - best[0]:
        best = (start, prev)
    return best


def _px(rgb, w, x, y):
    k = (y * w + x) * 3
    return rgb[k], rgb[k + 1], rgb[k + 2]


def _row(rgb, w, y, x0=0, x1=None):
    x1 = w if x1 is None else x1
    base = (y * w) * 3
    return [(rgb[base + 3 * i], rgb[base + 3 * i + 1], rgb[base + 3 * i + 2]) for i in range(x0, x1)]


def _bright_hits(row, thresh):
    return [i for i, (r, g, b) in enumerate(row) if r >= thresh or g >= thresh or b >= thresh]


def _diff(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def marker_candidates(row, scale):
    """
    Narrow uniform cores (2-7 px at 1x) with a contrasting outline on both sides.
    Returns [(centre_index, core_colour)].
    """
    out = []
    n = len(row)
    lo, hi = 2 * scale, 7.5 * scale
    reach = max(2, int(round(3 * scale)))
    i = 1
    while i < n - 1:
        c0 = row[i]
        j = i
        while j + 1 < n and _diff(row[j + 1], c0) <= 24:
            j += 1
        width = j - i + 1
        if lo <= width <= hi and i - 1 - reach >= 0 and j + 1 + reach < n:
            core = sum(c0)
            fl, fr = row[i - 1], row[j + 1]
            dl, dr = sum(fl) - core, sum(fr) - core
            if abs(dl) >= 45 and abs(dr) >= 45 and (dl > 0) == (dr > 0):
                # the outline must be narrow: something different within `reach` px beyond it
                ok_l = any(_diff(row[i - 1 - k], fl) >= 30 for k in range(1, reach + 1))
                ok_r = any(_diff(row[j + 1 + k], fr) >= 30 for k in range(1, reach + 1))
                if ok_l and ok_r:
                    out.append(((i + j) / 2.0, c0))
        i = j + 1
    return out


def find_marker(rows, scale):
    """rows: 3 pixel rows through the bar. The fish marker is the candidate found at
    the same x (and same core colour) on every row. Returns the index or None."""
    cands = [marker_candidates(r, scale) for r in rows]
    tol = 2.5 * scale
    best = None
    for x0, col0 in cands[1]:              # the middle row is the reference
        ok = True
        for other in (cands[0], cands[2]):
            if not any(abs(x - x0) <= tol and _diff(col, col0) <= 60 for x, col in other):
                ok = False
                break
        if ok:
            best = x0 if best is None else best
    return best


class Reading(object):
    __slots__ = ("fish", "bar", "progress", "dim", "ink", "raw", "notes", "red", "dark", "sure", "ends", "aims", "item")

    def __init__(self, fish, bar, progress, dim=None):
        self.fish, self.bar, self.progress = fish, bar, progress
        self.ink = None           # see ink_fill()
        self.raw = None           # Duskwire: both edges as found, before the known width is used, how clear they
                                  # were, and how many marks looked like the fish
        self.notes, self.red = (), False    # see aria_strip()
        self.dark = None          # Remembrance's second fish, see pair_strip()
        self.sure, self.ends = 0, 0     # Noiseform: how many rows showed the fish; how many ends of the track were seen
        self.item = None          # Ollie Otter's item, see item_look()
        self.aims = None          # Noiseform: [(place, time), ...] where the bar has to be, in track widths
        self.dim = dim       # bar edges while it is dimmed, see dim_bar()


def dim_bar(row, scale, track_w):
    """
    Dark style only: while the fish is outside your bar, the bar turns from white to a
    dim red..green on the near-black, slightly blue track. Returns (start, end) or None.
    """
    warm = [i for i, (r, g, b) in enumerate(row) if 60 <= max(r, g) <= 200 and max(r, g) - b >= 10]
    run = _largest_run(warm, 12 * scale)
    if run is None or not 0.07 * track_w <= (run[1] - run[0]) / scale <= 0.92 * track_w:
        return None
    if len(warm) < 0.7 * (run[1] - run[0]):          # must be solid, apart from the arrows
        return None
    rest = row[:run[0]] + row[run[1] + 1:]
    dark = sum(1 for c in rest if max(c) <= 80)
    return run if rest and dark >= 0.6 * len(rest) else None


def _past_arrows(row, run, bright, scale):
    """The arrow drawn on the bar can cut its bright run short. Extend the run over it:
    another bright piece close by belongs to the bar if there is no dark track between."""
    reach = int(30 * scale)

    def grow(edge, step):
        while True:
            hit = None
            for k in range(1, reach):
                x = edge + step * k
                if not 0 <= x < len(row) or max(row[x]) <= 50:
                    break
                if min(row[x]) >= bright:
                    hit = x
            if hit is None:
                return edge
            edge = hit

    return grow(run[0], -1), grow(run[1], 1)


def slate_marker(rows, scale):
    """The fish marker by its own colour: a thin blue-grey line, visible on the white bar,
    the dimmed bar and the empty track alike. Same x on every row. Index or None."""
    def lines(row):
        out, start = [], None
        for i, (r, g, b) in enumerate(row + [(0, 0, 0)]):
            on = 45 <= r <= 95 and 12 <= b - r <= 40 and r <= g <= b
            if on and start is None:
                start = i
            elif not on and start is not None:
                if 2 * scale <= i - start <= 10 * scale:
                    out.append((start + i - 1) / 2.0)
                start = None
        return out

    found = [lines(r) for r in rows]
    hits = [x for x in found[0] if all(any(abs(x - y) <= 2.5 * scale for y in f) for f in found[1:])]
    return hits[0] if len(hits) == 1 else None


def ink_fill(row, bright):
    """
    The progress bar of the Random Rod is the other way round: light, and it fills up with
    black. Returns (how much of it is black from the left, vote): the vote is 1 if the bar
    looks like that, -1 if it is a normal one (white from the left), 0 if it doesn't show.
    """
    n = len(row)
    edge = max(2, n // 25)
    k = 0
    while k < n and max(row[k]) <= 48:
        k += 1
    vote = 0
    if edge <= k <= n - edge:
        rest = row[min(n - 1, k + 2):]              # a pixel or two of the edge is a mix
        if sum(1 for p in rest if min(p) >= 88) >= 0.9 * len(rest):
            vote = 1
    elif k == 0 and all(max(p) >= bright for p in row[:edge]) and all(max(p) < bright for p in row[-edge:]):
        vote = -1
    return k / float(n), vote


def analyze_strip(rgb, w, h, scale, left, rows, prog_row, bright, track_w, known=None):
    """
    rgb: strip covering the reel track (w px wide, h px tall).
    rows: [above, centre, below] pixel rows through the bar; prog_row: progress-bar row.
    known: how wide the bar was before. Dreambreaker draws black slashes across it, which
    leave two white pieces: together they are the bar if they span that width.
    Returns Reading(fish_x, (bar_left, bar_right), progress 0..1) in screen points.
    """
    mid = _row(rgb, w, rows[1])
    bar = None
    hits = _bright_hits(mid, bright)
    run = _largest_run(hits, 12 * scale)
    if run:
        run = _past_arrows(mid, run, bright, scale)
        if known and (run[1] - run[0]) / scale < 0.93 * known and \
                abs((hits[-1] - hits[0]) / scale - known) <= 0.04 * known:
            run = (hits[0], hits[-1])
        width = (run[1] - run[0]) / scale
        if 0.07 * track_w <= width <= 0.92 * track_w:
            bar = (left + run[0] / scale, left + run[1] / scale)

    dim = None
    if bar is None:
        run = dim_bar(mid, scale, track_w)
        if run:
            dim = (left + run[0] / scale, left + run[1] / scale)

    fish = None
    above, below = _row(rgb, w, rows[0]), _row(rgb, w, rows[2])
    idx = find_marker([above, mid, below], scale)
    if idx is None:
        idx = slate_marker([above, below], scale)     # the arrow can hide it on the middle row
    if idx is not None:
        fish = left + idx / scale

    progress = ink = None
    if 0 <= prog_row < h:
        cx = w / 2.0
        x0, x1 = int(cx - PROG_HALF * track_w * scale), int(cx + PROG_HALF * track_w * scale)
        prow = _row(rgb, w, prog_row, max(0, x0), min(w, x1))
        if prow:
            progress = len(_bright_hits(prow, bright)) / float(len(prow))
            if progress < 0.05:                     # some rods (Evil Pitchfork) fill it in dark red
                progress = max(progress, sum(1 for p in prow if p[0] >= 100 and p[0] >= 3 * p[1]
                                             and p[0] >= 3 * p[2]) / float(len(prow)))
            ink = ink_fill(prow, bright)
    rd = Reading(fish, bar, progress, dim)
    rd.ink = ink
    return rd


ITEM_UP, ITEM_WIDE = 0.0635, 0.112               # Ollie Otter's items: how high their meter is above the bar, how wide it is


def item_look(rgb, w, h, scale, left, y, track_w, bar, fish):
    """
    Ollie Otter's item on the reel: a picture standing on the track. As soon as the bar touches
    it, a small meter shows above it: orange on black, filling while the bar is over the item and
    slowly emptying without it. rgb: a strip that begins at screen x `left`; y: the pixel row of
    the bar's middle. Returns (x, how full the meter is, or None without a meter), or None.
    """
    wide, best = ITEM_WIDE * track_w * scale, None
    for up in (ITEM_UP, ITEM_UP + 0.004, ITEM_UP - 0.004):
        row_y = int(round(y - up * track_w * scale))
        if not 0 <= row_y < h:
            continue
        row, i = _row(rgb, w, row_y), 0
        over = _row(rgb, w, max(0, row_y - int(round(0.018 * track_w * scale))))

        def orange(k, more):                        # and not just the scenery, which goes on above it
            (r, g, b), q = row[k], over[k]
            return r >= 195 - more and 105 <= g <= r - 24 and r - b >= 48 - more and g - b >= 20 - more \
                and abs(r - q[0]) + abs(g - q[1]) + abs(b - q[2]) >= 40
        while i < w:
            if not orange(i, 0):
                i += 1
                continue
            j = i
            while j + 1 < w and orange(j + 1, 10):
                j += 1
            n, end = j - i + 1, int(i + wide)
            rest = row[j + 3:min(w, end - 1)]
            black = sum(1 for p in rest if max(p) <= 105)
            if 2 * scale <= n <= 1.12 * wide and (n >= 0.86 * wide or rest and black >= 0.8 * len(rest)):
                if best is None or n > best[1]:
                    best = (i, n)
            i = j + 1
    if best is not None:
        return left + (best[0] + wide / 2.0) / scale, min(1.0, best[1] / wide)
    if bar is None or fish is None:                 # it could be the fish itself
        return None
    a, b = (bar[0] - left) * scale - 3 * scale, (bar[1] - left) * scale + 3 * scale
    edge, lines = 0.012 * track_w * scale, []
    for off in (-0.012, 0.0, 0.012):
        lines.append(_row(rgb, w, min(h - 1, max(0, int(round(y + off * track_w * scale))))))
    out = [i for i in range(int(edge), int(w - edge)) if not a <= i <= b
           and (fish is None or abs(i - (fish - left) * scale) > 6 * scale)]
    if len(out) < 0.06 * w:
        return None
    base = sorted(max(lines[1][i]) for i in out)[len(out) // 3]
    if base > 110:                                  # not the dark track
        return None
    lit = [i for i in out if sum(1 for q in lines if max(q[i]) >= base + 45) >= 2]
    runs = []
    for i in lit:
        if runs and i - runs[-1][1] <= 4 * scale:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    runs = [q for q in runs if max(3 * scale, 0.022 * track_w * scale) <= q[1] - q[0] + 1 <= 0.16 * track_w * scale
            and sum(1 for i in lit if q[0] <= i <= q[1]) >= 0.7 * (q[1] - q[0] + 1)]
    if len(runs) != 1:
        return None
    x = (runs[0][0] + runs[0][1]) / 2.0
    return left + x / scale, None


def red_strip(rgb, w, h, scale, left, rows, prog_row, track_w):
    """
    Red style (Tryhard Rod): a dark brown track, the bar bright red with the fish inside and
    dark red without it, the fish marker a thin line of the darkest red. Read above and below
    the middle, where there are no arrows. Reading, or None if this isn't such a reel.
    """
    def red(p):
        return p[0] >= 2.1 * p[1] and p[0] - p[1] >= 32 and p[0] - p[2] >= 32

    def runs(row, test):
        out, start = [], None
        for i in range(len(row) + 1):
            on = i < len(row) and test(row[i])
            if on and start is None:
                start = i
            elif not on and start is not None:
                out.append((start, i - 1))
                start = None
        return out

    found = []
    for y in (rows[0], rows[2]):
        row = _row(rgb, w, y)
        pieces = runs(row, red)
        joined = []
        for a, b in pieces:                         # the marker's outline cuts the lit bar
            lit = 2.5 * sum(1 for p in row[a:b + 1] if p[0] >= 125) >= b - a + 1
            if joined and a - joined[-1][1] <= 4 * scale and lit and joined[-1][2]:
                joined[-1] = (joined[-1][0], b, True)
            else:
                joined.append((a, b, lit))
        if not joined:
            return None
        a, b, lit = max(joined, key=lambda r: r[1] - r[0])
        if not 0.07 * track_w <= (b - a) / scale <= 0.92 * track_w:
            return None
        rest = row[:a] + row[b + 1:]
        if sum(1 for p in rest if max(p) <= 100) < 0.75 * len(rest):
            return None
        if lit:
            marks = runs(row[a:b + 1], lambda p: p[0] <= 118)
            marks = [(m + a, n + a) for m, n in marks]
        else:
            marks = [(m, n) for m, n, _ in joined if (m, n) != (a, b)]
        marks = [(m + n) / 2.0 for m, n in marks if 2 * scale <= n - m + 1 <= 13 * scale]
        found.append((a, b, lit, marks))
    (a, b, lit, up), (a2, b2, lit2, down) = found
    if abs(a - a2) > 4 * scale or abs(b - b2) > 4 * scale or lit != lit2:
        return None
    same = [m for m in up if any(abs(m - n) <= 2.5 * scale for n in down)]
    fish = left + same[0] / scale if len(same) == 1 else None
    edges = (left + a / scale, left + b / scale)
    progress = None
    if 0 <= prog_row < h:
        cx = w / 2.0
        x0, x1 = max(0, int(cx - PROG_HALF * track_w * scale)), min(w, int(cx + PROG_HALF * track_w * scale))
        for y in range(max(0, prog_row - int(2 * scale)), prog_row + 1):       # it is only a few px high
            prow = _row(rgb, w, y, x0, x1)
            full = sum(1 for p in prow if p[0] >= 130 and p[0] - p[1] >= 80) / float(max(1, len(prow)))
            progress = max(progress or 0.0, full)
    return Reading(fish, edges if lit else None, progress, None if lit else edges)


DRAWN_NEAR = 26                                     # how far a point's brightness may be off
DRAWN_TABLES = {}


def drawn_marks(rgb, w, h, a, b, y, k, points):
    """How well a drawing fits at each column from a to b: 0 to 1. points: (dx, dy, green) at 402 px of track; k: the size here."""
    pad, n, rows, total = int(30 * k) + 2, b - a, {}, 0
    if n <= 0:
        return []
    count = 0
    for dx, dy, v in points:
        row = y + int(round(dy * k))
        if not 0 <= row < h:
            continue
        line = rows.get(row)
        if line is None:
            line = rows[row] = b"\0" * pad + rgb[(row * w + a) * 3 + 1:(row * w + b) * 3:3] + b"\0" * pad
        table = DRAWN_TABLES.get(v)
        if table is None:
            table = DRAWN_TABLES[v] = bytes(1 if abs(g - v) <= DRAWN_NEAR else 0 for g in range(256))
        at = pad + int(round(dx * k))
        total += int.from_bytes(line[at:at + n].translate(table), "little")     # all columns at once
        count += 1
        if count == 255:
            break
    return [c / float(count) for c in total.to_bytes(n + 1, "little")[:n]] if count >= 0.6 * len(points) else []


def drawn_ends(rgb, w, h, a, b, y, k, art, fish, track):
    """The bar by the two thin light lines at its ends, a known width apart."""
    lo, hi = art["rows"]
    rows = [r for r in range(int(round(y + lo * k)), int(round(y + hi * k)) + 1) if 0 <= r < h]
    side, n = max(2, int(round(3 * k))), b - a
    edge = [0] * n
    for r in rows:
        v = rgb[(r * w + a) * 3 + 1:(r * w + b) * 3:3]
        for i in range(side, n - side):
            if v[i] - v[i - side] >= 5 and v[i] - v[i + side] >= 5:
                edge[i] += 1
    edge = [max(edge[max(0, i - 1):i + 2]) / float(max(1, len(rows))) for i in range(n)]
    wide, best = art["bar"] * track, None
    for d in range(int(wide - 3 * k), int(wide + 3 * k) + 2):
        for i in range(0, n - d):
            p, q = edge[i], edge[i + d]
            if p + q >= 1.2 and min(p, q) >= 0.3 and (best is None or (p + q, -abs(d - wide)) > best[0]):
                best = ((p + q, -abs(d - wide)), i, i + d)
    # the marker hides a line it stands on; anything else has to be there nearly whole
    if best and all(edge[e] >= 0.7 or (fish is not None and abs(e - fish) <= 7 * k) for e in best[1:]):
        return best[1:]


def drawn_fill(rgb, w, h, a, b, y, k, art, fish):
    """The bar by its lighter colour, on a few rows above and below the shiny middle."""
    inset = int(round(12 * k))                      # the picture shows a little more than the track
    n, rows = b - a, [y + int(round(d * s * k)) for d in art["rows"] for s in (-1, 1)]
    lit = [0] * n
    table = bytes(1 if v >= art["fill"] else 0 for v in range(256))
    for r in rows:
        if not 0 <= r < h:
            return None
        for i, v in enumerate(rgb[(r * w + a) * 3 + 1:(r * w + b) * 3:3].translate(table)):
            lit[i] += v
    lit = [v * 3 >= 2 * len(rows) for v in lit]
    for i in range(n):
        if i < inset - 2 or i >= n - inset + 2:
            lit[i] = False
        elif fish is not None and abs(i - fish) <= 9 * k:
            lit[i] = None                           # the marker: says nothing
    best, i = None, 0
    while i < n:                                    # the longest stretch, small dark marks allowed
        if not lit[i]:
            i += 1
            continue
        j, last, dark = i, i, 0
        while j < n and dark <= 8 * k:
            if lit[j]:
                last, dark = j, 0
            elif lit[j] is False:
                dark += 1
            j += 1
        if best is None or last - i > best[1] - best[0] - 1:
            best = (i, last + 1)
        i = max(j, last + 1)
    if best is None:
        return None
    seen = [v for v in lit[best[0]:best[1]] if v is not None]
    rest = [v for v in lit[inset:best[0]] + lit[best[1]:n - inset] if v is not None]
    if 0.25 * n <= best[1] - best[0] <= 0.65 * n and sum(seen) >= 0.8 * len(seen) and sum(rest) <= 0.25 * len(rest):
        return best


def drawn_strip(rgb, w, h, scale, left, track, y, art):
    """
    Rods with a reel drawn just for them (Black Fairy: a guitar with a dagger for the fish): the fish
    is found by its drawing, the bar by the two thin light lines at its ends. art: see ART.
    left: screen x of the picture's edge; track: its ends on the screen; y: the row of the reel's middle.
    """
    tw = track[1] - track[0]
    k = scale * tw / 402.0
    a, b = max(0, int(round((track[0] - left) * scale - 12 * k))), min(w, int(round((track[1] - left) * scale + 12 * k)))
    marks = drawn_marks(rgb, w, h, a, b, y, k, art["fish"])
    fish = None
    if marks:
        top = max(marks)
        peak = marks.index(top)
        far = [m for i, m in enumerate(marks) if abs(i - peak) > 9 * k]
        if top >= 0.75 and top - max(far or [0]) >= 0.2:
            near = [i for i in range(max(0, peak - 3), min(len(marks), peak + 4)) if marks[i] >= top - 0.03]
            fish = left + (a + sum(near) / float(len(near)) + 0.5) / scale
    if "fill" in art:
        bar = drawn_fill(rgb, w, h, a, b, y, k, art, None if fish is None else (fish - left) * scale - a)
        bar = bar and (left + (a + bar[0]) / scale, left + (a + bar[1]) / scale)
    else:
        bar = drawn_ends(rgb, w, h, a, b, y, k, art, None if fish is None else (fish - left) * scale - a, tw * scale)
        bar = bar and (left + (a + bar[0] + 0.5) / scale, left + (a + bar[1] + 0.5) / scale)
    seen, (row, half) = [], art["progress"]
    mid = (track[0] + track[1]) / 2.0 - left
    x0, x1 = max(0, int((mid - half * tw) * scale)), min(w, int((mid + half * tw) * scale))
    ch, least = art.get("color", (1, 62))
    table = bytes(1 if v >= least else 0 for v in range(256))
    for r in range(int(round(y + (row - 2) * k)), min(h, int(round(y + (row + 2) * k)) + 1)):
        seg = rgb[(r * w + x0) * 3 + ch:(r * w + x1) * 3:3].translate(table)
        first = seg.find(1, 0, int(8 * k))
        end = seg.find(b"\0" * int(2 * k + 1), max(first, 0)) if first >= 0 else 0
        seen.append((len(seg) if end < 0 else end) / float(max(1, len(seg))))
    progress = sorted(seen)[len(seen) // 2] if seen else None       # one row may lie beside the line
    return Reading(fish, bar, progress, None)


# What drawn_strip() looks for, at 402 px of track. "fish": points of the marker (dx, dy from the reel's middle, green);
# "bar": its width in track widths; "rows": where its end lines are; "progress": row and half width; "tall": the picture.
ART = {
    "Noiseform": {"noise": True, "tall": (0.76, 0.1)},                      # see noise_strip(); the warning flashes high above
    "Blade Of Glorp": {"glow": True, "tall": (0.06, 0.08)},                 # see glow_strip()
    "Black Fairy": {"bar": 0.387, "rows": (-7, 8), "progress": (29, 0.274), "tall": (0.25, 0.1), "fish": (
        (-2, -88, 78), (0, -88, 51), (-4, -86, 72), (-2, -86, 96), (0, -86, 48), (2, -86, 51), (-6, -84, 83),
        (-4, -84, 70), (-2, -84, 65), (0, -84, 41), (2, -84, 39), (4, -84, 59), (-6, -82, 63), (-4, -82, 53),
        (-2, -82, 58), (0, -82, 43), (2, -82, 41), (4, -82, 43), (-6, -80, 54), (-4, -80, 34), (-2, -80, 62),
        (0, -80, 36), (2, -80, 31), (4, -80, 19), (6, -80, 57), (-10, -78, 102), (-8, -78, 106), (-6, -78, 55),
        (-4, -78, 46), (-2, -78, 62), (0, -78, 37), (2, -78, 30), (4, -78, 19), (6, -78, 36), (8, -78, 70),
        (-10, -76, 92), (-8, -76, 98), (-6, -76, 76), (-4, -76, 99), (-2, -76, 67), (0, -76, 39), (2, -76, 29),
        (4, -76, 17), (6, -76, 30), (8, -76, 47), (-10, -74, 103), (-8, -74, 78), (-6, -74, 36), (-4, -74, 53),
        (-2, -74, 63), (0, -74, 37), (2, -74, 32), (4, -74, 21), (6, -74, 29), (8, -74, 57), (-10, -72, 124),
        (-6, -72, 22), (-4, -72, 64), (-2, -72, 64), (0, -72, 34), (2, -72, 29), (4, -72, 20), (6, -72, 28),
        (8, -72, 84), (-10, -70, 144), (-6, -70, 20), (-4, -70, 53), (-2, -70, 67), (0, -70, 33), (2, -70, 35),
        (4, -70, 29), (6, -70, 45), (-8, -68, 113), (-6, -68, 47), (-4, -68, 52), (-2, -68, 75), (0, -68, 46),
        (2, -68, 42), (4, -68, 35), (-6, -66, 73), (-4, -66, 51), (-2, -66, 45), (0, -66, 37), (2, -66, 47),
        (4, -66, 53), (-6, -64, 109), (-4, -64, 77), (-2, -64, 42), (0, -64, 38), (2, -64, 38), (4, -64, 69),
        (-2, -62, 37), (0, -62, 42), (2, -62, 45), (-2, -60, 44), (0, -60, 33), (0, -46, 50), (0, -44, 43),
        (0, -42, 43), (0, -40, 23), (0, -38, 19), (0, -36, 19), (0, -34, 19), (0, -32, 19), (0, -30, 13),
        (-4, -26, 56), (-2, -26, 78), (0, -26, 111), (2, -26, 162), (4, -26, 137), (-4, -24, 58), (-2, -24, 97),
        (0, -24, 131), (2, -24, 168), (4, -24, 134), (-4, -22, 66), (-2, -22, 103), (0, -22, 141), (2, -22, 127),
        (4, -22, 127), (-4, -20, 68), (-2, -20, 96), (0, -20, 150), (2, -20, 122), (4, -20, 124), (-4, -18, 70),
        (-2, -18, 97), (0, -18, 140), (2, -18, 131), (4, -18, 129), (-4, -16, 73), (-2, -16, 108), (0, -16, 120),
        (2, -16, 129), (4, -16, 128), (-4, -14, 78), (-2, -14, 118), (0, -14, 99), (2, -14, 98), (4, -14, 123),
        (-4, -12, 81), (-2, -12, 109), (0, -12, 90), (2, -12, 89), (2, -8, 87), (2, -6, 85), (2, -2, 88),
        (2, 2, 76), (2, 4, 75))},
    "Halibut Harpoon": {"fill": 54, "rows": (3, 4, 5), "progress": (30, 0.274), "color": (2, 108), "tall": (0.25, 0.1), "fish": (
        (6, -39, 200), (8, -39, 184), (-4, -37, 6), (-2, -37, 43), (-4, -35, 29), (6, -35, 201), (0, -31, 247),
        (2, -31, 227), (-2, -29, 214), (0, -29, 218), (2, -29, 176), (-4, -27, 182), (0, -15, 32), (0, -13, 32),
        (-2, -11, 51), (0, -11, 23), (2, -11, 93), (0, -9, 10), (2, -9, 30), (0, -7, 8), (-2, -5, 31), (0, -5, 14),
        (2, -5, 51), (-2, -3, 28), (0, -3, 8), (2, -3, 47), (-2, -1, 25), (0, -1, 9), (2, -1, 25), (-2, 1, 25),
        (0, 1, 13), (2, 1, 19), (-2, 3, 19), (0, 3, 19), (2, 3, 38), (-2, 5, 27), (0, 5, 12), (2, 5, 39),
        (-2, 7, 15), (0, 7, 15), (2, 7, 21))},
}


def noise_strip(rgb, w, h, scale, left, track, y, last=None, spots={}):
    """
    Noiseform: a box with two arrows is the bar, a dark line with a glowing rim the fish. Three zones can lie
    on the track, each with a white sign: circle (green), triangle (black), square (grey).
    left: screen x of the picture's edge; track: its ends on the screen; y: the row of the reel's middle;
    last: (left end, width, how far it can have moved since) of the bar, in track widths; spots: {sign: x} of the zones seen before, on the screen.
    Returns (Reading, [(sign, x), ...] or None): the zones only if all three were seen.
    """
    tw = track[1] - track[0]
    k = scale * tw / 402.0
    a, b = max(0, int(round((track[0] - left) * scale - 7 * k))), min(w, int(round((track[1] - left) * scale + 7 * k)))
    n, rows = b - a, {}
    at = lambda i: left + (a + i) / scale

    def px(d, ch=1):
        r = min(h - 1, max(0, y + int(round(d * k))))
        if (r, ch) not in rows:
            rows[(r, ch)] = rgb[(r * w + a) * 3 + ch:(r * w + b) * 3:3]
        return rows[(r, ch)]
    # the fish: it reaches out above and below the track, where nothing else covers it
    rim, core = max(3, int(round(4 * k))), max(2, int(round(3 * k)))
    votes = {}
    for d in (-15, -13, -11, -9, 10, 12, 14, 16):
        v = px(d)
        dark = v.translate(NOISE_DARK)
        i = dark.find(b"\1\1")
        while i >= 0:
            j = i
            while j < n and dark[j]:
                j += 1
            low = min(v[i:j])
            i0, i1 = i, j                           # the line's own few points, without a dark background next to it
            while i0 < j and v[i0] > low + 16:
                i0 += 1
            while i1 > i0 + 1 and v[i1 - 1] > low + 16:
                i1 -= 1
            if i1 - i0 <= 6 * k and i0 >= rim and i1 + rim <= n and max(v[i0 - rim:i0]) >= low + 24 and max(v[i1:i1 + rim]) >= low + 24:
                c = int(round((i0 + i1 - 1) / 2.0))
                votes[c] = votes.get(c, 0) + 1
            i = dark.find(b"\1\1", j)
    fish, top = None, 0
    for c in votes:
        near = [q for q in range(c - 2, c + 3) if q in votes]
        total = sum(votes[q] for q in near)
        if total > top:
            top, fish = total, sum(q * votes[q] for q in near) / float(total)
    if top < 5:
        fish = None
    # the white line at each end of the track: without them there is no reel
    framed = 0
    for x in (track[0], track[1]):
        i, found = int(round((x - left) * scale)) - a, {}
        for d in (-6, -3, 0, 3, 6):
            v = px(d)
            for q in range(max(4, i - int(7 * k)), min(n - 4, i + int(8 * k) + 1)):
                if v[q] >= 85 and v[q] >= max(v[q - 1], v[q + 1]) - 12 and min(v[q - 3], v[q - 2]) <= v[q] - 35 and \
                        min(v[q + 2], v[q + 3]) <= v[q] - 35:
                    found[q] = found.get(q, 0) + 1
        q = max(found, key=found.get) if found else None
        if q is not None and found[q] >= 4:
            framed += 1
    # the zones: a white sign in the middle of each, itself with a small dark mark inside
    signs = []
    for d in (-2, -1, 0, 1, 2, 3, 4):
        white = bytes(x & z for x, z in zip(px(d, 0).translate(NOISE_WHITE), px(d, 2).translate(NOISE_WHITE)))
        i = white.find(1)
        while i >= 0:
            j = white.find(0, i)
            j = n if j < 0 else j
            while True:                             # step over that mark
                q = white.find(1, j, int(j + 4 * k) + 1) if j < n else -1
                if q < 0:
                    break
                j = white.find(0, q)
                j = n if j < 0 else j
            if 5 * k <= j - i <= 15 * k and white.count(1, i, j) >= 0.5 * (j - i):
                c = (i + j - 1) / 2.0
                for s in signs:
                    if abs(s[0] / s[1] - c) <= 3 * k:
                        s[0] += c
                        s[1] += 1
                        break
                else:
                    signs.append([c, 1])
            i = white.find(1, j)
    signs = sorted(s[0] / s[1] for s in signs if s[1] >= 3)
    zones = None
    known = [q for q in spots if any(abs((spots[q] - left) * scale - a - c) <= 4 * k for c in signs)]
    if len(known) >= 2:                             # they don't move, and the fish can hide one
        zones = sorted(spots.items())
    elif len(signs) == 3 and min(signs[1] - signs[0], signs[2] - signs[1]) >= 40 * k:
        look = []
        for c in signs:                             # how red and how green each zone is beside its sign
            r = g = m = 0
            for d in (-5, -2, 2, 5):
                for off in (-20, -17, -14, -11, 11, 14, 17, 20):
                    q = int(round(c + off * k))
                    if 0 <= q < n and (fish is None or abs(q - fish) > 7 * k):
                        r, g, m = r + px(d, 0)[q], g + px(d)[q], m + 1
            look.append((r / float(max(1, m)), g / float(max(1, m))))
        order = [0, 1, 2]
        square = max(order, key=lambda q: look[q][0])
        order.remove(square)
        circle = max(order, key=lambda q: look[q][1])
        order.remove(circle)
        zones = [("square", at(signs[square] + 0.5)), ("circle", at(signs[circle] + 0.5)), ("triangle", at(signs[order[0]] + 0.5))]
    # the bar: two thin black lines, a known width apart
    edge, rim_edge = {}, {}
    lines = (-9, -8, -5, -3, 0, 3, 5, 9, 10)
    for d in lines:
        outer = abs(d) >= 8                         # a zone doesn't reach that far
        v = px(d)
        dark = v.translate(NOISE_BLACK)
        i = dark.find(1, 3)
        while 0 <= i < n - 5:
            if dark[i + 1] or v[i + 1] <= v[i] + 25:
                low = min(v[i], v[i + 1]) + (12 if outer else 18)
                if (max if outer else min)(v[i - 2], v[i - 3]) >= low and max(v[i + 3], v[i + 4]) >= low:
                    edge[i] = edge.get(i, 0) + 1
                    if outer:
                        rim_edge[i] = rim_edge.get(i, 0) + 1
            i = dark.find(1, i + 1)
    peaks = []
    hidden = [(q[1] - left) * scale - a for q in zones] if zones else [(q - left) * scale - a for q in spots.values()]
    for i in sorted(edge):
        s = sum(edge.get(q, 0) for q in (i - 1, i, i + 1)) / float(len(lines))
        if any(abs(i - q) <= 26 * k for q in hidden):
            s = max(s, 0.225 * sum(rim_edge.get(q, 0) for q in (i - 1, i, i + 1)))
        s = min(1.0, s)
        if peaks and i - peaks[-1][0] <= 3:
            if s > peaks[-1][1]:
                peaks[-1] = (i, s)
        elif s >= 0.2:
            peaks.append((i, s))
    end0, end1 = (track[0] - left) * scale - a, (track[1] - left) * scale - a
    # at the very ends the bar's line is the track's own
    sure = 0.45 if last is not None and last[2] < 0.6 else 0.15
    ends = [(end0 - 3.0 * k, sure), (end1 + 2.0 * k, sure)]
    peaks = [p for p in peaks if (fish is None or abs(p[0] + 0.5 - fish) > 4 * k)
             and end0 + 5 * k < p[0] < end1 - 5 * k] + (ends if last is not None else [(-1, 0.0), (-1, 0.0)])
    away = lambda at: min(1.0, 0.5 * abs(at - last[0]) + 4.0 * max(0.0, abs(at - last[0]) - last[2]))
    best = None
    for p, sp in peaks:
        for q, sq in peaks:
            wide = (q - p) / (tw * scale)
            if not 0.07 <= wide <= 0.6 or sp + sq < 0.85 or max(sp, sq) < 0.5:
                continue
            s = sp + sq
            if last is not None:                    # a wrong zone makes it 0.72 times as wide
                s -= min(0.8, 25.0 * abs(wide - last[1]), 0.1 + 25.0 * abs(wide - 0.72 * last[1])) + \
                    away((p - end0) / (tw * scale))
            else:
                s -= min(0.5, 2.0 * abs(wide - 0.3))
            if best is None or s > best[0]:
                best = (s, p, q)
    if best is not None and best[0] < 0.6:
        best = None
    if best is None and last is not None and last[2] < 0.5:       # one end hidden: go by the other and the width
        wide = last[1] * tw * scale
        for p, sp in peaks[:-2]:
            for q in (p, p - wide):
                far = abs((q - end0) / (tw * scale) - last[0])
                if sp >= 0.55 and far < last[2] + 0.02 and end0 - 5 * k <= q <= end1 - wide + 5 * k and (best is None or sp - 3 * far > best[0]):
                    best = (sp - 3 * far, q, q + wide)
    bar = None if best is None else (at(best[1] + 1), at(best[2] + 1))
    # the progress line
    mid, half = (track[0] + track[1]) / 2.0 - left, 0.274 * tw
    x0, x1, seen = max(0, int((mid - half) * scale)), min(w, int((mid + half) * scale)), []
    for d in (28, 29, 30):
        r = min(h - 1, y + int(round(d * k)))
        seg = rgb[(r * w + x0) * 3 + 1:(r * w + x1) * 3:3].translate(NOISE_LINE)
        first = seg.find(1, 0, int(8 * k) + 1)
        end = seg.find(b"\0" * int(2 * k + 1), max(first, 0)) if first >= 0 else 0
        seen.append((len(seg) if end < 0 else end) / float(max(1, len(seg))))
    fish = None if fish is None else at(fish + 0.5)
    rd = Reading(fish, bar, sorted(seen)[1], None)
    rd.sure, rd.ends = top, framed
    return rd, zones


def noise_row(rgb, w, h, scale, left, track, y):
    """The row of the reel's middle, found by the light line at the track's right end, near row y. None if it isn't there."""
    k = scale * (track[1] - track[0]) / 402.0
    x = (track[1] - left) * scale
    best = None
    for i in range(max(3, int(x - 6 * k)), min(w - 4, int(x + 8 * k) + 1)):
        col = [rgb[(r * w + i) * 3 + 1] for r in range(h)]
        side = [min(rgb[(r * w + i - 3) * 3 + 1], rgb[(r * w + i + 3) * 3 + 1]) for r in range(h)]
        run = None
        for r in range(h + 1):
            on = r < h and col[r] >= 85 and side[r] <= col[r] - 35
            if on and run is None:
                run = r
            elif not on and run is not None:
                if 12 * k <= r - run <= 24 * k and abs((r + run - 1) / 2.0 - y) <= 16 * k:
                    q = (sum(col[run:r]) / float(r - run), (r + run - 1) / 2.0)
                    best = max(best, q) if best else q
                run = None
    return best and int(round(best[1]))


# Noiseform's warning, 402 px of track wide: points just inside and just outside of each sign's outline, from its middle.
def _noise_outline():
    out = {"circle": [], "square": [], "triangle": []}
    for i in range(24):
        c, s = math.cos(i * math.pi / 12), math.sin(i * math.pi / 12)
        out["circle"].append(((84 * c, 84 * s), (94 * c, 94 * s)))
    for q in range(-65, 66, 26):
        out["square"] += [((q, -83), (q, -94)), ((q, 83), (q, 94)), ((-83, q), (-94, q)), ((83, q), (94, q))]
        out["triangle"].append(((q, 80), (q, 92)))
    for i in range(1, 8):                           # its slanted sides, from (0, -83) to (93, 85)
        x, y = 93 * (0.1 + 0.1 * i), -83 + 168 * (0.1 + 0.1 * i)
        for side in (-1, 1):
            out["triangle"].append(((side * (x - 5), y + 3), (side * (x + 6), y - 3)))
    return out


NOISE_SIGNS = _noise_outline()


def noise_sign(rgb, w, h, scale, mx, my, tw):
    """Noiseform: which big sign flashes above the reel, or None. mx, my: its middle in the picture."""
    k = scale * tw / 402.0

    def at(p):
        x, y = int(round(mx + p[0] * k)), int(round(my + p[1] * k))
        if 0 <= x < w and 0 <= y < h:
            return rgb[(y * w + x) * 3:(y * w + x) * 3 + 3]
    best = None
    for name, pairs in NOISE_SIGNS.items():
        hits = seen = 0
        for p, q in pairs:
            a, b = at(p), at(q)
            if not a or not b:
                continue
            seen += 1
            if name == "circle":
                hits += (a[1] - a[0]) - (b[1] - b[0]) >= 12 and a[1] - b[1] >= 5
            elif name == "square":
                hits += min(a[i] - b[i] for i in range(3)) >= 9
            else:
                hits += max(a[i] - b[i] for i in range(3)) <= -5 and max(a) <= 110
        if seen >= 12 and hits >= 0.8 * seen and (best is None or hits / float(seen) > best[1]):
            best = (name, hits / float(seen))
    return best and best[0]


NOISE_DARK = bytes(1 if v <= 128 else 0 for v in range(256))
NOISE_BLACK = bytes(1 if v <= 62 else 0 for v in range(256))
NOISE_WHITE = bytes(1 if v >= 150 else 0 for v in range(256))
NOISE_LINE = bytes(1 if v >= 125 else 0 for v in range(256))


def glow_strip(rgb, w, h, scale, left, track, y, search=0):
    """
    Blade Of Glorp: the bar is bright green while the fish is inside, and dark and see-through with
    two green arrows without it; its laser makes the bar a third as wide for a moment. The fish marker
    is a dark line with a light rim that reaches out below the bar.
    left: screen x of the picture's edge; track: its ends on the screen; y: the row of the reel's middle;
    search: look for a lit bar up to so many rows higher and lower first.
    Returns (Reading, y).
    """
    tw = track[1] - track[0]
    k = scale * tw / 402.0
    a, b = max(0, int(round((track[0] - left) * scale))), min(w, int(round((track[1] - left) * scale)))
    n = b - a
    step = max(1, int(round(k)))
    px = lambda row, ch: rgb[(row * w + a) * 3 + ch:(row * w + b) * 3:3]
    off = lambda d: min(h - 1, max(0, y + int(round(d * k))))

    def lit_run(row):
        r, g, bl = px(row, 0), px(row, 1), px(row, 2)
        on = [i for i in range(0, n, step) if g[i] >= 180 and g[i] - bl[i] >= 70 and g[i] >= r[i] + 15]
        best = None
        for i in on:                                # the marker leaves a gap of a few points
            if best is None or i - cur[1] > 11 * k:
                cur = [i, i, 0]
                best = best or cur
            cur[1] = i
            cur[2] += step
            if cur[2] > best[2]:
                best = cur
        return best if best and best[2] >= 0.75 * (best[1] - best[0]) and best[2] >= 0.08 * n else None

    if search:                                      # the rows where the lit bar is
        blocks = []
        for r in range(max(0, y - search), min(h, y + search + 1), step):
            if lit_run(r):
                if blocks and r - blocks[-1][1] <= 2 * step:
                    blocks[-1][1] = r
                else:
                    blocks.append([r, r])
        up, down = max(blocks, key=lambda q: q[1] - q[0]) if blocks else (0, 0)     # not the progress line below
        while blocks and up - step >= 0 and down - up <= 24 * k and lit_run(up - step):         # all of it, also
            up -= step                                                                          # past the search
        while blocks and down + step < h and down - up <= 24 * k and lit_run(down + step):
            down += step
        if not 9 * k <= down - up <= 24 * k:
            return Reading(None, None, None, None), y
        y = int(round((up + down) / 2.0))
    # the marker: dark, with something lighter on both sides, all the way from the bar's top to below it
    rows = [off(d) for d in range(-8, 14)]
    side = max(2, int(round(3 * k)))
    votes = [0] * n
    for q, row in enumerate(rows):
        g = px(row, 1)
        for i in range(side, n - side, step):
            if min(g[i - side], g[i + side]) - g[i] >= 10:
                votes[i] += 3 if q >= 18 else 1     # below the bar there is nothing else like it
    full = len(rows) + 2 * sum(1 for q in range(len(rows)) if q >= 18)
    fish = None
    top = max(votes)
    if top >= 0.62 * full:
        peak = votes.index(top)
        far = max([v for i, v in enumerate(votes) if abs(i - peak) > 7 * k] or [0])
        if far <= top - 0.15 * full:
            near = [i for i in range(max(0, peak - side), min(n, peak + side + 1)) if votes[i] >= 0.8 * top]
            fish = sum(near) / float(len(near))
    bar = None
    runs = [r for r in (lit_run(off(-6)), lit_run(off(6))) if r]
    if len(runs) == 2 and abs(runs[0][0] - runs[1][0]) <= 6 * k and abs(runs[0][1] - runs[1][1]) <= 6 * k:
        bar = (min(runs[0][0], runs[1][0]), max(runs[0][1], runs[1][1]) + step)
    if bar is None and not search:
        # without the fish: more orange than the track beside it
        warm = [0] * n
        for d in (-6, -4, 4, 6):
            r, bl = px(off(d), 0), px(off(d), 2)
            for i in range(0, n, step):
                warm[i] += r[i] - bl[i]
        warm = [v / 4.0 - 33 for v in warm[::step]]
        if fish is not None:
            for i in range(max(0, int((fish - 6 * k) / step)), min(len(warm), int((fish + 6 * k) / step) + 1)):
                warm[i] = 0
        total, start, best = 0.0, 0, (0.0, 0, 0)
        for i, v in enumerate(warm):
            v = max(-25.0, min(12.0, v))
            if total <= 0:
                total, start = 0.0, i
            total += v
            if total > best[0]:
                best = (total, start, i + 1)
        rough = (best[1] * step, best[2] * step) if best[0] >= 0.05 * n else None
        # and its arrows say exactly where it is
        r, g, bl = px(y, 0), px(y, 1), px(y, 2)
        glyphs = []
        for i in range(0, n, step):
            if g[i] >= 105 and g[i] - bl[i] >= 32 and g[i] >= r[i] - 2 and (fish is None or abs(i - fish) > 5 * k):
                if glyphs and i - glyphs[-1][1] <= 3 * k:
                    glyphs[-1][1] = i
                else:
                    glyphs.append([i, i])
        glyphs = [c for c in glyphs if 4 * k <= c[1] - c[0] <= 17 * k]
        if len(glyphs) == 2:
            p, q = glyphs[0][0], glyphs[1][1] + step
            if 40 * k <= q - p <= 150 * k:
                edge = 11 * k * min(1.0, (q - p) / (120.0 * k))
                bar = (max(0, p - edge), min(n, q + edge))
        if bar is None and rough and 0.08 * n <= rough[1] - rough[0] <= 0.6 * n:
            bar = rough
    spot = lambda i: left + (a + i) / scale
    row, half, seen = off(25), 0.277, []
    for r in (row - step, row, row + step):
        if r < h:
            x0, x1 = int(n * (0.5 - half)), int(n * (0.5 + half))
            g, bl = px(r, 1)[x0:x1], px(r, 2)[x0:x1]
            seen.append(sum(1 for i in range(0, len(g), step) if g[i] >= 160 and g[i] - bl[i] >= 40) * step / float(max(1, len(g))))
    return Reading(None if fish is None else spot(fish + 0.5), bar and (spot(bar[0]), spot(bar[1])),
                   sorted(seen)[len(seen) // 2] if seen else None, None), y


PINK_LIT = bytes(1 if v >= 205 else 0 for v in range(256))
PINK_FILL = bytes(1 if v >= 165 else 0 for v in range(256))
PINK_PROG = 0.075                                   # the progress line under its reel, in track widths


def pink_strip(rgb, w, h, scale, left, track, y, known=None, last=None):
    """
    Fabulous Rod: the bar is white with a touch of pink while the fish is inside, and see-through
    dark red without it; the fish marker is a mauve line that reaches out above and below the bar.
    left: screen x of the picture's edge; track: its ends on the screen; y: the row of the reel's
    middle if known, else it is looked for (that takes a bright bar, and every reel starts with one).
    known: the bar's usual width; last: its width when it was last bright (it grows with every third
    slash, then shrinks back slowly). Returns (Reading, y).
    """
    tw = track[1] - track[0]
    a, b = max(0, int(round((track[0] - left) * scale))), min(w, int(round((track[1] - left) * scale)))
    green = lambda row: rgb[(row * w + a) * 3 + 1:(row * w + b) * 3:3].translate(PINK_LIT)

    violet = lambda row: bytes(1 if p[2] >= 215 and 32 <= p[2] - p[1] and p[0] >= 190 else 0 for p in _row(rgb, w, row, a, b))

    def lit(row, look=green):
        """The bright bar on one row: its ends, stepping over arrows and the fish."""
        seg, best, at = look(row), None, 0
        if seg.count(1) < 0.15 * len(seg):
            return None
        start = seg.find(1)
        while start >= 0:
            end = start
            while True:
                gap = seg.find(0, end)
                if gap < 0:
                    end, nxt = len(seg), -1
                    break
                nxt = seg.find(1, gap)
                if nxt < 0 or nxt - gap > 22 * scale:
                    end = gap
                    break
                end = nxt
            if (best is None or end - start > best[1] - best[0]) and seg[start:end].count(1) >= 0.6 * (end - start):
                best = (start, end)
            start = nxt if end < len(seg) else -1
        return best if best and 0.2 * tw * scale <= best[1] - best[0] <= 0.75 * tw * scale else None

    step = max(1, int(scale))
    if y is None:
        rows, runs = {}, []
        for r in range(0, h - 1, step):
            got = lit(r)
            if got:
                rows[r] = got
        for r in sorted(rows):                      # rows on top of each other with the same ends
            if runs and r - runs[-1][-1] <= 2 * step and all(
                    abs(p - q) <= 4 * scale for p, q in zip(rows[r], rows[runs[-1][0]])):
                runs[-1].append(r)
            else:
                runs.append([r])
        tall = [r for r in runs if 0.035 * tw * scale <= r[-1] - r[0] <= 0.08 * tw * scale]
        if len(tall) != 1:
            return Reading(None, None, None), None
        y = (tall[0][0] + tall[0][-1]) // 2
    # The marker: columns that are mauve nearly all the way, also above and below the bar.
    marks, n = [0] * (b - a), 0
    for k in range(-15, 16, 3):
        row = y + int(round(k * scale * tw / 402.0))
        if not 0 <= row < h:
            continue
        n += 1
        for i, (r, g, bl) in enumerate(_row(rgb, w, row, a, b)):
            if 135 <= g <= 218 and 14 <= r - g <= 58 and 3 <= bl - g <= 54:
                marks[i] += 1
    top = max(marks) if marks else 0
    fish = None
    if n and top >= 0.6 * n:
        peak = marks.index(top)
        near = [i for i in range(max(0, peak - int(5 * scale)), min(len(marks), peak + int(9 * scale))) if marks[i] >= 0.6 * top]
        if near[-1] - near[0] <= 9 * scale:
            fish = left + (a + (near[0] + near[-1] + 1) / 2.0) / scale
    edge = [int(round(y + k * scale * tw / 402.0)) for k in (-9, 9, -7, 7)]
    edge = [r for r in edge if 0 <= r < h]
    runs = [r for r in map(lit, edge) if r]
    if len(runs) < 2 and y is not None:             # after its third slash the bar is violet
        runs = [r for r in (lit(e, violet) for e in edge) if r]
    bar = dim = None
    if len(runs) >= 2:
        lo, hi = sorted(r[0] for r in runs)[len(runs) // 2 if len(runs) % 2 else 0], sorted(r[1] for r in runs)[len(runs) // 2]
        if sum(abs(r[0] - lo) <= 5 * scale and abs(r[1] - hi) <= 5 * scale for r in runs) >= 2:
            bar = left + (a + lo) / scale, left + (a + hi) / scale
    if bar is None and edge:
        # See-through: the piece of its width that is redder than what is left and right of it.
        lines = [_row(rgb, w, r, a, b) for r in edge]
        red = [sorted(max(-10, min(45, p[0] - max(p[1], p[2]))) if max(p) < 175 else 8 for p in col)[len(edge) // 2] for col in zip(*lines)]
        leaf = [sorted(max(-10, min(45, p[1] - (p[0] + p[2]) / 2.0)) if max(p) < 175 else -5 for p in col)[len(edge) // 2] for col in zip(*lines)]
        side, best = int(12 * scale), None
        sizes = [known, known + 0.2 * tw] if known else [0.297 * tw, 0.497 * tw]
        if last and last > 1.06 * sizes[0]:         # on its way back: somewhere in between
            sizes = [sizes[0] + k * (last - sizes[0]) for k in (1.0, 0.75, 0.5, 0.25, 0.0)]
        for look, least in ((red, 18), (leaf, 8)) if last and known and last > 1.06 * known else ((red, 18),):
            total = [0]
            for v in look:
                total.append(total[-1] + v)
            for wide in sizes:
                wide = int(round(wide * scale))
                for i in range(0, len(red) - wide + 1):
                    j = i + wide
                    inside = (total[j] - total[i]) / float(wide)
                    ends = (total[min(j, i + side)] - total[i]) / float(side), (total[j] - total[max(i, j - side)]) / float(side)
                    out = [(total[i] - total[i - side]) / float(side) if i >= side else None,
                           (total[j + side] - total[j]) / float(side) if j + side <= len(red) else None]
                    steps = [e - o for e, o in zip(ends, out) if o is not None]
                    score = min(steps) + 0.4 * sum(steps) / len(steps) if steps else 0
                    if inside >= least and min(ends) >= least - 2 and steps and min(steps) >= 5 and (best is None or score > best[0]):
                        best = (score, i, j)
        if best:
            dim = left + (a + best[1]) / scale, left + (a + best[2]) / scale
    mid, progress = (track[0] + track[1]) / 2.0 - left, None
    x0, x1 = max(0, int((mid - 0.27 * tw) * scale)), min(w, int((mid + 0.27 * tw) * scale))
    at, got = int(round(y + PINK_PROG * tw * scale)), []
    for r in range(at - int(6 * scale), min(h, at + int(5 * scale) + 1)):       # it may still have been sliding in
        seg = rgb[(r * w + x0) * 3 + 1:(r * w + x1) * 3:3].translate(PINK_FILL)  # the rest of it is black
        first = seg.find(1, 0, int(8 * scale))
        end = seg.find(b"\0" * int(2 * scale + 1), max(first, 0)) if first >= 0 else 0
        got.append((len(seg) if end < 0 else end) / float(max(1, len(seg))))
    for three in zip(got, got[1:], got[2:]):        # rows on top of each other that agree: that's the bar
        if min(three) > 0 and max(three) - min(three) <= 0.04:
            progress = max(progress or 0.0, sorted(three)[1])
    progress = progress or (0.0 if got else None)
    return Reading(fish, bar, progress, dim), y


_BRIGHT_TABLE = None


def blood_strip(rgb, w, h, scale, left, rows, track_w):
    """
    Ruinous Oath: the longer the fish stays inside, the more the bar shrinks and turns from
    white over pink to bright red, and black slashes are drawn across it. The bar is
    everything with a strong red part on the dark track, from its first to its last pixel
    (a slash or the fish marker only leaves a hole). Returns (fish, (bar left, bar right),
    colour 0 = white .. 1 = red), or None if there is no such bar.
    """
    lines = [_row(rgb, w, y) for y in rows]
    lo, hi, hits, green = w, -1, 0, 0
    for row in lines:
        start = None
        for i in range(w + 1):
            on = i < w and row[i][0] >= 190 and abs(row[i][1] - row[i][2]) <= 40 and row[i][0] >= row[i][2] - 8
            if on and start is None:
                start = i
            elif not on and start is not None:
                if i - start >= 3 * scale:
                    lo, hi = min(lo, start), max(hi, i - 1)
                    hits += i - start
                    green += sum(row[k][1] for k in range(start, i))
                start = None
    width = hi - lo
    if width <= 0 or not 0.05 * track_w <= width / scale <= 0.92 * track_w or hits < 0.45 * 3 * width:
        return None
    rest = lines[1][:lo] + lines[1][hi + 1:]
    if sum(1 for p in rest if max(p) <= 100) < 0.7 * len(rest):
        return None

    def marks(row):
        """Thin blue-grey line, not the grey arrows, the slashes or their blurred edges."""
        out, start = [], None
        for i in range(w + 1):
            on = False
            if i < w:
                r, g, b = row[i]
                on = r <= 160 and b >= 34 and (b - r >= 8 or (r - g >= 15 and b - g >= 6)
                                               or (r <= 100 and b >= 50))
            if on and start is None:
                start = i
            elif not on and start is not None:
                a, z, m = start, i - 1, int(4 * scale)
                start = None
                if not 2.5 * scale <= z - a + 1 <= 12 * scale:
                    continue
                near = row[max(0, a - m):a] + row[z + 1:z + 1 + m]
                if any(p[0] <= 110 and p[0] >= 2 * p[2] and p[2] <= 24 for p in near):
                    continue
                out.append((a + z) / 2.0)
        return out

    found = [marks(r) for r in lines]
    best = (1, None)
    for k, own in enumerate(found):
        for x in own:
            if not 0.015 * w <= x <= 0.985 * w:
                continue
            if not lo <= x <= hi:                 # the scenery shines through the track there: be strict
                r, g, b = lines[1][int(x)]
                if not (45 <= r <= 95 and r <= g <= b and 12 <= b - r <= 40):
                    continue
            votes = sum(1 for other in found if any(abs(x - y) <= 2.5 * scale for y in other))
            if votes > best[0]:
                best = (votes, x)
            elif votes == best[0] and best[1] is not None and abs(best[1] - x) > 2.5 * scale:
                best = (votes, None)              # two different ones: don't guess
    fish = left + best[1] / scale if best[1] is not None else None
    return fish, (left + lo / scale, left + hi / scale), 1.0 - green / float(hits) / 243.0


def ink_strip(rgb, w, h, scale, left, track, y, known=None):
    """
    Duskwire: everything is the other way round. The bar is black on a see-through dark track,
    the fish marker is a plain white line that sticks out above and below it, and the progress
    bar is white and fills up with black. The bar is a little taller than the track, so just
    above and below the track it stands out from the scenery at any time of day.
    left: where the strip starts; track: (left, right) of the track, all in screen points;
    y: pixel row of the track's middle; known: how wide the bar was before.
    Returns (Reading, does the progress bar look right, how clearly the bar stands out).
    """
    tw = (track[1] - track[0]) * scale
    x0, x1 = max(0, int((track[0] - left) * scale)), min(w, int((track[1] - left) * scale))

    def line(off):
        return _row(rgb, w, min(max(0, int(round(y + off * tw))), h - 1))

    # the fish marker: the only thing that is white on all three rows
    lines = [line(-0.0224), line(0), line(0.0224)]
    marks, start = [], None
    for x in range(x0, x1 + 1):
        on = x < x1 and all(min(r[x]) >= 165 for r in lines)
        if on and start is None:
            start = x
        elif not on and start is not None:
            marks.append((start, x - 1))
            start = None
    marks = [m for m in marks if 0.004 * tw <= m[1] - m[0] + 1 <= 0.03 * tw]
    mark = marks[0] if len(marks) == 1 else None

    # the bar: how light each column is just above and below the track
    level = [0.0] * w
    for off in (-0.0249, -0.0224, 0.0199, 0.0224):
        for x, p in enumerate(line(off)):
            level[x] += (p[0] + p[1] + p[2]) / 12.0
    if mark:
        a, b = max(0, mark[0] - int(3 * scale)), min(w - 1, mark[1] + int(3 * scale))
        mid = (a + b) // 2
        for x in range(a, b + 1):
            level[x] = level[max(0, a - 1)] if x <= mid else level[min(w - 1, b + 1)]
    total = [0.0]
    for v in level:
        total.append(total[-1] + v)

    def mean(a, b):
        a, b = max(0, a), min(w, b)
        return (total[b] - total[a]) / (b - a) if b > a else 255.0

    gap, side = max(1, int(round(0.004 * tw))), max(3, int(round(0.018 * tw)))
    downs, ups = [], []
    for x in range(x0, x1 + 1):
        before, after = mean(x - gap - side, x - gap), mean(x + gap, x + gap + side)
        if before >= 1.3 * after + 3:
            downs.append(x)
        elif after >= 1.3 * before + 3:
            ups.append(x)
    usual = known * scale if known else INK_BAR * tw
    low, high = (0.88 * usual, 1.1 * usual) if known else (0.07 * tw, 0.6 * tw)
    dark = [line(-0.0149), line(0.0125)]
    best = (0.0, None)
    for a in downs:
        for b in ups:
            if not low <= b - a <= high:
                continue
            inside = mean(a + gap, b - gap) + 6
            score = math.log((mean(a - gap - side, a - gap) + 6) / inside) \
                + math.log((mean(b + gap, b + gap + side) + 6) / inside) \
                + math.log((mean(b + gap, b + gap + side) + 6) / (mean(b - gap - side, b - gap) + 6)) \
                - 1.5 * abs(math.log((b - a) / usual))
            if score > best[0]:
                best = (score, (a, b))
    bar = None
    if best[1]:
        a, b = best[1]
        if known:                                 # the fish marker can hide one of the edges
            if mark and abs(mark[1] - b) <= side + gap < abs(mark[0] - a):
                b = a + usual
            else:
                a = b - usual
        part = [max(r[x]) for r in dark for x in range(max(0, int(a + 0.65 * (b - a))), min(w, int(b - gap)))
                if not (mark and mark[0] - 3 * scale <= x <= mark[1] + 3 * scale)]
        if not part or sum(part) <= 24 * len(part):       # the bar's right half is nearly solid black
            bar = (left + a / scale, left + b / scale)

    # the progress bar: count the white that is left, from the right. The guitar's yellow flash
    # may cover a part of it.
    mid = (x0 + x1) / 2.0
    row = _row(rgb, w, min(h - 1, int(round(y + 0.0746 * tw))),
               max(0, int(mid - PROG_HALF * tw)), min(w, int(mid + PROG_HALF * tw)))
    k = len(row)
    while k > 0 and min(row[k - 1]) >= 88 and max(row[k - 1]) - min(row[k - 1]) <= 70:
        k -= 1
    empty = max(3, len(row) // 25)
    looks = bool(row) and max(row[0]) <= 48 and len(row) - k >= empty and k >= empty \
        and sum(1 for p in row[:k] if max(p) <= 48) >= 0.9 * k
    rd = Reading(left + (mark[0] + mark[1]) / 2.0 / scale if mark else None, bar,
                 k / float(max(1, len(row))))
    a, b = [left + v / scale for v in best[1]] if best[1] else (None, None)
    rd.raw = (a, b, best[0], len(marks))
    return rd, looks, best[0]


def glass_strip(rgb, w, h, scale, left, track, y, known=None):
    """
    Requiem: a see-through black bar with a thin teal outline, a thin teal box for the fish, and
    a teal progress bar. Nothing in it is bright, so only the outline tells where the bar is.
    left: where the strip starts; track: (left, right) of the track, all in screen points;
    y: pixel row of the track's middle; known: how wide the bar was before.
    Returns (Reading, does the rest look like this reel too).
    """
    tw = (track[1] - track[0]) * scale
    x0, x1 = max(0, int((track[0] - left) * scale)), min(w, int((track[1] - left) * scale) + 1)

    def green(p):                           # how far green sticks out: water scores low, the outline high
        return 2 * p[1] - p[0] - p[2]

    def teal(p):
        return green(p) >= 60 and p[1] >= p[2]

    def line(off):
        return _row(rgb, w, min(max(0, int(round(y + off))), h - 1), x0, x1)

    def outline(side):
        """The top or bottom edge of the bar: greener than what is just outside it, even over
        green water. Returns (how sure, (start, end))."""
        best = (0.0, None)
        away = int(round(5 * scale))
        for k in range(int(0.024 * tw), int(0.038 * tw) + 2):
            hits = [i for i, (p, q) in enumerate(zip(line(side * k), line(side * (k + away))))
                    if p[1] >= p[2] and p[1] > p[0] and green(p) >= max(25, green(q) + 45)]
            run = _largest_run(hits, 6 * scale)
            if run and 0.2 * tw <= run[1] - run[0] <= 0.62 * tw:
                full = sum(1 for i in hits if run[0] <= i <= run[1]) / float(run[1] - run[0] + 1)
                score = full * (1.0 if not known else 1.0 - min(0.5, abs(run[1] - run[0] - known * scale) / (0.2 * tw)))
                if full >= 0.6 and score > best[0]:
                    best = (score, run)
        return best

    top, low = outline(-1), outline(1)
    bar, near = None, 5 * scale
    if top[1] and low[1] and abs(top[1][0] - low[1][0]) <= near and abs(top[1][1] - low[1][1]) <= near:
        bar = (min(top[1][0], low[1][0]), max(top[1][1], low[1][1]))
    else:                                   # one of its edges can get lost in the scenery
        bar = max(top, low, key=lambda e: e[0])[1]
        if bar and known and abs(bar[1] - bar[0] - known * scale) > near:
            bar = None
    rows = [line(k * tw) for k in (-0.0124, 0, 0.0124)]
    looks = False                           # is the progress bar there as well?
    for off in (0.0706, 0.0746, 0.0786):
        under = line(off * tw)[int(0.24 * (x1 - x0)):int(0.76 * (x1 - x0))]
        looks = looks or sum(1 for p in under if max(p) <= 70 or teal(p)) >= 0.7 * len(under)
    if bar:
        inner = [max(p) for r in rows for p in r[bar[0] + int(4 * scale):bar[1] - int(4 * scale)] if not teal(p)]
        inner.sort()
        if not inner or inner[len(inner) // 2] > 95:
            bar, looks = None, False

    # the fish: two thin teal lines about 7 points apart, on at least two of the three rows
    side, last = int(round(10 * scale)), len(rows[0]) - 1

    def thin(r, x):                         # greener than what is a little to the left or right
        p, a, b = r[x], r[max(0, x - side)], r[min(last, x + side)]
        return p[1] >= p[2] and p[1] > p[0] and green(p) >= max(25, green(a) + 30, green(b) + 30)

    hits = [sum(1 for r in rows if thin(r, x)) >= 2 for x in range(len(rows[0]))]
    if bar:
        for edge in bar:
            for x in range(max(0, int(edge - 3 * scale)), min(len(hits), int(edge + 3 * scale) + 1)):
                hits[x] = False
    marks = []
    for x, on in enumerate(hits):
        if on:
            if marks and x - marks[-1][1] <= 7 * scale:
                marks[-1][1] = x
            else:
                marks.append([x, x])
    marks = [m for m in marks if m[1] - m[0] <= 13 * scale]
    fish = None
    if len(marks) == 1:
        a, b = marks[0]
        fish = (a + b) / 2.0
        if bar and b - a < 4 * scale:       # the other line hides behind an edge of the bar
            for edge in bar:
                if abs(fish - edge) <= 10 * scale:
                    fish += (3 if edge > fish else -3) * scale

    # the progress bar fills with teal from the left
    mid, half = (x0 + x1) / 2.0, 0.27 * tw
    full = 0.0
    for off in (0.070, 0.074, 0.078):
        row = _row(rgb, w, min(h - 1, int(round(y + off * tw))), max(0, int(mid - half)), min(w, int(mid + half)))
        k = miss = 0
        for i, p in enumerate(row):
            if teal(p):
                k, miss = i + 1, 0
            else:
                miss += 1
                if miss > 3 * scale:
                    break
        full = max(full, k / float(max(1, len(row))))
    at = lambda v: left + (x0 + v) / scale
    return Reading(None if fish is None else at(fish), (at(bar[0]), at(bar[1])) if bar else None, full), looks


def pair_strip(rgb, w, h, scale, left, track, y, known=None):
    """
    Remembrance: a see-through grey track with a lighter grey bar, dark red while the white fish is
    outside it. The white fish has a white line, the dark one a black line, both over the full height.
    How light it all is goes with the scenery, so only steps count. Below it: the progress, in white.
    left: where the strip starts; track: (left, right) of the track, all in screen points;
    y: pixel row of the track's middle; known: how wide the bar was before.
    Returns (Reading with .dark = the dark fish, how clearly it is this reel).
    """
    tw = (track[1] - track[0]) * scale
    x0, x1 = max(0, int((track[0] - left) * scale)), min(w, int((track[1] - left) * scale))

    def line(off):
        r = _row(rgb, w, min(max(0, int(round(y + off * tw))), h - 1))
        reds.append(r)
        return [(p[0] + p[1] + p[2]) / 3.0 for p in r]

    reds = []
    rows = [line(k) for k in (-0.0185, -0.0155, 0.0155, 0.0185)]    # above and below the arrows
    low, high = [min(c) for c in zip(*rows)], [max(c) for c in zip(*rows)]
    level = [(sum(c) - min(c) - max(c)) / 2.0 for c in zip(*rows)]
    near, wide = max(3, int(round(0.016 * tw))), 0.02 * tw

    def marks(on):
        out, start = [], None
        for x in range(x0, x1 + 1):
            here = x < x1 and on(x)
            if here and start is None:
                start = x
            elif not here and start is not None:
                if 1.5 * scale <= x - start <= wide:
                    out.append((start, x - 1))
                start = None
        return out

    def around(x):
        return level[max(x0, x - near)], level[min(x1 - 1, x + near)]

    black = marks(lambda x: high[x] <= 60 and min(around(x)) >= high[x] + 25)
    white = marks(lambda x: low[x] >= 200 and level[x] >= max(around(x)) + 8)
    dark = black[0] if len(black) == 1 else None
    fish = white[0] if len(white) == 1 else None
    if fish is None and dark is None:
        return Reading(None, None, None), 0.0
    # Dark red against grey: how far red sticks out, less the brightness.
    red = [sum(100.0 * (p[0] - (p[1] + p[2]) / 2.0) / max(30, p[0]) for p in c) / 4.0 - v for c, v in zip(zip(*reds), level)]
    best = (0.0, None)
    for look in (level, red):
        best = _pair_bar(look, [m for m in (dark, fish) if m], w, x0, x1, tw, scale, known, best)
    bar = None
    if best[1] and best[0] >= 18:
        bar = (left + best[1][0] / scale, left + best[1][1] / scale)
    at = lambda m: None if m is None else left + (m[0] + m[1] + 1) / 2.0 / scale
    rd = Reading(at(fish), bar, _pair_progress(rgb, w, h, scale, left, track, y))
    rd.dark = at(dark)
    return rd, best[0]


def _pair_progress(rgb, w, h, scale, left, track, y):
    """How far the white has come, from the left end of the thin bar below the track."""
    tw, mid = (track[1] - track[0]) * scale, ((track[0] + track[1]) / 2.0 - left) * scale
    a, b = max(0, int(round(mid - (PAIR_HALF - 0.004) * tw))), min(w, int(round(mid + (PAIR_HALF - 0.004) * tw)))
    row = int(round(y + PAIR_PROG * tw))
    if row + 1 >= h or b - a < 20:
        return None
    rows = [_row(rgb, w, r, a, b) for r in (row - 1, row, row + 1)]
    light = [sorted(min(p) for p in c)[1] for c in zip(*rows)]
    n = next((i for i, v in enumerate(light) if v < 175), len(light))
    rest = sorted(light[n + 3:])
    if rest and rest[len(rest) // 2] > 150:         # not the black part: this isn't the bar
        return None
    return n / float(len(light))


def _pair_bar(level, lines, w, x0, x1, tw, scale, known, best):
    """The stretch that stands out most from what is next to it: (how much, (from, to))."""
    level = list(level)
    for m in lines:                                 # the fish lines, with their thin edge, are no steps
        a, b = max(0, m[0] - int(3 * scale)), min(w - 1, m[1] + int(3 * scale))
        for x in range(a, b + 1):
            level[x] = level[max(0, a - 1)] if x <= (a + b) // 2 else level[min(w - 1, b + 1)]
    total = [0.0]
    for v in level:
        total.append(total[-1] + v)

    def mean(a, b):
        a, b = max(x0, int(a)), min(x1, int(b))
        return (total[b] - total[a]) / (b - a) if b > a else None

    side, gap = max(4, int(0.03 * tw)), max(1, int(round(0.008 * tw)))
    sizes = [known * scale] if known else [k * tw for k in PAIR_BARS]
    for size in sizes:
        for a in range(x0 - gap, int(x1 - size) + gap + 1):
            b = a + size
            out = [m for m in (mean(a - gap - side, a - gap), mean(b + gap, b + gap + side)) if m is not None]
            ins = [m for m in (mean(a + gap, a + gap + side), mean(b - gap - side, b - gap)) if m is not None]
            if not out or len(ins) < 2:
                continue
            score = min(ins) - max(out)
            if score > best[0] * (1.0 if best[1] and size <= best[1][1] - best[1][0] + 0.5 else 0.93):
                best = (score, (a, b))          # the widest that still fits: a narrower one always does
    return best


def pair_height(rgb, w, h, scale, left, track):
    """Pixel rows where the middle of Remembrance's track could be: the start of its progress bar is
    always white, thin, and at a fixed distance below."""
    tw, mid = (track[1] - track[0]) * scale, ((track[0] + track[1]) / 2.0 - left) * scale
    cols = [int(round(mid + k * tw)) for k in (-0.263, -0.258)]
    out, start = [], None
    for y in range(h + 1):
        on = y < h and all(min(rgb[3 * (y * w + x):3 * (y * w + x) + 3]) >= 215 for x in cols)
        if on and start is None:
            start = y
        elif not on and start is not None:
            if 2 * scale <= y - start <= 0.02 * tw:
                out.append(int(round((start + y - 1) / 2.0 - PAIR_PROG * tw)))
            start = None
    return [y for y in out if y > 0.03 * tw]


_NOTE_G2 = bytes(1 if v >= 118 else 0 for v in range(256))
_NOTE_G = bytes(1 if v >= 165 else 0 for v in range(256))


def aria_strip(rgb, w, h, scale, left, y, tw, last=None):
    """
    Pinion's Aria: a pale track, a bar with a bright outline that is a little taller than the track, a
    feather above the fish, and notes falling from above that have to land on the bar.
    y: the middle of the track in the picture, tw: the track's width in points, last: where the fish was.
    Returns a Reading; its .notes are [(x, how far above the middle, in track widths), ...], .red is
    True while the bar is red after a missed note.
    """
    u = tw * scale

    def line(off):
        return min(h - 1, max(0, int(round(y + off * u))))

    def lum(row):
        a = 3 * row * w
        r = rgb[a:a + 3 * w]
        return [i + j + k for i, j, k in zip(r[0::3], r[1::3], r[2::3])]

    def most(a, b):
        return [max(v) for v in zip(*[lum(r) for r in range(line(a), line(b) + 1)])]
    # The outline: a bright line above and below the track, with something darker right outside it.
    up, down = zip(most(-.034, -.026), lum(line(-.050))), zip(most(.026, .034), lum(line(.050)))
    edge = [min(a - b, c - d) for (a, b), (c, d) in zip(up, down)]
    lots = sorted(edge)[int(0.88 * len(edge))]
    bar, red = None, False
    if lots >= 150:
        run = _largest_run([i for i, v in enumerate(edge) if v >= 0.6 * lots], 0.06 * u)
        if run and 0.10 * u <= run[1] - run[0] <= 0.9 * u:
            bar = (left + run[0] / scale, left + run[1] / scale)
    mid = _row(rgb, w, line(0.012))
    warm = [p[0] - p[1] for p in mid]
    if sorted(warm)[int(0.88 * len(warm))] >= 70:
        red = True
        if bar is None:                             # the outline drowns in red for a moment
            top = sorted(warm)[int(0.95 * len(warm))]
            run = _largest_run([i for i, v in enumerate(warm) if v >= 0.6 * top], 0.035 * u)
            if run and 0.10 * u <= run[1] - run[0] <= 0.6 * u:
                bar = (left + run[0] / scale, left + run[1] / scale)

    def specks(y0, y1, step):
        """White and pale blue pixels, in groups: [left, right, top, bottom, how many]."""
        out, many = [], 0
        for r in range(max(0, y0), min(h, y1), step):
            a = 3 * r * w
            g = rgb[a + 1:a + 3 * w:3].translate(_NOTE_G)
            i = g.find(1)
            while i >= 0:
                if rgb[a + 3 * i] >= 165 and rgb[a + 3 * i + 2] >= 215:
                    many += 1
                    if many > 6000:                 # a bright scene, not notes
                        return []
                    for b in out:
                        if b[0] - 0.022 * u <= i <= b[1] + 0.022 * u and r - b[3] <= 0.022 * u:
                            b[0], b[1], b[3], b[4] = min(b[0], i), max(b[1], i), r, b[4] + 1
                            break
                    else:
                        out.append([i, i, r, r, 1])
                i = g.find(1, i + 1)
        return out
    step = max(1, int(0.006 * u))

    def pale(y0, y1):
        """Like specks(), for the notes: they can be faint, so what counts is that they are paler than
        what is left and right of them."""
        out, d, many = [], int(0.062 * u), 0
        for r in range(max(0, y0), min(h, y1), 2 * step):
            a = 3 * r * w
            row = rgb[a + 1:a + 3 * w:3]
            g = row.translate(_NOTE_G2)
            if 1 not in g:
                continue
            i = g.find(1)
            while i >= 0:
                v = row[i]
                if (v - row[max(0, i - d)] >= 38 and v - row[min(w - 1, i + d)] >= 38
                        and 0.86 * v <= rgb[a + 3 * i] <= 1.25 * v and rgb[a + 3 * i + 2] >= 1.02 * v):
                    many += 1
                    if many > 6000:
                        return []
                    for b in out:
                        if b[0] - 0.022 * u <= i <= b[1] + 0.022 * u and r - b[3] <= 0.022 * u:
                            b[0], b[1], b[3], b[4] = min(b[0], i), max(b[1], i), r, b[4] + 1
                            break
                    else:
                        out.append([i, i, r, r, 1])
                i = g.find(1, i + 1)
        return out
    notes = []
    for found, gap in ((specks(0, line(-0.032), step), step), (pale(0, line(-0.032)), 2 * step)):
        for a, b, c, d, n in found:
            x, up = left + (a + b) / 2.0 / scale, (y - (c + d) / 2.0) / u
            if (0.025 * u <= b - a <= 0.068 * u and 0.055 * u <= d - c + gap - step <= 0.097 * u and 0.10 < up < 1.16
                    and n * gap >= 0.22 * (b - a + 1) * (d - c + 1)
                    and not any(abs(x - q) < 0.05 * tw and abs(up - v) < 0.05 for q, v in notes)):
                notes.append((x, up))
    # the feather, but not a note that is passing it
    top, fish, best = line(-0.092), None, None
    for a, b, c, d, n in specks(line(-0.125), line(-0.068), 1):
        if n < 8 or b - a > 0.07 * u or d < top + 0.008 * u:
            continue
        x = left + (a + b) / 2.0 / scale
        off = (abs(x - last) if last is not None else 0.0) + (0.15 * tw if c <= line(-0.118) else 0.0)
        if best is None or off < best:
            fish, best = x, off
    progress, cx = None, w / 2.0
    prow = [rgb[3 * (line(o) * w + max(0, int(cx - 0.262 * u))):3 * (line(o) * w + min(w, int(cx + 0.262 * u)))][0::3]
            for o in (.070, .074, .078)]
    if prow[0]:                                     # white, or red after a miss; its frame above and below is white too
        progress = min(sum(1 for r in row if r >= 192) for row in prow) / float(len(prow[0]))
    rd = Reading(fish, bar, progress)
    rd.notes, rd.red = notes, red
    return rd


class Notes(object):
    """Pinion's Aria: follows the falling notes and tells when and where each will land."""
    TOUCH = (0.12, 0.04)                            # how far above the track's middle it may count, in track widths
    SPEED = 0.78                                    # track widths per second, until it has seen them fall

    def __init__(self, left, right, speed=None):
        self.left, self.span = float(left), float(right - left)
        self.speed = speed or self.SPEED
        self.live, self.done = [], []               # [x, [(time, height), ...]] ; [x, when, on the bar, speed]
        self.reds, self.red = [], False
        self.still = []                             # where something was seen that doesn't fall: letters, lights

    def fall(self, n):
        """Its own speed once it was seen long enough."""
        p = n[1][-8:]
        if len(p) >= 3 and p[-1][0] - p[0][0] >= 0.2:
            m = float(len(p))
            mt, my = sum(q[0] for q in p) / m, sum(q[1] for q in p) / m
            v = -sum((q[0] - mt) * (q[1] - my) for q in p) / sum((q[0] - mt) ** 2 for q in p)
            return v if 0.4 <= v <= 1.6 else 0.0       # letters sway along with the camera: no notes
        return self.speed

    @staticmethod
    def falls(n):
        """True once it has been seen falling about as fast as notes do."""
        (t0, y0), (t1, y1) = n[1][0], n[1][-1]
        return t1 > t0 and 0.4 <= (y0 - y1) / (t1 - t0) <= 1.6

    def lands(self, n):
        v = self.fall(n) or self.speed
        return n[1][-1][0] + n[1][-1][1] / v

    def look(self, t, seen, bar, red):
        """seen: None if this picture didn't show the notes. Returns [(x, when it lands), ...], both the
        way the controller wants them."""
        for x, up in sorted(seen or [], key=lambda q: q[1]):
            x = (x - self.left) / self.span
            for n in self.live:
                lt, ly = n[1][-1]
                if abs(n[0] - x) < 0.03 and lt < t and -0.03 <= ly - up <= max(0.25, 3.0 * self.speed * (t - lt)):
                    n[1].append((t, up))
                    break
            else:
                self.live.append([x, [(t, up)]])
        if red and not self.red:
            self.reds.append(t)
        self.red = red
        keep = []
        for n in self.live:
            lt, ly = n[1][-1]
            due, v = self.lands(n), self.fall(n)
            if not v or (t - lt > 0.5 and not self.falls(n)):       # doesn't fall: something on the screen
                self.still = (self.still + [n[0]])[-40:]
                continue
            if t - lt > 0.5 and ly - v * (t - lt) > 0.15:       # gone long before it could land
                continue
            if t >= due:
                if not self.falls(n):
                    continue
                on = bar is not None and (bar[0] - self.left) / self.span <= n[0] <= (bar[1] - self.left) / self.span
                self.done.append([n[0], due, on, v, len(n[1]), n[1][0][1],
                                  ((bar[0] + bar[1]) / 2.0 - self.left) / self.span if bar else -1.0])
                if len(n[1]) >= 3:
                    self.speed = 0.5 * self.speed + 0.5 * v
                continue
            keep.append(n)
        self.live = keep
        # Only what has been seen falling: letters and lights stay where they are.
        real = [n for n in keep if self.falls(n)
                or (len(n[1]) == 1 and n[1][0][1] > 0.5 and not any(abs(q - n[0]) < 0.05 for q in self.still))]
        # Be there from when it may touch the bar's upper edge until it reaches the middle.
        out = []
        for n in real:
            due, v = self.lands(n), self.fall(n) or self.speed
            out += [(n[0], w) for w in [due - up / v for up in self.TOUCH] if w > t or w >= due]
        return sorted(out, key=lambda q: q[1])


def locate_reel(rgb, w, h, scale, bright=236):
    """
    Find the reel in a capture of the Roblox window (only works while a reel is showing).
    Returns (left, right, y) in capture pixels, or None.
    """
    global _BRIGHT_TABLE
    if _BRIGHT_TABLE is None:
        _BRIGHT_TABLE = bytes(1 if v >= bright else 0 for v in range(256))
    need = int(0.05 * w)                   # bar is at least ~5% of the window wide
    step = max(1, int(scale))
    runs = {}
    for y in range(int(h * 0.45), h - 1, step):
        seg = rgb[y * w * 3:(y + 1) * w * 3]
        if sum(seg.translate(_BRIGHT_TABLE)) < need:     # fast pre-filter
            continue
        run = _largest_run(_bright_hits(_row(rgb, w, y), bright), 12 * scale)
        if run and 0.05 * w <= run[1] - run[0] <= 0.6 * w:
            runs[y] = run
    # The bar is a solid rectangle: consecutive rows with the same left and right edge.
    # (Rows through the arrow glyphs only show the inner part, so a run that sits
    # inside the rectangle also counts.)
    bands, cur, ref = [], [], None
    for y in sorted(runs):
        r = runs[y]
        tol = 3 * scale
        if cur and y - cur[-1] <= 2 * step and (
                (abs(r[0] - ref[0]) <= tol and abs(r[1] - ref[1]) <= tol) or
                (r[0] >= ref[0] - tol and r[1] <= ref[1] + tol
                 and r[1] - r[0] >= 0.4 * (ref[1] - ref[0]))):
            cur.append(y)
        else:
            if cur:
                bands.append((cur, ref))
            cur, ref = [y], r
    if cur:
        bands.append((cur, ref))
    cx = w / 2.0
    for band, run in sorted(bands, key=lambda b: len(b[0]), reverse=True):
        height = band[-1] - band[0]
        if height < 6 * scale or height > 0.15 * h:
            continue
        y = int(round((band[0] + band[-1]) / 2.0))
        off = max(2, height // 3)
        if find_marker([_row(rgb, w, y - off), _row(rgb, w, y), _row(rgb, w, y + off)], scale) is None:
            continue
        ends = _track_ends(_row(rgb, w, y), run, scale)
        if ends is None:
            continue
        lft, rgt = ends
        if abs((lft + rgt) / 2.0 - cx) > 0.08 * w and not (lft < cx < rgt):
            continue
        # the reel is centred in the window: trust the side that stopped first
        half = min(cx - lft, rgt - cx) if lft < cx < rgt else (rgt - lft) / 2.0
        lft, rgt = cx - half, cx + half
        if rgt - lft < 0.2 * w or run[0] < lft - 4 * scale or run[1] > rgt + 4 * scale:
            continue
        return lft, rgt, y
    return None


def _track_ends(row, run, scale):
    """Walk outwards from the bar along the track until a real edge (the end of the
    track). Short interruptions, like the fish marker, are stepped over."""
    w = len(row)
    skip = int(4 * scale)
    look = int(14 * scale)

    def walk(x, step):
        x += step * skip                     # past the bar's own outline
        if not (0 <= x < w):
            return None
        last = row[x]
        while 0 <= x + step < w:
            nxt = row[x + step]
            if _diff(nxt, last) <= 40:
                last = nxt
                x += step
                continue
            # an edge: is it just something thin on the track (the fish marker)?
            resume = None
            for k in range(2, look):
                xx = x + step * k
                if not (0 <= xx < w):
                    break
                if _diff(row[xx], last) <= 40:
                    resume = xx
                    break
            if resume is None:
                return x
            x = resume
        return x

    lft, rgt = walk(run[0], -1), walk(run[1], 1)
    if lft is None or rgt is None:
        return None
    return lft, rgt


def _is_ring_blue(r, g, b):
    return b >= 190 and b - r >= 60 and g >= r


def _bits(row):
    """A list of 0/1 as one big number: position n is bit n."""
    return int(bytes(row[::-1]).translate(_ASCII), 2)


_ASCII = bytes([48, 49]) + bytes(254)
_BLUE_B = bytes(1 if v >= 190 else 0 for v in range(256))


def find_shake(rgb, w, h, scale):
    """
    Find Fisch's Shake button anywhere in a capture of the Roblox window. With Roblox
    UI navigation on, the button carries a light-blue selection ring (about 0.1-0.2 of
    the window height across) around a dark disc, wherever the button is placed.
    Returns (x, y, radius) in capture pixels, or None.

    Blue water by day used to make this so slow that bites came before the button was found.
    So every third pixel is looked at, each row is packed into one big number, and all places
    in a row are tried at the same time by shifting those numbers.
    """
    step = max(2, int(round(3 * scale)))
    top, bottom = int(h * 0.12), int(h * 0.97)
    cols = (w + step - 1) // step
    blue, dark = [], []
    for y in range(top, bottom, step):
        base = y * w * 3
        end = base + w * 3
        r, g, b = rgb[base:end:3 * step], rgb[base + 1:end:3 * step], rgb[base + 2:end:3 * step]
        if 1 in b.translate(_BLUE_B):
            blue.append(_bits([1 if bb >= 190 and bb - rr >= 60 and gg >= rr else 0 for rr, gg, bb in zip(r, g, b)]))
        else:
            blue.append(0)
        dark.append(_bits([1 if rr + gg + bb < 330 else 0 for rr, gg, bb in zip(r, g, b)]))
    rows, full = len(blue), (1 << cols) - 1
    # the ring can be thinner than the gap between two looks: each blue spot counts for its neighbours too
    wide = [m | m << 1 | m >> 1 for m in blue]
    wide = [wide[i] | (blue[i - 1] if i else 0) | (blue[i + 1] if i + 1 < rows else 0) for i in range(rows)]
    best = None
    lo, hi = 0.045 * h / step, 0.1 * h / step
    rad = lo
    while rad <= hi:
        ring = [(int(round(rad * cx)), int(round(rad * cy))) for cx, cy in _RING_DIRS]
        inner = [(int(round(0.75 * rad * cx)), int(round(0.75 * rad * cy))) for cx, cy in _RING_DIRS]
        disc = [(int(round(fx * rad)), int(round(fy * rad))) for fx, fy in _DISC]
        edge = int(rad) + 1
        for my in range(edge, rows - edge):
            # dark in at least 4 of 6 places inside: throws out nearly everything
            ones = twos = fours = 0
            for dx, dy in disc:
                m = dark[my + dy]
                m = m >> dx if dx >= 0 else m << -dx
                carry = ones & m
                ones ^= m
                fours |= twos & carry
                twos ^= carry
            here = fours & full
            if not here:
                continue
            # count the directions in which there is blue, and none just inside of it
            count = [0, 0, 0, 0, 0]
            for (dx, dy), (ix, iy) in zip(ring, inner):
                m, n = wide[my + dy], blue[my + iy]
                m = m >> dx if dx >= 0 else m << -dx
                n = n >> ix if ix >= 0 else n << -ix
                m &= here & ~n
                for i in range(5):
                    if not m:
                        break
                    count[i], m = count[i] ^ m, count[i] & m
            good = count[4]                         # 16 or more of 24
            while good:
                low = good & -good
                good ^= low
                score = sum(1 << i for i in range(5) if count[i] & low)
                if best is None or score > best[0]:
                    best = (score, (low.bit_length() - 1) * step, top + my * step, rad * step)
        rad += 1
    return best and best[1:]


_DISC = ((-.45, -.45), (.45, -.45), (-.45, .45), (.45, .45), (0, -.6), (0, .6))


_RING_DIRS = [(math.cos(a * math.pi / 12), math.sin(a * math.pi / 12)) for a in range(24)]
_RING_DIRS = [_RING_DIRS[a] for a in (0, 6, 12, 18)] + [
    _RING_DIRS[a] for a in range(24) if a % 6]        # the four compass points first


def _dark_inside(rgb, w, h, mx, my, rad):
    dark = 0
    for fx, fy in ((-.45, -.45), (.45, -.45), (-.45, .45), (.45, .45), (0, -.6), (0, .6)):
        x, y = int(mx + fx * rad), int(my + fy * rad)
        if 0 <= x < w and 0 <= y < h:
            k = (y * w + x) * 3
            if rgb[k] + rgb[k + 1] + rgb[k + 2] < 330:
                dark += 1
    return dark >= 4


def shake_still_there(rgb, w, h, mx, my, rad):
    """Cheap re-check of a Shake button found before (it stays put while selected)."""
    hits = 0
    for a in range(24):
        ang = a * math.pi / 12
        for dr in (-3, 0, 3):
            x = int(mx + (rad + dr) * math.cos(ang))
            y = int(my + (rad + dr) * math.sin(ang))
            if 0 <= x < w and 0 <= y < h:
                k = (y * w + x) * 3
                if _is_ring_blue(rgb[k], rgb[k + 1], rgb[k + 2]):
                    hits += 1
                    break
    return hits >= 14 and _dark_inside(rgb, w, h, mx, my, rad)


# --------------------------------------------------------------------------- controllers

def decide_hold(fish, bar, fish_v, bar_v, track_left, track_right, lookahead, deadzone):
    """Simple controller. True = hold the mouse (bar moves right)."""
    edge = (track_right - track_left) * 0.06
    if fish <= track_left + edge:
        return False
    if fish >= track_right - edge:
        return True
    center = (bar[0] + bar[1]) / 2.0
    err = (fish + fish_v * lookahead) - (center + bar_v * lookahead)
    if err > deadzone:
        return True
    if err < -deadzone:
        return False
    return bar_v < 0


# How a rod's reel works. Nearly all rods need nothing here: the macro works out their look by itself.
REELS = [("", "Works it out by itself"), ("normal", "Like most rods"), ("flips", "Turns against you partway"),
         ("pink", "Pink and glittering"), ("ink", "Black, fills up with ink"),
         ("glass", "Dark glass, timed taps"), ("notes", "Falling notes to catch"),
         ("pair", "A white and a dark fish"), ("beat", "Metronome, clicks on the beat"), ("drawn", "Drawn just for this rod")]
KNOWN_RODS = {                                      # "pink": see pink_strip(), and so on
    "Dreambreaker": {"reel": "flips", "notes": "Partway through, its bar does the opposite of what you press."},
    "Black Fairy": {"reel": "drawn", "notes": "Its reel is a guitar: the box is the bar, the dagger is the fish."},
    "Halibut Harpoon": {"reel": "drawn", "notes": "Fishes as a rod; Q would turn it into a harpoon gun, so that key is left alone."},
    "Noiseform": {"reel": "drawn", "notes": "Three times a big sign flashes, then three zones show up: the bar goes to the zone "
                                              "with that sign every time, and stays on the fish as well as it can meanwhile."},
    "Blade Of Glorp": {"reel": "drawn", "notes": "A green bar that turns dark without the fish. Its laser makes it small for a "
                                                  "moment."},
    "Lullaby": {"reel": "beat", "notes": "Clicks only when the pendulum is over a section, so each click adds time to "
                                         "its buff. Q switches between its six modes."},
    "Fabulous Rod": {"reel": "pink", "notes": "A pink bar with glitter on it."},
    "Duskwire": {"reel": "ink", "notes": "A black reel with a white line for the fish."},
    "Ruinous Oath": {"notes": "The bar turns red and shrinks the longer you hold the fish. The macro follows it."},
    "Tryhard Rod": {"notes": "A small red bar that can only be read at night. Many fish get away."},
    "Onirifalx": {"notes": "Its reel ends early, so the macro reads the catch from the game's own message."},
    "Pinion's Aria": {"reel": "notes", "notes": "Notes fall onto the reel. The macro puts the bar under each one, and "
                                                "keeps the fish in between."},
    "Remembrance": {"reel": "pair", "notes": "Two fish: the white one fills the bar, the dark one empties it. The macro "
                                             "stays on the white one. Use it in Living mode (press Q)."},
    "Requiem": {"reel": "glass", "notes": "Every press and release on the fish adds 5%, but quick ones snap the reel. "
                                          "The macro finds out how fast it can go."},
}
# The rod test (Rods tab) goes through these: how many fish each. Rods with a reel of their own first.
TEST_RODS = [(n, 10) for n in (
    "Evil Pitchfork", "Dreambreaker", "Duskwire", "Ruinous Oath", "Onirifalx", "Fabulous Rod", "Requiem", "Castbound",
    "Masterline Rod", "Olympian Godbreaker", "Blade Of Glorp", "Random Rod", "Black Fairy", "Halibut Harpoon", "Lullaby",
    "Lemonade Serenade")] + [(n, 5) for n in (
    "Seraphic Rod", "Rod Of The Depths", "Elder Mossripper", "Ethereal Prism Rod", "Rod Of The Zenith", "Nico's Yarncaster",
    "Heaven's Rod", "Wind Elemental", "Poseidon Rod", "Spiritbinder", "Rod Of The Forgotten Fang", "Destiny Rod",
    "Abyssal Specter Rod", "Mythical Rod", "Celestial Rod", "Aurora Rod", "Plaguereaver", "Midas Rod", "No-Life Rod",
    "Kings Rod", "Summit Rod", "Trident Rod", "Sunken Rod", "Tempest Rod", "Depthseeker Rod", "Rod Of The Exalted One",
    "Zeus Rod", "Wisdom Rod", "Steady Rod", "Flimsy Rod", "The Boom Ball", "Bat Whisperer Rod", "Bellona's Waraxe",
    "Cerulean Fang Rod", "Nates Blade", "Soulreaper")]
BY_HAND = ["Pinion's Aria", "Remembrance", "Noiseform", "Tryhard Rod", "Magnet Rod"]    # only on their own
RODS_PATH = os.path.join(HERE, "rods.json")         # what you set yourself: {"rod": {"reel": ..., "bait": ...}}
TAP_GAP, TAP_LEAST = 400, 0.30                      # Requiem: first interval between press and release in ms, and
TAP_NEAR, TAP_OFF = 30.0, 0.3                       # how much the plan minds being away from the fish
CASTS_LOG = os.path.join(HERE, "casts.jsonl")        # one line for every cast, see ended()
REELS_LOG = os.path.join(HERE, "reels.jsonl")        # every look at Duskwire's and Requiem's reels; see keep_film()
REELS_MOST = 25000000                               # bytes; then it starts a new file and keeps the last one
REEL_PICS = os.path.join(HERE, "reel_pictures")     # a few of those looks as pictures, to check the reading by eye
PICS_MOST = {"random": 1000, "odd": 300}            # of each kind, so the odd ones never push out the fair sample
TAP_LOG = os.path.join(HERE, "tap_log.csv")         #   the fastest it tries in seconds; see learn_taps()
PAIR_BARS = (0.17, 0.185, 0.2, 0.215, 0.23, 0.25, 0.28, 0.32)       # Remembrance: how wide its bar can be
PAIR_PROG, PAIR_HALF = 0.1136, 0.27                 #   its progress bar: how far below, and half its width
INK_BAR = 0.152                                     # how wide its bar usually is, in track widths


def rod_profile(rod, mine=None):
    """{"reel", "enchant", "bait", "sky", "notes"} for a rod: what you set, on top of what is known."""
    if mine is None:
        try:
            with open(RODS_PATH) as f:
                mine = json.load(f)
        except (OSError, ValueError):
            mine = {}
    out = {"reel": "", "enchant": [], "bait": "", "sky": "", "notes": "", "gap": 0}
    own = mine.get(rod) if isinstance(mine, dict) else None
    for part in (KNOWN_RODS.get(rod), own):
        if isinstance(part, dict):
            out.update({k: v for k, v in part.items() if k in out and v and isinstance(v, type(out[k]))})
    if out["reel"] not in dict(REELS):
        out["reel"] = ""
    return out


def lullaby_strip(rgb, w, h, scale, left, track, y):
    """
    The Lullaby's reel: a pastel bar over most of a dark track. Two things on it look alike: the star
    in the middle of the bar, and the fish, a black line that also crosses the bar's white edges.
    left: screen x of the picture's edge; y: the row of the reel's middle in the picture.
    """
    tw = track[1] - track[0]
    a, b = max(0, int(round((track[0] - left) * scale))), min(w, int(round((track[1] - left) * scale)))
    unit = tw / 402.0 * scale

    def row(dy):
        i = 3 * (min(h - 1, max(0, int(round(y + dy * unit)))) * w)
        r = rgb[i + 3 * a:i + 3 * b]
        return [max(c) for c in zip(r[0::3], r[1::3], r[2::3])]
    edge = [row(-12), row(12)]
    if min(sum(v >= 228 for v in e) for e in edge) < 0.65 * (b - a):         # its white edges are not there
        return Reading(None, None, None)
    mid = [row(-5), row(0), row(5)]
    lit = [sum(m[i] >= 200 for m in mid) >= 2 for i in range(b - a)]
    n, need = len(lit), int(10 * unit)
    if not 0.1 * n <= n - sum(lit) <= 0.45 * n:     # some of the dark track always shows: bright scenery has none
        return Reading(None, None, None)

    def begin(order):
        run = 0
        for k, i in enumerate(order):
            run = run + 1 if lit[i] else 0
            if run >= need:
                return i - (need - 1 if order.step > 0 else 1 - need)
        return None
    p, q = begin(range(0, n)), begin(range(n - 1, -1, -1))
    if p is None or q - p < 0.4 * n or sum(lit[p:q + 1]) < 0.75 * (q - p):
        return Reading(None, None, None)
    rows = edge + [row(-9), row(9), mid[1]]
    dark, best, start = [sum(r[i] <= 172 for r in rows) >= 4 and max(e[i] for e in edge) < 200 for i in range(n)], None, None
    for i, on in enumerate(dark + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if 3 * unit <= i - start <= 16 * unit and (best is None or i - start > best[1] - best[0]):
                best = (start, i)
            start = None
    at = lambda i: left + (a + i) / float(scale)
    fill = row(26)[int(0.224 * n):int(0.77 * n)]
    k = 0
    for i in range(0, len(fill), 2):
        if fill[i] < 110 and max(fill[i:i + 7]) < 110:
            break
        k = i + 2
    fish = at((best[0] + best[1]) / 2.0) if best else None
    return Reading(fish, (at(p), at(q + 1)), min(1.0, k / float(len(fill))))


class Metronome(object):
    """
    Lullaby: a pendulum swings over a black half circle above the reel. The coloured pieces of it are
    the sections: a click while the pendulum is over one is a beat, anywhere else it costs 5%. How
    many there are, where, and how fast it swings depend on the mode, so all of it is read here.
    """
    USUAL = (0.795, 1.59)                           # measured in the game; the wiki: some modes swing half as fast
    FIRST, LAST, STEP = 12, 168, 2                  # the part of the half circle above the reel, in degrees from the right

    def __init__(self, left, right, y, known=None):
        tw = right - left
        self.cx, self.cy = (left + right) / 2.0, y - 0.0075 * tw
        self.spots = []
        for a in range(self.FIRST, self.LAST + 1, self.STEP):
            c, s = math.cos(math.radians(a)) * tw, math.sin(math.radians(a)) * tw
            self.spots.append([(self.cx + r * c, self.cy - r * s) for r in (0.1816, 0.1915, 0.2015)])
        self.moon = [(self.cx + r * tw * math.cos(math.radians(a)), self.cy - r * tw * math.sin(math.radians(a)))
                     for a, r in ((60, 0.1), (120, 0.1), (90, 0.149))]
        self.box = (self.cx - 0.23 * tw, self.cy - 0.23 * tw, 0.46 * tw, 0.23 * tw)
        self.looks, self.bright = 0, [0] * len(self.spots)
        self.obs, self.sections, self.swing = [], [], None      # swing: (seconds for there and back, a, b)
        self.period, self.off = known, None
        self.bad = self.lost = 0
        self.lag = 0.03                             # from a press until the game counts it, against the picture
        self.red, self.flashes, self.last = 0.0, 0, 0.0
        self.presses, self.misses, self.told = [], [], []

    def look(self, t, rgb, w, h, scale):
        """One picture of the box. Returns True if the half circle is there."""
        x0, y0 = self.box[0], self.box[1]

        def at(p):
            x, y = int((p[0] - x0) * scale), int((p[1] - y0) * scale)
            i = 3 * (min(h - 1, max(0, y)) * w + min(w - 1, max(0, x)))
            return rgb[i], rgb[i + 1], rgb[i + 2]
        lit = [sum(max(at(p)) >= 45 for p in three) >= 2 for three in self.spots]
        if sum(lit) > 0.6 * len(lit):
            return False
        self.looks, self.last = self.looks + 1, t
        for i, on in enumerate(lit):
            self.bright[i] += on
        moon = [at(p) for p in self.moon]
        red = max(c[0] - (c[1] + c[2]) / 2.0 for c in moon)
        if red > 25 and red > self.red + 12:        # it flashes red after a click off the beat
            self.flashes += 1
            before = [p for p in self.presses if 0.03 < t - p < 0.4]
            if before and before[-1] not in self.misses:
                self.misses.append(before[-1])
        self.red = red
        if self.looks < 5:
            return True
        fixed = [b >= 0.8 * self.looks for b in self.bright]
        runs, start = [], None
        for i, on in enumerate(fixed + [False]):
            if on and start is None:
                start = i
            elif not on and start is not None:
                if i - start >= 3:
                    runs.append((start, i - 1))
                start = None
        self.sections = [(self.FIRST + a * self.STEP, self.FIRST + b * self.STEP) for a, b in runs]
        # the pendulum is what else covers the black
        start, best = None, None
        for i, on in enumerate(lit + [False]):
            if on and start is None:
                start = i
            elif not on and start is not None:
                mine = [k for k in range(start, i) if not fixed[k]]
                if len(mine) >= 3 and (best is None or len(mine) > len(best[2])):
                    best = (start, i - 1, mine)
                start = None
        if best:
            a, b, mine = best
            if len(mine) == b - a + 1:
                angle = self.FIRST + self.STEP * (a + b) / 2.0 if b - a <= 12 else None
            elif not fixed[b]:                      # half over a section: go by the side that sticks out
                angle = self.FIRST + self.STEP * b - 8.0
            elif not fixed[a]:
                angle = self.FIRST + self.STEP * a + 8.0
            else:
                angle = None
            if angle is not None and (not self.obs or t > self.obs[-1][0] + 0.005):
                self.obs.append((t, angle))
                self.obs = [p for p in self.obs if t - p[0] < 2.6]
                self.fit()
        return True

    def fit(self):
        """Which swing explains the last looks best?"""
        if len(self.obs) < 6 or self.obs[-1][0] - self.obs[0][0] < 0.45:
            return
        t0 = self.obs[-1][0]
        pts = [(t - t0, a - 90.0) for t, a in self.obs]

        def off(period, use):
            w = 2 * math.pi / period
            ss = sc = cc = ys = yc = 0.0
            rows = []
            for t, y in use:
                s, c = math.sin(w * t), math.cos(w * t)
                rows.append((s, c, y))
                ss, sc, cc, ys, yc = ss + s * s, sc + s * c, cc + c * c, ys + y * s, yc + y * c
            det = ss * cc - sc * sc
            if det < 0.05 * len(use):
                return None
            a, b = (ys * cc - yc * sc) / det, (yc * ss - ys * sc) / det
            if not 45 <= math.hypot(a, b) <= 105:
                return None
            miss = [abs(a * s + b * c - y) for s, c, y in rows]
            return sum(min(30.0, m) for m in miss) / len(miss), period, a, b, miss
        if self.swing:
            tries = [self.swing[0] * (1 + 0.004 * k) for k in range(-4, 5)]
        elif self.lost < 2:
            tries = [p * (1 + 0.006 * k) for p in ([self.period] if self.period else self.USUAL) for k in range(-5, 6)]
        else:
            tries = [0.5 * 1.018 ** k for k in range(98)]
        found = [f for f in (off(p, pts) for p in tries) if f]
        if not found:
            return
        best = min(found, key=lambda f: f[0])
        use = [p for p, m in zip(pts, best[4]) if m < 22]
        if 6 <= len(use) < len(pts):
            best = off(best[1], use) or best
        self.off = best[0]
        if best[0] <= (14.0 if self.swing or self.lost < 2 else 9.0):
            self.swing, self.bad = (best[1], best[2], best[3], t0), 0
        else:
            self.bad += 1
            if self.bad >= 8:
                self.swing = self.period = None     # another mode, another swing
                self.lost, self.bad = self.lost + 1, 0

    def ready(self):
        return self.swing is not None and bool(self.sections) and self.looks >= 5

    def angle(self, t):
        period, a, b, t0 = self.swing
        w = 2 * math.pi * (t - t0) / period
        return 90.0 + a * math.sin(w) + b * math.cos(w)

    def beats(self, start, end):
        """[(from, to, middle), ...]: when a press counts, in press time."""
        period, a, b, t0 = self.swing
        size, w = max(1.0, math.hypot(a, b)), 2 * math.pi / period
        at = t0 - self.lag + math.atan2(a, b) / w       # when it is as far left (180 degrees) as it goes
        size = min(92.0, max(size, 74.0)) if any(lo <= self.FIRST + 2 or hi >= self.LAST - 2 for lo, hi in self.sections) else size
        out = []
        n0, n1 = int(math.floor((start - at) / period)) - 1, int(math.ceil((end - at) / period)) + 1
        for lo, hi in self.sections:
            for n in range(n0, n1 + 1):
                turn = at + n * period
                spans = []
                if hi >= self.LAST - 2:
                    d = math.acos(max(-1.0, min(1.0, (lo - 90.0) / size))) / w
                    spans.append((turn - d, turn + d))
                elif lo <= self.FIRST + 2:
                    d = math.acos(max(-1.0, min(1.0, (90.0 - hi) / size))) / w
                    spans.append((turn + period / 2 - d, turn + period / 2 + d))
                else:                               # it passes this one on the way there and on the way back
                    d1 = math.acos(max(-1.0, min(1.0, (hi - 90.0) / size))) / w
                    d2 = math.acos(max(-1.0, min(1.0, (lo - 90.0) / size))) / w
                    if d2 - d1 > 0.01:
                        spans += [(turn + d1, turn + d2), (turn - d2, turn - d1)]
                for p, q in spans:
                    trim = 0.25 * (q - p)
                    if q - trim >= start and p + trim <= end:
                        out.append((p + trim, q - trim, (p + q) / 2.0))
        return sorted(out)

    def apart(self):
        """How close to a press another one is still the same beat."""
        return min(0.14, 0.3 * self.swing[0] / max(1, len(self.sections))) if self.swing else 0.1


BEAT_WORTH = 1.0                                    # a beat hit, against keeping the bar centred on the fish


class ItemPlan(object):
    """
    Ollie Otter's items: what the bar has to cover right now. An item fills in a bit over four
    seconds under the bar and loses little without it, so there is time. If the fish would be caught
    first, the bar leaves it for a while, stays on the item and lets the progress run back.
    """
    HIGH, APART, LOW = 0.60, 0.50, 0.38             # leave the fish from here on (both in reach, too far apart); back to it here

    def __init__(self, rates=None):
        self.x = self.fill = None
        self.seen = self.tries = 0                  # looks that showed an item; how often it left the fish
        self.last, self.top, self.done, self.away = 0.0, 0.0, False, False
        self.lately, self.old = [], None
        self.up, self.down, self.rate = 0.15, 0.12, 0.22        # a second: progress on the fish, off it, the item's meter
        if rates:                                   # as measured in the reels before
            self.up, self.down = rates
        self.since = self.span = None
        self.sure, self.meters = False, 0           # its meter was seen, how often: only then it is an item
        self.hint, self.touch, self.no = None, 0.0, []      # something on the track without a meter; how long the bar was on it; places that were nothing
        self.before = None
        self.good = self.fish = None                # last believable progress and fish, and when
        self.other, self.gone = None, False         # a meter somewhere else; not seen for a while
        self.rose, self.under, self.marks = False, 0.0, []      # its meter fills: a real item; how long the bar was on it, and what the meter showed
        self.off, self.fakes = 0.0, []              # how long it wasn't; (place, until when to leave it alone)
        self.trace = []

    def measure(self, t, progress, bar, fish):
        """How fast the progress goes up with the fish in the bar, and down without it."""
        if progress is None or bar is None or fish is None or not 0.04 < progress < 0.96:
            self.span = None
            return
        on = bar[0] <= fish <= bar[1]
        if self.span is None or self.span[2] != on:
            self.span = (t + 0.15, None, on)        # it takes a moment to turn round
        elif t >= self.span[0]:
            if self.span[1] is None:
                self.span = (t, progress, on)
            elif t - self.span[0] >= 0.5:
                rate = (progress - self.span[1]) / (t - self.span[0])
                if on and rate > 0.02:
                    self.up += 0.3 * (min(1.0, rate) - self.up)
                elif not on and rate < -0.01:
                    self.down += 0.3 * (min(1.0, -rate) - self.down)
                self.span = (t, progress, on)

    def look(self, t, item, progress, bar, fish):
        """item: (place in track widths, how full or None) or None. Returns "fish", "both" or "item"."""
        self.measure(t, progress, bar, fish)
        if progress is not None and (self.good is None or abs(progress - self.good[1]) < 0.15 or t - self.good[0] > 0.7):
            self.good = (t, progress)               # single looks jump to 0
        elif self.good is not None:
            progress = min(1.0, self.good[1] + (0.0 if self.away else self.up * (t - self.good[0])))
        if fish is not None:
            self.fish = (t, fish)
        elif self.fish is not None and t - self.fish[0] < 0.7:
            fish = self.fish[1]
        mode = self.decide(t, item, progress, bar, fish)
        if self.sure and (not self.trace or t - self.trace[-1][0] >= 0.4):
            self.trace.append((t, progress, self.fill if t - self.last < 0.2 else None, mode))
        return mode

    def proof(self, t, item, bar):
        """A real item's meter fills steadily under the bar. One that only jumps about is scenery: leave it alone."""
        dt = min(0.2, t - self.before)
        if not bar[0] + 0.02 <= self.x <= bar[1] - 0.02:
            self.off += dt
            if self.off > 1.0:                      # it has run back since: start again
                self.under, self.marks = 0.0, []
            return
        self.off = 0.0
        self.under += dt
        if item is not None and item[1] is not None and abs(item[0] - self.x) < 0.05:
            self.marks.append((self.under, item[1]))
        if self.under < 1.7:
            return
        early = sorted(f for u, f in self.marks if u <= 0.7)
        late = sorted(f for u, f in self.marks if u >= self.under - 0.7)
        if len(early) >= 3 and len(late) >= 3:
            if late[len(late) // 2] >= early[len(early) // 2] + 0.11 and late[len(late) // 4] >= early[len(early) // 2] + 0.05:
                self.rose = True
                return
        elif self.under < 3.0:                      # not seen often enough to tell
            return
        self.fakes.append((self.x, t + (3.0 if len(self.fakes) < 1 else 99.0)))
        self.x = self.fill = self.old = self.hint = None
        self.sure, self.lately, self.top, self.under, self.marks = False, [], 0.0, 0.0, []

    def decide(self, t, item, progress, bar, fish):
        steady = 0
        if item is not None and any(abs(q[0] - item[0]) < 0.06 and t < q[1] for q in self.fakes):
            item = None
        if item is not None and not self.done:
            if item[1] is not None:
                self.meters += 1
                self.lately = [q for q in self.lately if t - q[0] <= 0.6] + [(t, item[0])]
                steady = sum(1 for q in self.lately if abs(q[1] - item[0]) < 0.025)     # orange things also flicker by
                if steady >= 5 and not self.sure:
                    self.x, self.since, self.sure, self.away = item[0], t, True, False
                elif self.sure and abs(self.x - item[0]) >= 0.05 and t - self.last > 0.4:
                    o = self.other                  # the first one was something else
                    self.other = o = (o[0], o[1] + 1) if o is not None and abs(o[0] - item[0]) < 0.03 else (item[0], 1)
                    if o[1] >= 3:
                        self.x, self.fill, self.old, self.top, self.other = item[0], None, None, 0.0, None
                        self.rose, self.under, self.marks = False, 0.0, []
            elif self.x is None and not any(abs(q - item[0]) < 0.08 for q in self.no):
                h = self.hint                       # without a meter it may be a scrap of the bar or the fish
                if h is None or abs(h[1] - item[0]) > 0.02 or t - h[2] > 0.3:
                    self.hint = (t, item[0], t, 1)
                else:
                    self.hint = (h[0], h[1], t, h[3] + 1)
                    if h[3] >= 4 and t - h[0] >= 0.35:
                        self.x, self.since, self.touch = item[0], t, 0.0
            if self.x is not None and abs(self.x - item[0]) < 0.05 and (not self.gone or steady >= 5):
                self.x += 0.3 * (item[0] - self.x)
                self.last, self.seen, self.gone = t, self.seen + 1, False
                if item[1] is not None and (self.fill is None or abs(item[1] - self.fill) < 0.25 or t - self.old[0] > 0.5):
                    self.fill, self.old = item[1], (t, item[1])
                    self.top = max(self.top, item[1])
        if self.x is not None and not self.sure and bar is not None:
            if self.before is not None and bar[0] + 0.02 <= self.x <= bar[1] - 0.02:
                self.touch += min(0.2, t - self.before)
            if self.touch > 0.6 or t - self.since > 4.0:    # the bar is on it and no meter: nothing there
                self.no.append(self.x)
                self.x = self.hint = None
        if self.sure and not self.rose and self.x is not None and bar is not None and self.before is not None:
            self.proof(t, item, bar)
        self.before = t
        if self.x is None or self.done:
            self.away = False
            return "fish"
        if self.top >= 0.9 and t - self.last > 0.25:                # its meter goes away once it is full
            self.done, self.away = True, False
            return "fish"
        if t - self.last > (2.5 if self.meters >= 20 else 1.2):       # hidden for so long? Carry on, but take it up again
            self.gone, self.away = True, False
        if self.gone:
            return "fish"
        if progress is None or bar is None or fish is None:
            return "item" if self.away else "both"
        need = (1.03 - (self.fill or 0.0)) / self.rate + 0.2
        enough = (1.0 - progress) / self.up > 1.25 * need + 0.2
        apart = abs(fish - self.x) > 0.88 * (bar[1] - bar[0])
        if self.away:
            if progress <= max(self.LOW, 0.12 + 1.3 * self.down) or enough and not apart:
                self.away = False
        elif progress >= (self.APART if apart else self.HIGH) and not (enough and not apart):
            self.away, self.tries = True, self.tries + 1
        return "item" if self.away else "fish" if apart else "both"


class AdaptiveController(object):
    """
    Keeps the bar on the fish by predicting the bar's motion.

    Measured in the game: the bar speeds up to the right while the mouse is held and
    equally fast to the left while released (about 1.6 track widths/s^2), bounces off
    the ends at about 0.6 of its speed, and reacts about 0.08 s after a click. The
    acceleration and delay are checked against every frame and re-chosen from ACCELS
    and DELAYS, so rods that behave differently need no tuning.
    """
    ACCELS = (0.8, 1.0, 1.25, 1.6, 2.0, 2.5, 3.2, 4.0)
    DELAYS = (0.05, 0.085, 0.12, 0.16, 0.2, 0.25)
    BOUNCE = 0.6
    DT = 0.02

    def __init__(self, left, right, horizon=0.6, flips=False, gap=0.0):
        self.gap = gap                    # Requiem: never press or release sooner than this after the last time
        self.left, self.right = float(left), float(right)
        self.flips = flips                # Dreambreaker: partway through, holding pushes it left
        self.push, self.stuck = None, None
        self.span = self.right - self.left
        self.horizon = max(0.5, horizon)
        self.accel, self.delay = 1.6, 0.085
        self.errs = dict(((a, d), 0.0 if (a, d) == (1.6, 0.085) else 2e-5)
                         for a in self.ACCELS for d in self.DELAYS)
        self.samples = 0
        self.hist = []                    # (time, bar centre, fish), in track widths
        self.cmds = [(-1e9, False)]       # (time, held)
        self.first = None
        self.moving = False
        self.v_start = 0.0
        self.half = 0.1
        self.action = False
        self.speeds = None                # bar and fish now, for the recording only
        self.track = None                 # (time, place, speed) at the last look, see update()
        self.item = None                  # Ollie Otter: ("both" or "item", its place), see ItemPlan
        self.must = 1.0                   # how much more than a note a place counts: Noiseform's zones come first
        self.turn = self.again = None     # when the plan wants the button the other way round, and back
        self.beat, self.beat_used, self.beat_apart, self.low = None, [], 0.12, False     # Lullaby: see _beats()

    # what the rest of the program reports and remembers between reels
    @property
    def a_hold(self):
        return self.accel * self.span

    @property
    def a_rel(self):
        return -self.accel * self.span

    def remember(self, accel, delay=None):
        self.accel = min(self.ACCELS, key=lambda a: abs(a - accel))
        if delay is not None:
            self.delay = delay
        for key in self.errs:
            self.errs[key] = 0.0 if key == (self.accel, self.delay) else 2e-5

    def _item_cost(self, px, err):
        """One step of the plan with an item on the track: err is how far the fish is from the bar's middle."""
        way, half = self.item[0], self.half
        off = abs(px - self.item[1])
        cost = 0.1 * off * off
        over = off - 0.8 * half
        if over > 0:
            cost += 0.12 * min(1.0, over / (0.15 * half)) + 2.0 * over * over + 0.3 * over
        if way == "both":
            over = err - 0.75 * half
            if over > 0:                            # the fish comes first
                cost += 0.3 * min(1.0, over / (0.2 * half)) + 4.0 * over * over + 0.5 * over
        else:
            over = 1.06 * half - err
            if over > 0:                            # off the fish, or it is caught too soon
                cost += 0.16 * min(1.0, over / (0.2 * half)) + 0.2 * over
        return cost

    def _measure(self):
        """For a rod that flips: how hard holding pushes the bar right now (negative = left).
        Fitted to the last frames away from the walls. At a wall, not coming off it tells."""
        t, x = self.hist[-1][:2]
        lo, hi = self.half + 0.008, 1.0 - self.half - 0.008
        delay = 0.08
        if not lo < x < hi:
            act = self._held(t - delay)
            if self.stuck is None or self.stuck[1:] != (act, x <= lo):
                self.stuck = (t, act, x <= lo)
            elif t - self.stuck[0] >= 0.4:          # resting at this wall under a steady command:
                sign = -1 if act == (x <= lo) else 1            # that command pushes it there
                if (self.push or 0.01) * sign <= 0 or self.push is None:
                    self.push = 0.8 * sign
            return
        self.stuck = None
        use = []
        for p in reversed(self.hist):
            if not lo < p[1] < hi or t - p[0] > 1.4 or len(use) == 9:
                break
            if not use or use[0][0] - p[0] > 0.05:      # the live view brings more looks: spread them out
                use.insert(0, p)
        if len(use) < 6:
            return
        # x = x0 + v t + push * s(t), where s is the path of a unit push under the given commands
        rows, v, s, at = [], 0.0, 0.0, use[0][0]
        for p in use:
            while at < p[0] - 1e-9:
                h = min(0.01, p[0] - at)
                v += (1 if self._held(at + 0.5 * h - delay) else -1) * h
                s += v * h
                at += h
            rows.append((p[0] - use[0][0], s, p[1]))
        n = float(len(rows))
        mt, ms, mx = (sum(q[i] for q in rows) / n for i in range(3))
        tt = sum((q[0] - mt) ** 2 for q in rows)
        ts = sum((q[0] - mt) * (q[1] - ms) for q in rows)
        ss = sum((q[1] - ms) ** 2 for q in rows)
        tx = sum((q[0] - mt) * (q[2] - mx) for q in rows)
        sx = sum((q[1] - ms) * (q[2] - mx) for q in rows)
        left = ss - ts * ts / tt if tt > 0 else 0.0
        if left <= 1e-7:
            return
        push = (sx - ts * tx / tt) / left
        slope = (tx - push * ts) / tt
        off = sum((q[2] - mx - slope * (q[0] - mt) - push * (q[1] - ms)) ** 2 for q in rows)
        sure = math.sqrt((off / (n - 3) + 1e-6) / left)
        if abs(push) > 2 * sure and abs(push) > 0.05:
            self.push = push

    def _held(self, t):
        for when, act in reversed(self.cmds):
            if when <= t:
                return act
        return False

    def _advance(self, x, v, t0, t1, accel, delay):
        """Move the bar from t0 to t1 under the commands already given."""
        lo, hi = self.half, 1.0 - self.half
        while t1 - t0 > 1e-6:
            h = min(self.DT, t1 - t0)
            v += (accel if self._held(t0 + 0.5 * h - delay) else -accel) * h
            x += v * h
            if x < lo:
                x, v = lo, -self.BOUNCE * v
            elif x > hi:
                x, v = hi, -self.BOUNCE * v
            t0 += h
        return x, v

    def _state(self, pts, accel, delay):
        """Position and speed at the last of these points (least squares, with the known
        acceleration taken out). Points before a wall contact are ignored."""
        lo, hi = self.half + 0.004, 1.0 - self.half - 0.004
        use = [pts[-1]]
        for p in reversed(pts[:-1]):
            if not lo < p[1] < hi or not lo < use[0][1] < hi:
                break
            use.insert(0, p)
        x1 = use[-1][1]
        if len(use) < 2:
            if len(pts) < 2:
                return x1, self.v_start
            if pts[-1][0] - pts[-2][0] <= 0:
                return x1, 0.0
            return x1, (x1 - pts[-2][1]) / (pts[-1][0] - pts[-2][0])
        # shift[i] = how far the known acceleration alone moves the bar between point i and the end
        t1 = use[-1][0]
        ts, xs = [], []
        dv = dx = 0.0
        ts.append(0.0)
        xs.append(x1)
        for i in range(len(use) - 2, -1, -1):
            h = use[i + 1][0] - use[i][0]
            # going back in time from a state with speed v: x(t-h) = x - v h + a h^2 / 2,
            # in small steps, because the button may change more than once between two pictures
            parts = max(1, int(math.ceil(h / 0.012)))
            h /= parts
            for k in range(parts):
                a = accel if self._held(use[i + 1][0] - (k + 0.5) * h - delay) else -accel
                dx = dx - dv * h + 0.5 * a * h * h
                dv -= a * h
            ts.append(use[i][0] - t1)
            xs.append(use[i][1] - dx)
        n = float(len(ts))
        mt, mx = sum(ts) / n, sum(xs) / n
        var = sum((t - mt) ** 2 for t in ts)
        v = sum((t - mt) * (x - mx) for t, x in zip(ts, xs)) / var if var > 0 else 0.0
        return mx - v * mt, v

    def turned(self, when):
        """The button was switched at the planned moment, between two pictures."""
        self.action = not self.action
        self.cmds.append((when, self.action))

    def _beats(self, now, x, v, acc, f, fv, lead):
        """Lullaby: a press counts as a click for its metronome. On a section of it that is worth
        something, anywhere else it costs 5%. Letting go is free. So this may let go at any time,
        but presses only while the pendulum is over a section, and on as many of them as it can
        without letting the fish out of the bar."""
        dt, half = 0.025, self.half
        lo, hi, steps = half, 1.0 - half, 48
        fish = [min(1.0, max(0.0, f + fv * min(lead + k * dt, 0.3))) for k in range(steps)]
        near = [min(hi, max(lo, p)) for p in fish]
        spots, plan = [], self.beat(now, now + steps * dt)      # (step, which beat, exactly when) a press would count
        price = {}
        if plan is None:                            # the pendulum isn't measured yet: as few presses as possible
            spots, worth = [(k, k, now + k * dt) for k in range(0, steps, 4)], -0.15
        else:
            worth = BEAT_WORTH
            for a, b, mid in plan:
                if any(abs(mid - u) < self.beat_apart for u in self.beat_used[-6:]):
                    continue
                for at in ((a, mid, b) if a > now else (now, mid, b) if mid > now else (now, b) if b > now else ()):
                    k = int(math.ceil((at - now) / dt - 1e-6))
                    if k < steps:
                        spots.append((k, mid, at))
            if self.low:                            # the fish is getting away: that matters more than a wrong click
                for k in range(0, steps, 4):
                    price[-1 - k] = -0.5
                    spots.append((k, -1 - k, now + k * dt))
            spots.sort()
        best = None

        def run(x, v, push, k, until):
            cost = 0.0
            until = min(until, steps)
            while k < until:
                v += push * dt
                x += v * dt
                if x < lo:
                    x, v = lo, -self.BOUNCE * v
                elif x > hi:
                    x, v = hi, -self.BOUNCE * v
                over = abs(x - near[k]) - 0.5 * half
                if over > 0:
                    cost += 40.0 * over * over
                if abs(x - fish[k]) > 0.9 * half and near[k] == fish[k]:
                    cost += 0.6
                k += 1
            return x, v, k, cost

        def close(x, v, cost, plan):
            nonlocal best
            cost += 0.25 * v * v + 1.5 * (x - near[-1]) ** 2
            if best is None or cost < best[0]:
                best = (cost, plan)

        offs = (2, 4, 6, 9, 13, 18, 25)
        if self.action:                             # held: let go now or later, then press on a section
            for k1 in (0, 1, 2, 3, 5, 7, 10, 14, 19, 26, steps):
                a = run(x, v, acc, 0, k1)
                if k1 >= steps:
                    close(a[0], a[1], a[3], (None, None))
                    continue
                b = run(a[0], a[1], -acc, k1, steps)
                close(b[0], b[1], a[3] + b[3], (k1, None))
                for k2, name, _ in spots:
                    if k2 <= k1:
                        continue
                    b = run(a[0], a[1], -acc, k1, k2)
                    for more in offs:
                        c = run(b[0], b[1], acc, k2, k2 + more)
                        d = run(c[0], c[1], -acc, k2 + more, steps)
                        close(d[0], d[1], a[3] + b[3] + c[3] + d[3] - price.get(name, worth) * (1 - 0.3 * k2 / steps), (k1, k2))
        else:
            a = run(x, v, -acc, 0, steps)
            close(a[0], a[1], a[3], (None, None))
            for k1, name, _ in spots:
                a = run(x, v, -acc, 0, k1)
                for more in offs:
                    b = run(a[0], a[1], acc, k1, k1 + more)
                    c = run(b[0], b[1], -acc, k1 + more, steps)
                    got = a[3] + b[3] - price.get(name, worth) * (1 - 0.3 * k1 / steps)
                    close(c[0], c[1], got + c[3], (k1, k1 + more))
                    for k3, other, _ in spots:
                        if other != name and k3 > k1 + more:
                            c = run(b[0], b[1], -acc, k1 + more, k3)
                            d = run(c[0], c[1], acc, k3, steps)
                            close(d[0], d[1], got + c[3] + d[3] - price.get(other, worth) * (1 - 0.3 * k3 / steps), (k1, k1 + more))
        k1, k2 = best[1]
        exact = lambda k: min([at for q, _, at in spots if q == k] or [now + k * dt])
        first = None if k1 is None else now + k1 * dt if self.action else exact(k1)
        then = None if k2 is None or k2 >= steps else exact(k2) if self.action else now + k2 * dt
        if k1 == 0:
            self.action = not self.action
            self.cmds.append((now, self.action))
            del self.cmds[:-400]
            self.turn = then
        elif k1 is not None:
            self.turn, self.again = first, then
        return self.action

    def _notes(self, now, x, v, acc, f, fv, lead, aims):
        """Pinion's Aria: a missed note costs as much as a few seconds away from the fish. So plan the next
        three switches: under each note when it lands, and on the fish the rest of the time."""
        dt, half = 0.03, self.half
        lo, hi = half, 1.0 - half
        first = now + self.delay                        # when the plan's first step begins
        due = [(n, (when - first) / dt) for n, when in aims if when > first - 0.03]
        steps = int(min(46, max([20] + [k + 4 for _, k in due[:1]])))
        fish = [min(1.0, max(0.0, f + fv * min(lead + k * dt, 0.3))) for k in range(steps)]
        land = {}
        for n, k in due:
            for off, part in ((-2, 0.25), (-1, 0.25), (0, 0.25), (1, 0.25)):    # it has some size, and the time is a guess
                if 0 <= int(round(k)) + off < steps:
                    land.setdefault(int(round(k)) + off, []).append((min(hi + 0.7 * half, max(lo - 0.7 * half, n)), part))
        near, out, push0 = 0.8 * half, 0.95 * half, acc * dt

        def run(x, v, push, k, until):
            cost = 0.0
            while k < until:
                v += push
                x += v * dt
                if x < lo:
                    x, v = lo, -self.BOUNCE * v
                elif x > hi:
                    x, v = hi, -self.BOUNCE * v
                d = abs(x - fish[k])
                cost += dt * (0.3 * d * d / (half * half) if d <= near else 0.2 + 1.0 * min(1.0, (d - near) / (out - near))
                              + 0.5 * d)
                for n, part in land.get(k, ()):
                    over = abs(x - n) - 0.7 * half
                    if over > 0:
                        cost += self.must * part * (3.0 * min(1.0, over / (0.25 * half)) + 6.0 * over)
                k += 1
            return x, v, k, cost
        best = None
        for hold in (True, False):
            push = push0 if hold else -push0
            xa, va, ka, ca = x, v, 0, 0.0
            for s1 in (1, 2, 3, 5, 7, 9, 12, 15, 19, 24, 30, 46):
                if s1 > steps and ka >= steps:
                    break
                xa, va, ka, more = run(xa, va, push, ka, min(s1, steps))
                ca += more
                if best is not None and ca >= best[0]:
                    break
                xb, vb, kb, cb = xa, va, ka, ca
                for s2 in (2, 4, 7, 10, 14, 19, 25, 46):
                    xb, vb, kb, more = run(xb, vb, -push, kb, min(s1 + s2, steps))
                    cb += more
                    if best is not None and cb >= best[0]:
                        break
                    xc, vc, _, cc = run(xb, vb, push, kb, steps)
                    cost = cb + cc + 0.15 * vc * vc
                    if best is None or cost < best[0]:
                        best = (cost, hold, s1, s1 + s2)
                    if kb >= steps:
                        break
        self.action = best[1]
        if best[2] < steps:
            self.turn = now + best[2] * dt
            if best[3] < steps:
                self.again = now + best[3] * dt
        if self.cmds[-1][1] != self.action:
            self.cmds.append((now, self.action))
            del self.cmds[:-400]
        return self.action

    def update(self, t, fish, bar, now=None, aims=None):
        """t: when the frame was captured, now: when the decision takes effect."""
        now = t if now is None else now
        self.turn = self.again = None
        x = ((bar[0] + bar[1]) / 2.0 - self.left) / self.span
        f = (fish - self.left) / self.span
        half = (bar[1] - bar[0]) / 2.0 / self.span
        self.half = min(0.48, max(0.02, half))
        if self.first is None:
            self.first = x
        if not self.moving:               # the bar stands still for the first second or two
            if self.gap and abs(x - self.first) < 0.012:
                self.hist = [(t, x, f)]
                due = self.cmds[-1][0] + self.gap
                if now >= due and (abs(f - x) <= 0.03 or self.action != (f > x)):
                    self.action = not self.action
                    self.cmds.append((now, self.action))
                    del self.cmds[:-400]
                return self.action
            if self.beat and abs(x - self.first) < 0.012:   # every press is a click for the metronome: wait
                self.hist = [(t, x, f)]
                if abs(f - x) > 0.6 * self.half and self.action != (f > x):
                    self.action = f > x
                    self.cmds.append((now, self.action))
                return self.action
            if abs(x - self.first) < 0.012:
                # Alternate, so that it doesn't shoot off to one side when it's let go.
                self.hist = [(t, x, f)]
                if aims and abs(aims[0][0] - x) > 0.6 * self.half:
                    self.action = aims[0][0] > x    # the first note is on its way: no time to lose
                elif abs(f - x) > 0.03:
                    self.action = f > x
                else:
                    self.action = not self.action
                self.cmds.append((now, self.action))
                del self.cmds[:-400]
                return self.action
            else:
                self.moving = True        # it has been speeding up from a standstill
                d = x - self.first
                self.v_start = math.copysign(math.sqrt(2 * self.accel * abs(d)), d)
                self.hist = []
        if self.hist and t <= self.hist[-1][0]:
            return self.action
        if self.hist and t - self.hist[-1][0] > 0.25:
            self.hist, self.v_start = [], 0.0
        self.hist.append((t, x, f))
        del self.hist[:-40]

        # which acceleration and delay explain the last few frames best?
        past = [p for p in self.hist if p[0] <= t - 0.35]        # by the clock: at few looks a second, six looks
        if self.moving and len(past) >= 4:                       # ahead was most of a second, with a bounce or two
            self.samples += 1
            for i, ((a, d), old) in enumerate(self.errs.items()):
                if (i + self.samples) % 3:          # a third of them each time: there are 48, and the Air is slow
                    continue
                px, pv = self._state(past[-5:], a, d)
                px, _ = self._advance(px, pv, past[-1][0], t, a, d)
                self.errs[(a, d)] = 0.93 * old + min(0.01, (px - x) ** 2)
            best = min(self.errs, key=self.errs.get)
            if self.errs[best] < 0.85 * self.errs[(self.accel, self.delay)]:
                self.accel, self.delay = best

        acc, dly = self.accel, self.delay
        if self.flips:
            self._measure()
            push = 0.4 if self.push is None else self.push
            acc, dly = math.copysign(min(2.0, max(0.3, abs(push))), push), 0.08
        x0, v0 = self._state(self.hist[-6:], acc, dly) if self.moving else (x, 0.0)
        if not (self.flips or self.gap):
            if self.moving and self.track is not None and 0 < t - self.track[0] < 0.3:
                # Bouncing off an end between two looks fools the fit above: it sees one smooth curve.
                # So carry the last state on, bounce and all, and go by that if it lands where the bar is.
                tx, tv = self._advance(self.track[1], self.track[2], self.track[0], t, acc, dly)
                tv += 0.4 * (x - tx) / max(0.05, t - self.track[0])
                if abs(x - tx) < 0.04 and abs(tv - v0) > 0.25:
                    x0, v0 = x, tv
            self.track = (t, x0, v0) if self.moving else None
        x0, v0 = self._advance(x0, v0, t, now + dly, acc, dly)

        # where is the fish heading?
        pts = self.hist[-6:]
        fv = 0.0
        if len(pts) >= 3:
            n = float(len(pts))
            mt, mf = sum(p[0] for p in pts) / n, sum(p[2] for p in pts) / n
            var = sum((p[0] - mt) ** 2 for p in pts)
            fv = sum((p[0] - mt) * (p[2] - mf) for p in pts) / var if var > 0 else 0.0
        lead = now + dly - t
        self.speeds = (v0, fv)
        if self.gap:
            return self._taps(now, x0, v0, acc, f, fv, lead)
        if self.beat:
            return self._beats(now, x0, v0, acc, f, fv, lead)
        if aims is not None and self.moving:
            return self._notes(now, x0, v0, acc, f, fv, lead, aims)

        # try "this now, then the other from time s on" for several s, both ways round
        lo, hi = self.half, 1.0 - self.half
        steps = int(self.horizon / self.DT)
        best = None
        for first in (True, False):
            for switch in (2, 3, 4, 5, 7, 9, 11, 16, 22, steps):
                if switch > steps:
                    continue
                px, pv, cost = x0, v0, 0.0
                for k in range(steps):
                    pv += (acc if (first == (k < switch)) else -acc) * self.DT
                    px += pv * self.DT
                    if px < lo:
                        px, pv = lo, -self.BOUNCE * pv
                    elif px > hi:
                        px, pv = hi, -self.BOUNCE * pv
                    ft = min(1.0, max(0.0, f + fv * min(lead + k * self.DT, 0.3)))
                    err = abs(px - ft)
                    if self.item is not None:
                        cost += self._item_cost(px, err)
                        continue
                    over = err - 0.6 * self.half
                    cost += err * err + (25.0 * over * over if over > 0 else 0.0)
                cost += 0.3 * pv * pv      # don't end up racing past the fish
                if best is None or cost < best[0]:
                    best = (cost, first, switch)
        self.action = best[1]
        if best[2] < steps and not self.flips:
            self.turn = now + best[2] * self.DT
        if self.cmds[-1][1] != self.action:
            self.cmds.append((now, self.action))
            del self.cmds[:-400]
        return self.action


    def _taps(self, now, x, v, acc, f, fv, lead):
        """Requiem: every press and every release while the fish is on the bar adds 5%, and any
        that comes too soon snaps the reel. So plan the next three switches at least a gap
        apart: as many as fit, as long as the bar stays on the fish."""
        dt, gap = 0.025, self.gap
        lo, hi, half = self.half, 1.0 - self.half, self.half
        steps = 44
        wait = max(0.0, self.cmds[-1][0] + gap - now)
        fish = [min(1.0, max(0.0, f + fv * min(lead + k * dt, 0.3))) for k in range(steps)]
        worth = [0.2 * (1.0 - 0.6 * k / steps) for k in range(steps)]     # sooner is better, or it puts taps off for ever
        near = [min(hi, max(lo, p)) for p in fish]      # as close as the bar can get to it
        best = None

        def run(x, v, push, k, until):
            cost = 0.0
            while k < min(until, steps):
                v += push * dt
                x += v * dt
                if x < lo:
                    x, v = lo, -self.BOUNCE * v
                elif x > hi:
                    x, v = hi, -self.BOUNCE * v
                over = abs(x - near[k]) - 0.55 * half
                if over > 0:
                    cost += TAP_NEAR * over * over
                if abs(x - fish[k]) > 0.93 * half:      # off the fish: progress runs back
                    cost += TAP_OFF
                k += 1
            return x, v, k, cost

        push = acc if self.action else -acc
        g = int(math.ceil(gap / dt - 1e-6))
        for w1 in (0.0, 0.05, 0.1, 0.175, 0.25, 0.35, 0.5, 0.8):
            k1 = int(round((wait + w1) / dt))
            xa, va, ka, ca = run(x, v, push, 0, k1)
            if ka < steps:
                ca -= worth[ka] if abs(xa - fish[ka]) < 0.9 * half else 0.0
            for w2 in (0, 2, 5, 9, 16):
                xb, vb, kb, cb = run(xa, va, -push, ka, k1 + g + w2)
                if kb < steps:
                    cb -= worth[kb] if abs(xb - fish[kb]) < 0.9 * half else 0.0
                for w3 in (0, 3, 8):
                    xc, vc, kc, cc = run(xb, vb, push, kb, k1 + 2 * g + w2 + w3)
                    if kc < steps:
                        cc -= worth[kc] if abs(xc - fish[kc]) < 0.9 * half else 0.0
                    xd, vd, _, cd = run(xc, vc, -push, kc, steps)
                    cost = ca + cb + cc + cd + 0.3 * vd * vd + (xd - near[-1]) ** 2
                    if best is None or cost < best[0]:
                        best = (cost, wait + w1)
        if best[1] <= 0.0:
            self.action = not self.action
            self.cmds.append((now, self.action))
            del self.cmds[:-400]
        else:
            self.turn = now + best[1]
        return self.action


# --------------------------------------------------------------------------- I/O helpers

def _parse_key(name):
    name = name.strip()
    if len(name) > 1 and hasattr(keyboard.Key, name.lower()):
        return getattr(keyboard.Key, name.lower())
    return keyboard.KeyCode.from_char(name)


class Hotkeys(object):
    def __init__(self, cfg):
        self.capture_key = _parse_key(cfg["hotkey_capture"])
        self.pause_key = _parse_key(cfg["hotkey_pause"])
        self.stop_key = _parse_key(cfg["hotkey_stop"])
        self.capture = threading.Event()
        self.pause_pressed = threading.Event()
        self.stop = threading.Event()
        self.paused = False
        listener = keyboard.Listener(on_press=self._on_press)
        listener.daemon = True
        listener.start()
        # The listener reads the keyboard layout while starting. macOS 14+ kills the
        # program if another thread does the same at once, so wait for it to finish.
        listener.wait()

    def _on_press(self, key):
        if key == self.capture_key:
            self.capture.set()
        elif key == self.pause_key:
            self.paused = not self.paused
            self.pause_pressed.set()
        elif key == self.stop_key:
            self.stop.set()

    def reset(self):
        self.capture.clear()
        self.pause_pressed.clear()
        self.stop.clear()
        self.paused = False


class Picture(object):
    """A piece of a streamed picture, with the parts of an mss screenshot that are used here."""
    Size = collections.namedtuple("Size", "width height")

    def __init__(self, bgra, width, height):
        self.bgra, self.size, self._rgb = bgra, Picture.Size(width, height), None

    @property
    def rgb(self):
        if self._rgb is None:
            rgb = bytearray(3 * self.size.width * self.size.height)
            rgb[0::3], rgb[1::3], rgb[2::3] = self.bgra[2::4], self.bgra[1::4], self.bgra[0::4]
            self._rgb = bytes(rgb)
        return self._rgb


class Stream(object):
    """
    A live view of one part of the screen, for the reel. A single screenshot takes 0.05 to 0.1 seconds,
    this brings 30 pictures a second, each with the time it was shown.
    """
    lib = clock = None

    def __init__(self, left, top, width, height, scale):
        self.box = (left, top, width, height)
        self.scale = scale
        self.size = (int(round(width * scale)), int(round(height * scale)))
        self.last = None                            # (number, bytes, bytes in a row, when it was shown)
        self.fresh = threading.Event()
        self.over = False
        self.thread = threading.Thread(target=self._run)
        self.thread.daemon = True
        self.thread.start()

    @classmethod
    def load(cls):
        lib = ctypes.CDLL("/System/Library/Frameworks/IOSurface.framework/IOSurface")
        for name, back in (("IOSurfaceLock", ctypes.c_int), ("IOSurfaceUnlock", ctypes.c_int),
                           ("IOSurfaceGetBaseAddress", ctypes.c_void_p), ("IOSurfaceGetBytesPerRow", ctypes.c_size_t),
                           ("IOSurfaceGetHeight", ctypes.c_size_t)):
            f = getattr(lib, name)
            f.restype = back
            f.argtypes = [ctypes.c_void_p] + ([ctypes.c_uint32, ctypes.c_void_p] if "ock" in name else [])
        c = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        c.mach_absolute_time.restype = ctypes.c_uint64
        base = (ctypes.c_uint32 * 2)()
        c.mach_timebase_info(ctypes.byref(base))
        cls.clock = staticmethod(lambda when: (c.mach_absolute_time() - when) * base[0] / base[1] / 1e9)
        cls.lib = lib

    def _frame(self, status, when, surface, update):
        if surface is None or self.over:
            return
        try:
            shown = time.time() - max(0.0, self.clock(when))
            p = objc.pyobjc_id(surface)
            self.lib.IOSurfaceLock(p, 1, None)
            try:
                row = self.lib.IOSurfaceGetBytesPerRow(p)
                data = ctypes.string_at(self.lib.IOSurfaceGetBaseAddress(p), row * self.size[1])
            finally:
                self.lib.IOSurfaceUnlock(p, 1, None)
            self.last = ((self.last[0] if self.last else 0) + 1, data, row, shown)
            self.fresh.set()
        except Exception:
            self.over = True

    def _run(self):
        try:
            if Stream.lib is None:
                Stream.load()
            q, (x, y, w, h) = Quartz, self.box
            hit = q.CGGetDisplaysWithPoint(q.CGPointMake(x + w / 2.0, y + h / 2.0), 1, None, None)[1]
            screen = hit[0] if hit else q.CGMainDisplayID()
            at = q.CGDisplayBounds(screen).origin
            with objc.autorelease_pool():
                view = q.CGDisplayStreamCreate(screen, self.size[0], self.size[1], 0x42475241, {
                    q.kCGDisplayStreamSourceRect:
                        q.CGRectCreateDictionaryRepresentation(q.CGRectMake(x - at.x, y - at.y, w, h)),
                    q.kCGDisplayStreamMinimumFrameTime: 1.0 / 40, q.kCGDisplayStreamShowCursor: False}, self._frame)
                q.CFRunLoopAddSource(q.CFRunLoopGetCurrent(), q.CGDisplayStreamGetRunLoopSource(view),
                                     q.kCFRunLoopDefaultMode)
                if q.CGDisplayStreamStart(view):
                    self.over = True
            until = time.time() + 300               # no reel takes that long
            while not self.over and time.time() < until:
                with objc.autorelease_pool():
                    q.CFRunLoopRunInMode(q.kCFRunLoopDefaultMode, 0.1, False)
            self.over = True
            with objc.autorelease_pool():
                q.CGDisplayStreamStop(view)
                q.CFRunLoopRunInMode(q.kCFRunLoopDefaultMode, 0.05, False)
        except Exception:
            self.over = True

    def cut(self, r, after):
        """This region of a picture newer than number `after`, or None: (number, Picture, when shown)."""
        x, y, w, h = self.box
        if r["left"] < x or r["top"] < y or r["left"] + r["width"] > x + w or r["top"] + r["height"] > y + h:
            return None
        end = time.time() + 0.07
        while self.last is None or self.last[0] <= after:
            self.fresh.clear()
            if self.over or (self.last is not None and self.last[0] > after):
                break
            if time.time() >= end or (self.last is None):
                return None                         # not running yet, or nothing moves
            self.fresh.wait(0.02)
        if self.over or self.last is None or self.last[0] <= after:
            return None
        n, data, row, shown = self.last
        k = self.scale
        a, b, cols, rows = [int(round(v * k)) for v in (r["left"] - x, r["top"] - y, r["width"], r["height"])]
        cols, rows = min(cols, self.size[0] - a), min(rows, self.size[1] - b)
        return n, Picture(b"".join([data[row * (b + j) + 4 * a:row * (b + j) + 4 * (a + cols)] for j in range(rows)]),
                          cols, rows), shown


class Screen(object):
    stream, used, streamed = None, 0, False

    def __init__(self):
        # mss >= 10 renamed the class; older versions (Python 3.8) only have mss.mss
        self.sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        self.scale = 1.0

    def follow(self, left, top, width, height):
        """From now on take this part of the screen from a live stream, until unfollow()."""
        self.unfollow()
        if objc is None or not hasattr(Quartz, "CGDisplayStreamCreate"):
            return
        x, y = int(math.floor(left)), int(math.floor(top))
        self.used = 0
        self.stream = Stream(x, y, int(math.ceil(left + width)) - x, int(math.ceil(top + height)) - y, self.scale)

    def unfollow(self):
        if self.stream is not None:
            self.stream.over = True
            self.stream = None

    def grab(self, left, top, width, height):
        region = {"left": int(round(left)), "top": int(round(top)),
                  "width": max(1, int(round(width))), "height": max(1, int(round(height)))}
        got = self.stream.cut(region, self.used) if self.stream is not None else None
        self.streamed = got is not None
        if got:
            self.used, shot, self.shot_at = got
            return shot, self.scale
        shot = self.sct.grab(region)
        self.shot_at = time.time()                  # the picture is from just before this
        self.scale = shot.size.width / float(region["width"])
        return shot, shot.size.width / float(region["width"])  # scale > 1 on Retina


# Inventory buttons, as fractions of the Roblox game area (Appraise Anywhere gamepass).
APPRAISE_BTN = (0.236, 0.388)
CONFIRM_BTN = (0.574, 0.676)
CONFIRM_HALF = (0.070, 0.036)
SEARCH_END = (0.764, 0.453)           # right end of the inventory search box
ROD_SLOT = (0.186, 0.930, 0.008, 0.045)  # a piece of the first hotbar slot's left edge
SLOT_STEP = 0.0690                    # from one hotbar slot to the next
FIRST_ITEM = (0.224, 0.543)
SECOND_ITEM = (0.293, 0.543)
CLOSE_BTN = (0.811, 0.388)
SORT_BTNS = (0.055, 0.482, 0.060, 0.202)   # the inventory's sort buttons, on its left side
SORT_COLOURS = (                      # where each one begins in there, and how much of its colour a dot has
    (0.00, lambda r, g, b: min(g, b) - r),            # Weight: cyan
    (0.42, lambda r, g, b: min(r - g, 2 * (g - b))),  # Rarity: orange
    (0.63, lambda r, g, b: min(r, b) - g),            # Name: pink
    (0.84, lambda r, g, b: g - max(r, b)))            # Value: green
SURGE_SECONDS = 600                   # how long a Sparkling or Shiny Totem lasts
OPEN_WATER = (0.62, 0.35)


def confirm_visible(rgb, w, h):
    """True if this crop of the Confirm button shows its green text and border."""
    total = green = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = _px(rgb, w, x, y)
            total += 1
            if g > 150 and g - r > 30 and g - b > 30:
                green += 1
    return total > 0 and green >= 0.008 * total


def roblox_window():
    """(x, y, w, h) of the Roblox game area in screen points, or None."""
    try:
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID)
    except Exception:
        return None
    best = None
    for w in wins:
        if str(w.get("kCGWindowOwnerName", "")) != "Roblox" or w.get("kCGWindowLayer", 1) != 0:
            continue
        b = w["kCGWindowBounds"]
        x, y, ww, hh = float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"])
        if best is None or ww * hh > best[2] * best[3]:
            best = (x, y, ww, hh)
    if best is None:
        return None
    x, y, ww, hh = best
    disp = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    if hh < disp.size.height - 2:          # windowed: skip the title bar
        y, hh = y + 28, hh - 28
    return x, y, ww, hh


def keep_awake():
    """Stop the Mac and its screen from idle-sleeping while the macro runs."""
    try:
        return subprocess.Popen(["/usr/bin/caffeinate", "-di", "-w", str(os.getpid())])
    except OSError:
        return None


def front_window_owner():
    """Name of the app that owns the frontmost normal window, or None."""
    try:
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID)
    except Exception:
        return None
    for w in wins or []:                   # listed front to back
        b = w.get("kCGWindowBounds") or {}
        if (w.get("kCGWindowLayer", 1) == 0 and w.get("kCGWindowAlpha", 1) > 0
                and b.get("Width", 0) >= 100 and b.get("Height", 0) >= 100):
            return str(w.get("kCGWindowOwnerName", ""))
    return None


def focus_roblox():
    """Bring Roblox to the front (only used when asked for with --focus)."""
    try:
        from AppKit import NSRunningApplication
        for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.roblox.RobloxPlayer"):
            app.activateWithOptions_(2)
            time.sleep(1.0)
    except Exception:
        pass


BUFF_HOURS = 6.5                      # Merlin's boosts last 8 hours, bought again after this


def standard_window(place=False):
    """Put the Roblox window at the size the menu positions were measured at. In full screen
    the game lays its menus out differently. True if the window has that size afterwards.
    place: also back to its usual place, where the panel fits next to it."""
    try:
        import ApplicationServices as AS
        from AppKit import NSRunningApplication
        apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.roblox.RobloxPlayer")
        if not apps:
            return False
        app = AS.AXUIElementCreateApplication(apps[0].processIdentifier())
        tall = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size.height
        top = 152 if tall >= 930 else max(25, min(152, tall - 767))     # not behind the Dock
        for _ in range(3):
            win = roblox_window()
            fits = win and abs(win[2] - 1000) < 2 and abs(win[3] - 665) < 2
            if fits and not (place and max(abs(win[0] - 222), abs(win[1] - 28 - top)) > 12):
                return True
            place = False                           # once: if macOS puts it elsewhere, that is fine too
            err, wins = AS.AXUIElementCopyAttributeValue(app, "AXWindows", None)
            if err or not wins:
                return False
            err, full = AS.AXUIElementCopyAttributeValue(wins[0], "AXFullScreen", None)
            if not err and full:
                AS.AXUIElementSetAttributeValue(wins[0], "AXFullScreen", False)
                time.sleep(2.5)
            size = AS.AXValueCreate(AS.kAXValueCGSizeType, Quartz.CGSizeMake(1000, 693))
            spot = AS.AXValueCreate(AS.kAXValueCGPointType, Quartz.CGPointMake(222, top))
            AS.AXUIElementSetAttributeValue(wins[0], "AXPosition", spot)
            AS.AXUIElementSetAttributeValue(wins[0], "AXSize", size)
            time.sleep(1.0)
        win = roblox_window()
        return bool(win) and abs(win[2] - 1000) < 2 and abs(win[3] - 665) < 2
    except Exception as exc:
        print("   could not resize the Roblox window: %s" % exc, flush=True)
        return False


def roblox_in_front():
    # Ask for the window order first. NSWorkspace only refreshes while an event loop
    # runs, so in a script like this it can keep giving an old answer.
    owner = front_window_owner()
    if owner is not None:
        return owner == "Roblox"
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return "roblox" in str(app.bundleIdentifier()).lower()
    except Exception:
        return True   # if we cannot tell, do not block


# --------------------------------------------------------------------------- the macro

class Macro(object):
    def __init__(self, cfg):
        self.cfg = cfg
        self.scr = Screen()
        self.keys = Hotkeys(cfg)
        self.mouse = mouse.Controller()
        self.holding = False
        self.turn_lock, self.turn_token, self.turn_done = threading.Lock(), None, None
        self.win = None
        self.geom = None             # (left, right, y) in screen points
        self.pending = None          # a reel position seen once, waiting to be confirmed
        self.nav_on = False          # did WE turn Roblox UI navigation on
        self.nav_unconfirmed = 0     # toggles that never showed a Shake button
        self.nav_confirmed = False   # a selected Shake button has been seen
        self.shake_spot = None       # where the Shake button was last found
        self.learned = None          # (a_hold, a_release) per track width, carried between reels
        self.last_front_check = 0.0
        self.in_front = True
        self.icons = fisch_sky.load_icons()
        self.style = None
        self.reds = self.pinks = 0
        self.blood = False
        self.sky = {"event": None, "weather": None, "time": None, "surge": None}
        self.trace = None
        self.film = self.clicks = self.strip = None          # see keep_film()
        self.bar_known = None                       # the bar's width in this reel
        self.halted = False
        self.click_time = 0.13                      # menus miss shorter clicks when the game is slow
        self.last_totem = 0.0
        self.last_return = 0.0       # when Roblox was last brought back to the front
        self.aurora_on = False       # an aurora was seen this night
        self.surge_on = None         # (which, when) of the last Sparkling or Shiny Totem that worked
        self.surge_tries = 0
        self.surge_missed = 0        # looks in a row without its star
        self.last_surge = 0.0
        self.totem_tries = 0         # totems used in a row without the sky changing
        self.bites = []              # how long the last bites took, to notice a failed cast early
        self.wait = float(cfg["after_catch_wait_seconds"])
        self.after_catch = False     # is this the first cast after a catch
        self.reeling, self.bar_known, self.ink_off = False, None, None      # see read_ink()
        self.tap_run = 0                            # see learn_taps()
        self.aria_fish = self.note_speed = None     # see read_aria()
        self.aria_tall, self.aria_gap = 0.0, 0.0    # when it last took the tall picture, when the next is due

    # --- input
    def come_back(self):
        """For runs nobody is watching: bring Roblox to the front again once the keyboard and
        mouse have been left alone for "return_after_idle" seconds (0 = never)."""
        limit = float(self.cfg.get("return_after_idle") or 0)
        if not limit or self.keys.paused or self.keys.stop.is_set():
            return
        idle = Quartz.CGEventSourceSecondsSinceLastEventType(
            Quartz.kCGEventSourceStateHIDSystemState, Quartz.kCGAnyInputEventType)
        if idle >= limit and time.time() - self.last_return > 60:
            self.last_return = time.time()
            print("   nobody is using the Mac, bringing Roblox back to the front", flush=True)
            focus_roblox()

    def gate(self):
        """Every key and click waits here while another app is in front or the macro is
        paused, so nothing ever lands in what you are doing. False if it was stopped."""
        faulthandler.dump_traceback_later(150)      # if it hangs: show where, in the log
        since, told = time.time(), False
        while True:
            self.in_front, self.last_front_check = roblox_in_front(), time.time()
            if self.in_front and not self.keys.paused:
                if told:
                    print("   going on", flush=True)
                return True
            if self.keys.stop.is_set():
                return False
            if not self.in_front:
                self.come_back()
            if not told and time.time() - since > 10:
                told = True
                print("   waiting: %s" % ("paused" if self.in_front else "%s is in front" % front_window_owner()),
                      flush=True)
            time.sleep(0.25)

    def hold(self, down):
        if down and not self.holding:
            if time.time() - self.last_front_check > 0.15:
                self.in_front, self.last_front_check = roblox_in_front(), time.time()
            if not self.in_front:
                return
            t = time.time()
            self.mouse.press(mouse.Button.left)
        elif not down and self.holding:
            t = time.time()
            self.mouse.release(mouse.Button.left)
        else:
            t = None
        self.holding = down
        if t and self.clicks is not None:
            self.clicks.append((t, time.time(), int(down)))

    def plan_turn(self, when, again=None):
        """Switch the mouse button at this time, even while the next picture is being taken. And
        once more at `again`, if given."""
        token = self.turn_token = object()
        self.turn_done = []

        def go(more):
            with self.turn_lock:
                if self.turn_token is token:
                    if not more:
                        self.turn_token = None
                    self.hold(not self.holding)
                    self.turn_done.append(time.time())
                    if more:
                        start(more, None)

        def start(at, more):
            timer = threading.Timer(max(0.0, at - time.time()), go, (more,))
            timer.daemon = True
            timer.start()
        start(when, again)

    def end_turn(self):
        """Call off the planned switches. Returns when those that happened did: [time, ...]"""
        with self.turn_lock:
            self.turn_token, done, self.turn_done = None, self.turn_done, []
        return done or []

    def tap(self, key, hold=0.02):
        """Press a key by name ("enter", "\\") or Mac virtual keycode, via Quartz.
        (pynput's keyboard controller is avoided: it crashes alongside the listener.)"""
        if key in SHIFTED:
            return self.tap_shifted(SHIFTED[key], hold)
        code = MAC_KEYCODES.get(key, key) if isinstance(key, str) else key
        if not self.gate():
            return
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, int(code), down)
            Quartz.CGEventSetFlags(event, 0)        # never combine with a held Cmd, Fn, ...
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            time.sleep(hold)

    def tap_shifted(self, code, hold):
        if not self.gate():
            return
        shift = Quartz.kCGEventFlagMaskShift
        for key, down, flags in ((56, True, shift), (code, True, shift), (code, False, shift), (56, False, 0)):
            event = Quartz.CGEventCreateKeyboardEvent(None, key, down)
            Quartz.CGEventSetFlags(event, flags)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            time.sleep(hold)

    def interrupted(self):
        """Return 'stop', 'pause' or None. Announces pause/resume."""
        if self.keys.stop.is_set():
            return "stop"
        x, y = self.mouse.position
        if x <= 2 and y <= 2:
            self.keys.stop.set()
            return "stop"
        if self.keys.pause_pressed.is_set():
            self.keys.pause_pressed.clear()
            say(self.cfg, "Paused." if self.keys.paused else "Resumed.")
        if self.keys.paused:
            return "pause"
        now = time.time()
        if now - self.last_front_check > 0.15:
            self.last_front_check = now
            self.in_front = roblox_in_front()
            if not self.in_front:
                self.come_back()
        return None if self.in_front else "background"

    # --- finding things
    def refresh_window(self):
        win = roblox_window()
        if win is None:
            return False
        if self.win is None or any(abs(a - b) > 1 for a, b in zip(win, self.win)):
            self.win = win
            rel = self.cfg.get("reel_proved") or self.cfg.get("reel_rel")
            if rel and (abs(rel[3] - win[2]) >= 1 or abs(rel[4] - win[3]) >= 1):
                rel = self.cfg.get("reel_rel")      # the window has another size now
            if rel and abs(rel[3] - win[2]) < 1 and abs(rel[4] - win[3]) < 1:
                x, y = win[0], win[1]
                self.geom = (x + rel[0], x + rel[1], y + rel[2])
            else:
                self.geom = None
        return True

    def try_locate(self):
        x, y, w, h = self.win
        shot, scale = self.scr.grab(x, y, w, h)
        found = locate_reel(shot.rgb, shot.size.width, shot.size.height, scale,
                            self.cfg["bar_min_bright"])
        if not found:
            self.pending = None
            return False
        lft, rgt, yy = found
        geom = (x + lft / scale, x + rgt / scale, y + yy / scale)
        # The reel slides in from below; only accept a position seen twice in a row.
        prev, self.pending = self.pending, geom
        if prev is None or any(abs(a - b) > 3 for a, b in zip(prev, geom)):
            return False
        self.pending = None
        self.geom = geom
        self.cfg["reel_rel"] = [lft / scale, rgt / scale, yy / scale, w, h]
        save_config(self.cfg)
        print("   found the reel bar at x %.0f-%.0f, y %.0f" % self.geom, flush=True)
        return True

    def read_ink(self):
        """The reel of Duskwire. Where exactly the middle of the track is counts there, to the
        pixel, so the first looks at each reel try a little higher and lower too."""
        if self.geom:
            left, right, y = self.geom
        else:                                       # no other rod has shown yet where the reel is
            x, top, w, h = self.win
            left, right, y = x + 0.299 * w, x + 0.701 * w, top + 0.85 * h
        tw = right - left
        x0, y0 = left - 0.04 * tw, y - 0.045 * tw
        shot, scale = self.scr.grab(x0, y0, 1.08 * tw, 0.14 * tw)
        self.strip = shot
        x0, y0, best = round(x0), round(y0), None
        for off in ((0, -1, 1, -2, 2) if self.ink_off is None else (self.ink_off,)):
            got = ink_strip(shot.rgb, shot.size.width, shot.size.height, scale, x0, (left, right),
                            int(round((y - y0) * scale + off * scale)), self.bar_known if self.reeling else None)
            if best is None or got[2] > best[0][2] + 0.05:
                best = (got, off)
        rd, looks, _ = best[0]
        if self.reeling:
            if self.bar_known and self.ink_off is None:
                self.ink_off = best[1]
        elif not looks:                             # scenery, not a reel
            rd.bar = None
        elif rd.bar is not None and rd.fish is not None and not self.geom:
            self.geom = (left, right, y)
        return rd

    def read_glass(self):
        """The reel of Requiem: see glass_strip()."""
        if self.geom:
            left, right, y = self.geom
        else:                                       # no other rod has shown yet where the reel is
            x, top, w, h = self.win
            left, right, y = x + 0.299 * w, x + 0.701 * w, top + 0.85 * h
        tw = right - left
        x0, y0 = left - 0.02 * tw, y - 0.045 * tw
        shot, scale = self.scr.grab(x0, y0, 1.04 * tw, 0.14 * tw)
        self.strip = shot
        rd, looks = glass_strip(shot.rgb, shot.size.width, shot.size.height, scale, round(x0), (left, right),
                                int(round((y - round(y0)) * scale)), self.bar_known if self.reeling else None)
        if not self.reeling:
            if not looks:                           # scenery, not a reel
                rd.bar = None
            elif rd.fish is not None and not self.geom:
                self.geom = (left, right, y)
        return rd

    bar_last = None                                 # Fabulous: how wide its bar was when last bright
    pair_wide = None                                # how wide its bar was at the last look
    pair_y = pair_was = None                        # Remembrance: how high its reel is, and at the look before

    pink_y = pink_was = None                        # the same for Fabulous
    drawn_off = drawn_look = 0                      # read_drawn(): how far the reel is from where it was expected
    drawn_seen = 0.0                                # when it last saw both, bar and marker (Blade Of Glorp)
    zone = noise_y = None                           # Noiseform: see read_noise()
    noise_home = 0.0                                # and how far from the expected row its reel stood when one was really played
    refused = None                                  # {why: how often}: looks at a reel, or something like it, that didn't count
    worth = ()                                      # its catches of this run, see tell_worth()
    drawn_miss = 0                                  # looks in a row without its marker

    def read_pink(self):
        """The reel of Fabulous: see pink_strip(). It finds the height by itself."""
        x, top, w, h = self.win
        left, right = self.geom[:2] if self.geom else (x + 0.299 * w, x + 0.701 * w)
        tw = right - left
        known = self.pink_y if self.reeling else None
        if known is not None:
            y0, tall = known - 0.045 * tw, 0.135 * tw
        else:
            y0, tall = top + 0.72 * h, 0.27 * h
        shot, scale = self.scr.grab(left - 0.02 * tw, y0, 1.04 * tw, tall)
        self.strip = shot
        x0, y0 = round(left - 0.02 * tw), round(y0)
        rd, row = pink_strip(shot.rgb, shot.size.width, shot.size.height, scale, x0, (left, right),
                             None if known is None else int(round((known - y0) * scale)), self.bar_known,
                             self.bar_last if self.reeling else None)
        self.bar_last = rd.bar[1] - rd.bar[0] if rd.bar is not None else self.bar_last if self.reeling else None
        if known is not None:
            if rd.fish is None or not rd.progress and rd.bar is None:       # no line: no reel either
                rd = Reading(None, None, None)
            return rd
        at = row / float(scale) + y0 if row is not None and rd.fish is not None and rd.bar is not None else None
        was, self.pink_was = self.pink_was, at
        if at is None or was is None or abs(was - at) > 1.5:            # still sliding in
            return Reading(None, None, None)
        self.pink_y = at
        if not self.geom:
            self.geom = (left, right, at)
        return rd

    def read_drawn(self):
        """Reels drawn just for one rod: see drawn_strip()."""
        art = ART.get(self.cfg.get("rod_name"))
        if art is None:
            return Reading(None, None, None)
        if self.geom:
            left, right, y = self.geom
        else:                                       # no other rod has shown yet where the reel is
            x, top, w, h = self.win
            left, right, y = x + 0.299 * w, x + 0.701 * w, top + 0.85 * h
        tw = right - left
        if "noise" in art:
            return self.read_noise(left, right, y)
        x0, y0 = left - 0.04 * tw, y - art["tall"][0] * tw
        shot, scale = self.scr.grab(x0, y0, 1.08 * tw, sum(art["tall"]) * tw)
        self.strip = shot
        off = self.drawn_off                        # another rod's reel can sit a few points higher or lower
        if "glow" in art:
            at_off = self.drawn_off if self.reeling else 0      # the last reel slid out of view: don't start there
            look = lambda s: glow_strip(shot.rgb, shot.size.width, shot.size.height, scale, round(x0), (left, right),
                                        int(round((y + (self.drawn_off if self.reeling else at_off) - round(y0)) * scale)),
                                        int(s * scale))
            self.drawn_look += 1
            rd = look(0)[0] if self.reeling else Reading(None, None, None)
            if rd.fish is None or rd.bar is None or self.drawn_look % 12 == 0:      # the reel may still slide into place
                lit, at = look(14 if self.reeling else 20)
                if lit.bar is not None and (lit.fish is not None or self.reeling):
                    self.drawn_off = max(-14, min(14, at / scale + round(y0) - y))
                    if self.reeling:
                        rd = look(0)[0]
                    else:
                        rd, self.geom = lit, self.geom or (left, right, y)
            now = time.time()
            if rd.fish is not None and rd.bar is not None or not self.reeling:
                self.drawn_seen = now
            elif now - self.drawn_seen > 0.25:      # the reel is over: this is wood or a flash of light behind it
                return Reading(None, None, None)
            return rd
        rd = drawn_strip(shot.rgb, shot.size.width, shot.size.height, scale, round(x0), (left, right),
                         int(round((y + off - round(y0)) * scale)), art)
        if rd.fish is not None and rd.bar is not None:
            self.drawn_miss = 0
        elif not self.reeling:                      # a reel for another rod may sit higher or lower: look around
            for d in (0, -2, 2, -4, 4, -6, 6):
                if d != self.drawn_off:
                    again = drawn_strip(shot.rgb, shot.size.width, shot.size.height, scale, round(x0), (left, right),
                                        int(round((y + d - round(y0)) * scale)), art)
                    if again.fish is not None and again.bar is not None:
                        rd, off = again, d
                        break
        elif rd.fish is None:                       # it has slid on since: try the rows around it
            self.drawn_miss += 1
            if self.drawn_miss <= 8:
                off = (0, 2, -2, 4)[self.drawn_miss % 4]
                again = drawn_strip(shot.rgb, shot.size.width, shot.size.height, scale, round(x0), (left, right),
                                    int(round((y + off - round(y0)) * scale)), art)
                if again.fish is not None and again.bar is not None:
                    rd, self.drawn_off = again, off
        if not self.reeling and rd.bar is not None and rd.fish is not None:
            # the drawing also fits a little too high or low: take the row where it fits best
            k, x = scale * tw / 402.0, int((rd.fish - round(x0)) * scale)
            fits = [(max(drawn_marks(shot.rgb, shot.size.width, shot.size.height, max(0, x - 6), x + 7,
                                     int(round((y + off + d - round(y0)) * scale)), k, art["fish"]) or [0]), -abs(d), d)
                    for d in range(-4, 5)]
            self.drawn_off = max(-8, min(8, off + max(fits)[2]))
            self.geom = self.geom or (left, right, y)
        return rd

    NOISE_SWAY = 0.02                               # how far the reel may move up or down while it is played, in track widths

    def refuse(self, why):
        """While waiting: something like a reel is there, but it doesn't count. Said in the log if nothing bites."""
        if self.refused is None:
            self.refused = {}
        self.refused[why] = self.refused.get(why, 0) + 1
        return Reading(None, None, None)

    SIGN_FIRST = 1.1                                # seconds from the sign's first flash to the zones, at most (films: 0.35 to 1.05)
    ZONES_LAST = 2.1                                # seconds from the zones showing up to the beam

    def read_noise(self, left, right, y):
        """Noiseform: see noise_strip(). Also watches for the warning sign and says where the bar has to be, and when."""
        tw, now = right - left, time.time()
        x0, y0 = int(round(left - 0.03 * tw)), int(round(y + self.drawn_off - 0.1 * tw))
        shot, scale = self.scr.grab(x0, y0, 1.06 * tw, 0.22 * tw)
        self.strip = shot
        w, h, row = shot.size.width, shot.size.height, int(round((y + self.drawn_off - y0) * scale))
        if not self.reeling:
            self.zone = dict(wide=None, last=None, at=0, small=0, height=0, zones=None, since=None, seen=0, sign=None, count={}, cover=None, votes={}, looked=0, before=None, told=[],
                             first=[])
            at = noise_row(shot.rgb, w, h, scale, x0, (left, right), row)
            was, self.noise_y = self.noise_y, None if at is None else at / scale + y0
            if at is None:
                return Reading(None, None, None)
            if was is None or abs(was - self.noise_y) > 0.8:                    # it slides into place first
                return self.refuse("still moving")
            rd, _ = noise_strip(shot.rgb, w, h, scale, x0, (left, right), at)
            if rd.ends < 2 or rd.sure < 7 or rd.bar is None or not rd.bar[0] <= rd.fish <= rd.bar[1]:
                return self.refuse("no track" if rd.ends < 2 else "not sure" if rd.sure < 7 else "no bar" if rd.bar is None
                                   else "fish outside the bar")
            self.drawn_off += (at - row) / scale
            self.zone["entry"] = self.drawn_off
            self.geom = self.geom or (left, right, y)
            return rd
        z = self.zone
        if now >= z["height"]:                      # is it still where it was?
            z["height"] = now + 0.4
            at = noise_row(shot.rgb, w, h, scale, x0, (left, right), row)
            # Only while the bar and the fish are there: the finished reel slides away, and the next one
            # would then be looked for in the wrong place. A real reel stays within a few points.
            if at is not None and z.get("clear") and abs(self.drawn_off + (at - row) / scale - z["entry"]) <= self.NOISE_SWAY * tw:
                self.drawn_off += (at - row) / scale
                row = at
        t = min(now, self.scr.shot_at) if self.scr.streamed else now
        last = None if z["wide"] is None else (z["last"], z["wide"], 0.07 + 1.3 * max(0.0, t - z["at"]))
        rd, zones = noise_strip(shot.rgb, w, h, scale, x0, (left, right), row, last, z["zones"] or {})
        z["clear"] = rd.ends >= 2 and rd.bar is not None and rd.fish is not None
        if not rd.ends:                             # the track is gone: so is the reel
            return Reading(None, None, None)
        if rd.bar is not None:
            wide = (rd.bar[1] - rd.bar[0]) / tw
            if len(z["first"]) < 5:
                z["first"].append(wide)
                z["wide"] = sorted(z["first"])[len(z["first"]) // 2]
            z["small"] = z["small"] + 1 if z["zones"] is None and abs(wide - 0.72 * z["wide"]) < 0.02 else 0     # only after the zones
            if z["small"] >= 4:
                z["wide"], z["small"] = 0.72 * z["wide"], 0
            z["last"], z["at"] = (rd.bar[0] - left) / tw, t
        # the warning: while no zones are there, look for the big sign
        if zones is None and z["zones"] is None and now - z["looked"] >= 0.045:
            z["looked"] = now
            sign = self.look_sign((left + right) / 2.0, y + self.drawn_off - 0.5025 * tw, tw)
            if sign:
                z["votes"].setdefault(sign, []).append(t)
        if zones is not None:
            if z["zones"] is None:
                z["since"], z["before"] = t, rd.progress
                votes = dict((s, len([v for v in at if t - v < 2.5])) for s, at in z["votes"].items())
                z["sign"] = max(votes, key=votes.get) if votes and max(votes.values()) else None
                z["count"], z["cover"] = votes, None
                # Zones read too late: the sign's first flash still tells when they really showed up.
                flash = [v for v in z["votes"].get(z["sign"], ()) if t - v < 2.5]
                z["due"] = min([t] + [v + self.SIGN_FIRST for v in flash]) + self.ZONES_LAST
            z["zones"], z["seen"] = dict(zones), t
        if z["zones"] is not None:
            gone = t - z["seen"]
            if gone > 0.25 or t - z["since"] > 3.5:
                x = z["zones"].get(z["sign"] or "triangle")     # black on a dark background can go unseen
                z["told"].append([z["sign"], z["count"], z["seen"] - z["since"], z["cover"], z["before"], rd.progress, x])
                z["zones"], z["votes"] = None, {}
            else:
                x = (z["zones"][z["sign"] or "triangle"] - left) / tw
                if gone <= 0.03 and rd.bar is not None:         # how far the bar covers its middle, in track widths
                    z["cover"] = round(min(x - (rd.bar[0] - left) / tw, (rd.bar[1] - left) / tw - x), 3)
                due = z["due"]
                if gone <= 0.12:
                    rd.aims = [(x, max(due + d, t + 0.1)) for d in (-0.35, -0.15, 0.0, 0.12)]
        return rd

    def look_sign(self, mx, my, tw):
        """Noiseform's big sign above the reel, from the same moment as the reel."""
        half = 0.245 * tw
        region = {"left": int(mx - half), "top": int(my - half), "width": int(2 * half), "height": int(2 * half)}
        got = self.scr.stream.cut(region, self.scr.used - 1) if self.scr.stream is not None and self.scr.streamed else None
        shot = got[1] if got else self.scr.sct.grab(region)
        scale = shot.size.width / float(region["width"])
        return noise_sign(shot.rgb, shot.size.width, shot.size.height, scale, (mx - region["left"]) * scale,
                          (my - region["top"]) * scale, tw)

    def tell_noise(self):
        """Noiseform: one line about the zones of this reel."""
        told = self.zone["told"]
        good = sum(1 for q in told if q[3] is not None and q[3] > -0.06)
        print("   zones: %d of %d reached; bar %.3f wide at the end%s" % (good, len(told), self.zone["wide"] or 0, "".join(
            "; %s %s, stood %.2f s, covered by %s, progress %s to %s" % (
                q[0] or "no sign seen", q[1], q[2], q[3], *("-" if v is None else "%.2f" % v for v in q[4:6])) for q in told)), flush=True)

    def reel_y(self):
        """How high the reel of this rod is. These two have a place of their own."""
        return {"pair": self.pair_y, "pink": self.pink_y}.get(self.reel_kind()) or self.geom[2]

    def read_pair(self):
        """The reel of Remembrance: see pair_strip(). It finds the height by itself."""
        x, top, w, h = self.win
        left, right = self.geom[:2] if self.geom else (x + 0.299 * w, x + 0.701 * w)
        tw = right - left
        if self.reeling and self.pair_y is not None:
            y0, tall = self.pair_y - 0.045 * tw, 0.18 * tw
        else:
            y0, tall = top + 0.62 * h, 0.36 * h
        shot, scale = self.scr.grab(left - 0.02 * tw, y0, 1.04 * tw, tall)
        self.strip = shot
        x0, y0 = round(left - 0.02 * tw), round(y0)
        size = (shot.rgb, shot.size.width, shot.size.height, scale, x0, (left, right))
        if self.reeling and self.pair_y is not None:
            rd, _ = pair_strip(*(size + (int(round((self.pair_y - y0) * scale)), self.bar_known or self.pair_wide)))
            both = rd.fish is not None and rd.dark is not None
            if both and rd.bar is not None:
                self.pair_wide = rd.bar[1] - rd.bar[0]
            if rd.fish is None and rd.dark is None or rd.progress is None and not both:
                rd = Reading(None, None, None)      # only the scenery: the reel is over
            return rd
        found = None
        for row in pair_height(*size)[::-1][:6]:    # from below: the texts are higher up
            rd, _ = pair_strip(*(size + (row, self.pair_wide)))
            if rd.fish is not None and rd.dark is not None and rd.bar is not None and rd.progress is not None:
                found = (row / float(scale) + y0, rd)
                break
        was, self.pair_was = self.pair_was, found and found[0]
        if not found or was is None or abs(was - found[0]) > 1.5:       # still sliding in
            return Reading(None, None, None)
        self.pair_y = found[0]
        if not self.geom:
            self.geom = (left, right, self.pair_y)
        return found[1]

    def tap_limits(self):
        """Requiem: (seconds between press and release now, the least it may go down to)."""
        c = self.cfg
        start = (rod_profile(c.get("rod_name", ""))["gap"] or TAP_GAP) / 1000.0
        if c.get("tap_start") != start:             # new, or you chose another interval: begin there
            c["tap_start"], c["tap_gap"], c["tap_floor"] = start, start, min(start, TAP_LEAST)
        return c["tap_gap"], c["tap_floor"]

    def learn_taps(self, result, stats):
        """Requiem: tap a little faster while everything is caught, 50 ms slower after a snap and
        never that fast again. Writes down how each reel went."""
        c = self.cfg
        gap, floor = self.tap_limits()
        taps, seconds = stats["taps"], stats["seconds"]
        gaps = [q[0] - p[0] for p, q in zip(taps, taps[1:])]
        gains = sorted(q[2] for q in taps if q[1] and q[2] is not None)
        snapped = result != "caught" and stats["snapped"]
        c["tap_last"] = last = (c.get("tap_last") or [])[-49:] + [1 if result == "caught" else 0]
        each = gains[len(gains) // 2] if gains else 0.0
        on = sum(1 for q in taps if q[1])
        print("   %s after %.1f s: %d taps, %d on the fish (about +%.0f%% each), %s apart; %d of the last %d caught%s"
              % (result, seconds, len(taps), on, 100 * each,
                 "%.2f to %.2f s" % (min(gaps), max(gaps)) if gaps else "none", sum(last), len(last),
                 "; the reel snapped" if snapped else ""), flush=True)
        try:
            new = not os.path.exists(TAP_LOG)
            with open(TAP_LOG, "a", newline="") as f:
                wr = csv.writer(f)
                if new:
                    wr.writerow(["time", "rod", "result", "seconds", "taps", "taps_on_fish", "gain_per_tap_pct",
                                 "shortest_interval_ms", "average_interval_ms", "interval_limit_ms", "snapped",
                                 "caught_of_last_50_pct"])
                wr.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), c.get("rod_name", ""), result, "%.1f" % seconds,
                             len(taps), on, "%.1f" % (100 * each), "%.0f" % (1000 * min(gaps)) if gaps else "",
                             "%.0f" % (1000 * sum(gaps) / len(gaps)) if gaps else "", "%.0f" % (1000 * gap),
                             int(snapped), "%.0f" % (100.0 * sum(last) / len(last))])
        except OSError:
            pass
        if result == "caught":
            self.tap_run += 1
            if self.tap_run % 5 == 0:
                gap = max(floor, gap - 0.02)
        else:
            self.tap_run = 0
            if snapped:
                gap = min(0.9, gap + 0.05)
                floor = gap
        gap, floor = round(gap, 3), round(floor, 3)
        if gap != c["tap_gap"]:
            print("   from now on at least %.0f ms between press and release" % (1000 * gap), flush=True)
        c["tap_gap"], c["tap_floor"] = gap, floor
        save_config(c)

    def reel_kind(self):
        """"flips", "pink", "ink", "glass", "notes", "pair", "drawn" or "": see REELS."""
        kind = self.cfg.get("_reel")
        return KNOWN_RODS.get(self.cfg.get("rod_name"), {}).get("reel", "") if kind is None else kind

    def read_aria(self):
        """The reel of Pinion's Aria: see aria_strip()."""
        if self.geom:
            left, right, y = self.geom
        else:                                       # no other rod has shown yet where the reel is
            x, top, w, h = self.win
            left, right, y = x + 0.299 * w, x + 0.701 * w, top + 0.85 * h
        tw = right - left
        # The tall picture with the notes takes twice as long, and they fall evenly: once one is known, every 0.18 s is enough.
        notes = self.reeling and time.time() - self.aria_tall >= self.aria_gap
        if notes:
            self.aria_tall = time.time()
        tall = 1.2 if notes else 0.13
        x0, y0 = left - 0.02 * tw, y - tall * tw
        shot, scale = self.scr.grab(x0, y0, 1.04 * tw, (tall + 0.09) * tw)
        self.strip = shot
        rd = aria_strip(shot.rgb, shot.size.width, shot.size.height, scale, round(x0),
                        (y - round(y0)) * scale, tw, self.aria_fish if self.reeling else None)
        if not notes:
            rd.notes = None
        if rd.fish is not None:
            self.aria_fish = rd.fish
        if not self.reeling and rd.bar is not None and rd.fish is not None and not self.geom:
            self.geom = (left, right, y)
        return rd

    def read_reel(self):
        if self.reel_kind() == "notes":
            return self.read_aria()
        if self.reel_kind() == "ink":
            return self.read_ink()
        if self.reel_kind() == "glass":
            return self.read_glass()
        if self.reel_kind() == "pair":
            return self.read_pair()
        if self.reel_kind() == "pink":
            return self.read_pink()
        if self.reel_kind() == "drawn":
            return self.read_drawn()
        left, right, y = self.geom
        if self.reel_kind() == "beat":
            tw = right - left
            x0, y0 = int(left) - 2, int(y - 0.04 * tw)
            shot, scale = self.scr.grab(x0, y0, tw + 4, 0.04 * tw + PROG_OFF * tw + 6)
            self.strip = shot
            return lullaby_strip(shot.rgb, shot.size.width, shot.size.height, scale, x0, (left, right), (y - y0) * scale)
        tw = right - left
        ro = max(2.0, ROW_OFF * tw)
        po = PROG_OFF * tw
        up = 0.09 * tw if self.reeling and self.otter and not self.otter.done else ro + 1     # the item's meter is above the bar
        top = y - up
        hgt = po + up + 3
        shot, scale = self.scr.grab(left, top, tw, hgt)
        self.strip = shot
        rows = [int(round((y - ro - top) * scale)), int(round((y - top) * scale)),
                int(round((y + ro - top) * scale))]
        prog = int(round((y + po - top) * scale))
        h = shot.size.height
        rows = [min(max(0, r), h - 1) for r in rows]
        rd = None
        if self.style != "red":
            rd = analyze_strip(shot.rgb, shot.size.width, h, scale, left, rows, prog,
                               self.cfg["bar_min_bright"], tw, self.bar_known)
            if rd.bar is not None and rd.fish is not None:
                self.style = "white"
            if self.style == "white" and self.reel_kind() != "flips":
                red = blood_strip(shot.rgb, shot.size.width, h, scale, left, rows, tw)
                if red is not None:
                    self.pinks = self.pinks + 1 if red[2] >= 0.3 else 0
                    if self.pinks >= 3:             # one odd look isn't enough
                        self.blood = True           # this rod's bar turns red
                    # Once it has been red, read it that way: slashes and pink confuse the plain
                    # look. But not a bar that is white now and plain to see (Evil Pitchfork's
                    # fish marker is red, which this look doesn't know).
                    plain = red[2] < 0.1 and rd.fish is not None and rd.bar is not None
                    if self.blood and not (plain and (not self.reeling or rd.bar[1] - rd.bar[0] >=
                                                      0.7 * (red[1][1] - red[1][0]))):
                        rd.fish, rd.bar, rd.dim = red[0], red[1], None
        if self.style != "white":
            red = red_strip(shot.rgb, shot.size.width, h, scale, left, rows, prog, tw)
            if red is not None and red.bar is not None and red.fish is not None and \
                    (rd is None or rd.bar is None):
                self.reds += 1                      # a reel starts with the fish inside the bar
                if self.reds >= 3:                  # one odd look isn't enough: it stays that way
                    self.style = "red"
                return red
            self.reds = 0
            if self.style == "red":
                return red or Reading(None, None, None)
        if rd is not None and up > ro + 1 and (rd.bar or rd.dim):
            rd.item = item_look(shot.rgb, shot.size.width, h, scale, left, (y - top) * scale, tw, rd.bar or rd.dim, rd.fish)
        return rd

    otter, item_rates = None, None                  # Ollie Otter's items: the plan for this reel, how fast this rod is
    item_full = True
    item_count = (0, 0)                             # how many showed up, how many it got

    def tell_items(self, plan):
        """One line about the item of this reel."""
        seen, got = self.item_count
        self.item_rates, self.item_full = (plan.up, plan.down), True
        if plan.fakes:
            print("   a meter that didn't fill, left alone: at " + ", ".join("%.2f" % q[0] for q in plan.fakes), flush=True)
            self.item_full = None
        if not plan.sure:
            return
        full = plan.done and plan.top >= 0.85 or plan.top >= 0.97
        if not full and not plan.rose:              # its meter never filled: too short to tell, or none at all
            self.item_full = None                   # not counted, unless the catch says so
            return
        self.item_count, self.item_full = (seen + 1, got + full), bool(full)
        print("   item: %s, its meter got to %.0f%%, left the fish %d times (progress %+.0f%% a second on it, -%.0f%% off it) [items %d of %d]"
              % ("got it" if full else "missed", 100 * plan.top, plan.tries, 100 * plan.up, 100 * plan.down, *self.item_count[::-1]), flush=True)
        if not full and plan.trace:
            t0 = plan.trace[0][0]
            print("     second:progress/meter " + " ".join("%.1f:%.0f/%s%s" % (
                t - t0, 100 * (p or 0), "-" if f is None else "%.0f" % (100 * f), {"fish": "f", "both": "b", "item": "i"}[k])
                for t, p, f, k in plan.trace[:24]), flush=True)

    def shake_visible(self):
        """True if a selected Shake button is on screen (checks the last spot first)."""
        x, y, w, h = self.win
        shot, scale = self.scr.grab(x, y, w, h)
        rgb, sw, sh = shot.rgb, shot.size.width, shot.size.height
        if self.shake_spot and shake_still_there(rgb, sw, sh, *self.shake_spot):
            return True
        found = find_shake(rgb, sw, sh, scale)
        self.shake_spot = found
        return found is not None

    # --- fishing phases
    def before_cast(self):
        """For the Lullaby's buff mode: see fisch_night.py."""

    def cast(self):
        faulthandler.dump_traceback_later(150)
        x, y, w, h = self.win
        self.mouse.position = (x + w * 0.5, y + h * 0.35)
        time.sleep(0.05)
        self.mouse.move(1, 0)  # Roblox likes a real move before a click
        time.sleep(0.05)
        self.hold(True)
        end = time.time() + self.cfg["cast_hold_seconds"]
        while time.time() < end:
            r = self.interrupted()
            if r:
                self.hold(False)
                return r
            time.sleep(0.02)
        self.hold(False)
        return None

    def bite_limit(self):
        """How long to wait for a bite. After a few bites, a cast that takes far longer than
        any of them has failed, so recast instead of waiting it out."""
        full = self.cfg["bite_timeout_seconds"]
        if len(self.bites) < 5:
            return full
        return min(full, max(8.0, 2.5 * max(self.bites[-20:])))

    def wait_for_reel(self):
        c = self.cfg
        start = time.time()
        deadline = start + self.bite_limit()
        next_shake = next_locate = 0.0
        seen = 0
        self.shakes = 0
        self.cast_time = start
        self.reeling, self.zone, self.refused, self.noise_y = False, None, {}, None
        if "noise" in ART.get(c.get("rod_name"), ()):
            self.drawn_off = self.noise_home        # not where the last reel slid away to
        shake_seen = toggled = False
        while time.time() < deadline:
            r = self.interrupted()
            if r:
                return r
            now = time.time()
            if self.geom is None and self.reel_kind() not in ("ink", "glass", "notes", "pair", "pink", "drawn"):
                if now >= next_locate:
                    next_locate = now + 0.4
                    if self.try_locate():
                        self.nav_on = self.nav_on and self.nav_confirmed
                        return "reel"
            else:
                rd = self.read_reel()
                if rd.bar is not None and rd.fish is not None:
                    seen += 1
                    if seen >= 2:   # two frames in a row, so scenery doesn't fool us
                        self.nav_on = self.nav_on and self.nav_confirmed    # the reel ends it
                        return "reel"
                else:
                    seen = 0
            if c["shake_mode"] == "auto" and now >= next_shake and now - start > 1.0:
                next_shake = now + c["shake_interval_seconds"]
                if self.shake_visible():
                    self.shakes += 1
                    shake_seen = True
                    self.nav_unconfirmed = 0
                    self.nav_confirmed = True     # navigation is on; never toggle it again
                    self.tap("enter")
                elif (not shake_seen and not toggled and not self.nav_confirmed and not self.nav_on
                      and self.nav_unconfirmed < 2
                      and now - start > c["shake_toggle_after_seconds"]):
                    # No reel yet and no selected Shake button: Roblox UI navigation is
                    # probably off, so the button is somewhere random. Toggle it.
                    self.tap("\\")
                    self.nav_on = True
                    self.nav_unconfirmed += 1
                    toggled = True
                    print("   turned Roblox UI navigation on for shaking", flush=True)
            time.sleep(0.01)
        if self.nav_on and not self.nav_confirmed and roblox_in_front():
            self.tap("\\")                # no Shake button: off again, or it swallows the walking keys
            self.nav_on = False
        return "timeout"

    def reel(self):
        """Play the reel minigame. Returns (result, stats)."""
        c = self.cfg
        self.reeling, self.ink_off = True, None
        left, right = self.geom[0], self.geom[1]
        taps = self.reel_kind() == "glass"
        ctl = AdaptiveController(left, right, c["horizon_seconds"], self.reel_kind() == "flips",
                                 self.tap_limits()[0] if taps else 0.0)
        notes = Notes(left, right, self.note_speed) if self.reel_kind() == "notes" else None
        metro = None
        if self.reel_kind() == "beat":
            metro = Metronome(left, right, self.geom[2], self.beat_period)
            metro.lag = self.beat_lag
            ctl.beat = lambda a, b: metro.beats(a, b) if metro.ready() else None
        looks = [] if self.went is not None or notes else None       # a rod test, or notes: how fast it looks
        edges, was_held = [], self.holding          # Requiem: [time, on the fish, progress it gave]
        if self.zone:
            ctl.must = 4.0
        if self.learned:                  # same rod as last reel: start from what we learned
            ctl.remember(self.learned, self.learned_delay)
        y, tw = self.reel_y(), right - left
        up = 1.24 if notes else 0.27 if metro else 0.2      # the notes fall from high above
        low = 0.17
        if self.reel_kind() == "drawn" and c.get("rod_name") in ART:
            tall = ART[c["rod_name"]]["tall"]       # a tall drawing: all of it has to be in the live view
            up, low = max(up, tall[0] + 0.02), max(low, tall[1] + 0.02)
        self.scr.follow(left - 0.05 * tw, y - up * tw, 1.1 * tw, (up + low) * tw)
        start = last_seen = time.time()
        plan = self.otter = ItemPlan(self.item_rates) if c.get("_items") and self.reel_kind() in ("", "flips") else None
        self.trace = [] if c.get("_trace") else None
        self.film, self.clicks = ([], []) if self.reel_kind() in ("ink", "glass") or c.get("_film") else (None, None)
        self.film_from, self.film_pics, self.film_held = start, [None] * 4, int(self.holding)
        self.film_odd, self.film_learned = 0, self.learned
        frames = inside = tracked = 0
        progress_hist = []
        fish_v = bar_v = 0.0
        prev = last_fish = odd = None
        end_seen = start                  # when the fish was last seen anywhere but at the very end
        seen_fish = None
        bar_w = None                      # width of the bar while it was bright
        self.bar_known, widths = None, []
        on_fish = False
        slip, unseen = None, [0, 0]       # how the perfect was lost; looks without fish, without bar
        margin, gap, was_seen = None, 0.0, None     # how near the fish came to the bar's end; longest time without a look
        votes = 0                         # 3 or more: this progress bar fills up with black
        while True:
            r = self.interrupted()
            if r:
                self.end_turn()
                self.hold(False)
                return r, None
            t0 = time.time()
            rd = self.read_reel()
            for done in self.end_turn():
                ctl.turned(done)
                if metro and ctl.action:
                    self.beat_press(metro, ctl, done)
                if taps:
                    edges.append([done, on_fish, None])
                    was_held = self.holding
            if metro:
                self.watch_metro(metro)
            now = time.time()
            frames += 1
            begun = t0
            if self.scr.streamed:
                t0 = min(now, self.scr.shot_at)     # when the picture was really shown
            if looks is not None:
                looks.append((t0, self.scr.streamed, now, None if rd.bar is None else
                              ((rd.bar[0] + rd.bar[1]) / 2.0 - left) / (right - left), begun))
            if self.film is not None:               # what it saw, before anything is guessed
                self.film.append([t0, getattr(self.scr, "shot_at", now), now, rd.fish, rd.bar, rd.dim, rd.progress,
                                  int(self.holding), None, None, rd.raw, None])
                self.keep_strip(rd)
            if rd.bar is not None:
                bar_w = rd.bar[1] - rd.bar[0]
                if len(widths) < 5:
                    widths.append(bar_w)
                    self.bar_known = sorted(widths)[len(widths) // 2] if len(widths) > 2 else None
            elif rd.dim is not None and bar_w and abs(rd.dim[1] - rd.dim[0] - bar_w) <= (0.45 if self.bar_last else 0.15) * bar_w:
                rd.bar = rd.dim           # same bar, just dimmed: the fish is outside it
            unseen[0] += rd.fish is None and rd.bar is not None
            if rd.bar is None:
                unseen[1] += 1
                gone = now - last_seen
                full = bool(progress_hist) and progress_hist[-1][1] >= 0.97   # plainly a catch
                if gone > (0.35 if full else c["reel_lost_seconds"]):
                    self.hold(False)
                    # A real reel ends with the progress bar full (caught) or empty (lost).
                    # Part-full means we probably just lost sight of the bar, so keep
                    # looking, otherwise one fish gets counted as several.
                    recent = [p for tt, p in progress_hist if tt >= last_seen - 0.5]
                    unsure = bool(recent) and max(recent) < 0.85 and min(recent) > 0.08
                    if unsure and gone <= c["reel_unsure_seconds"]:
                        continue
                    if ctl.samples >= 20:
                        self.learned, self.learned_delay = ctl.accel, ctl.delay
                    if notes:
                        self.tell_notes(notes, start)
                    if metro:
                        self.tell_beat(metro, last_seen - start)
                    if self.zone:
                        self.tell_noise()
                    if plan is not None:
                        self.tell_items(plan)
                    if looks:
                        self.tell_looks(looks, ctl)
                        self.tell_path(looks, ctl)
                    recent = [p for tt, p in progress_hist if tt >= last_seen - 0.5]
                    final = max(recent) if recent else 0.0
                    if taps:                        # each tap adds 5%, so the last look can be short of full
                        final = 1.0 if final >= 0.9 else min(final, 0.45)   # not sure: says_caught() tells
                    return ("caught" if final >= c["catch_progress"] else "lost"), {
                        "seconds": last_seen - start,
                        "fps": frames / max(0.01, now - start),
                        "inside": inside / max(1, tracked),
                        "progress": final, "snapped": bool(recent) and 0.08 < max(recent) and bool(edges)
                        and last_seen - edges[-1][0] < 0.6, "taps": edges,
                        "slip": slip, "unseen": unseen, "gap": gap, "margin": margin if margin is None else round(margin, 3),
                        "a_hold": ctl.a_hold / ctl.span, "a_rel": ctl.a_rel / ctl.span}
                continue
            last_seen = now
            if rd.ink is not None:
                if votes < 3:
                    votes += rd.ink[1]
                    if votes == 3:
                        progress_hist = []          # read as a normal bar until now
                if votes >= 3:
                    rd.progress = rd.ink[0]
            if self.trace is not None:
                self.trace.append([round(t0 - start, 4), round(now - start, 4), rd.fish, rd.bar[0], rd.bar[1],
                                   rd.progress, int(self.holding), int(rd.bar is rd.dim)])
            if rd.progress is not None:
                ctl.low = rd.progress < (0.2 if ctl.low else 0.12)
                progress_hist.append((now, rd.progress))
                if len(progress_hist) > 60:
                    del progress_hist[:20]
            if taps and rd.progress is not None:
                for e in edges[-3:]:                # what the taps before gave
                    if e[2] is None and now - e[0] >= 0.15:
                        before = [p for tt, p in progress_hist if tt <= e[0] + 0.03]
                        e[2] = rd.progress - before[-1] if before else 0.0
            if rd.fish is not None and last_fish is not None and not rd.bar[0] <= rd.fish <= rd.bar[1] \
                    and min(rd.fish - left, right - rd.fish) < 0.012 * tw and abs(rd.fish - last_fish) > 0.15 * tw \
                    and now - end_seen < 0.6:
                rd.fish = None            # the track's own end, seen beside the bar (Olympian Godbreaker)
            elif rd.fish is not None:
                end_seen = now
            if rd.fish is None:
                if last_fish is None:
                    continue
                rd.fish = last_fish       # marker hidden for a frame: it can't have gone far
            if self.blood and last_fish is not None and abs(rd.fish - last_fish) > 0.12 * (right - left) \
                    and (odd is None or abs(rd.fish - odd) > 0.08 * (right - left)):
                odd, rd.fish = rd.fish, last_fish         # a jump counts once a second frame shows it too
            else:
                odd = None
            last_fish = rd.fish
            tracked += 1
            near = min(rd.fish - rd.bar[0], rd.bar[1] - rd.fish) / ctl.span
            margin = near if margin is None else min(margin, near)
            if was_seen is not None:
                gap = max(gap, t0 - was_seen)
            was_seen = t0
            on_fish = rd.bar[0] <= rd.fish <= rd.bar[1]
            if on_fish:
                inside += 1
            elif slip is None:
                slip = (now - start, (rd.fish - (rd.bar[0] + rd.bar[1]) / 2.0) / ctl.span, seen_fish, rd.fish / ctl.span)
            seen_fish = rd.fish / ctl.span
            if c["controller"] == "simple":
                center = (rd.bar[0] + rd.bar[1]) / 2.0
                if prev is not None and now - prev[0] > 0:
                    dt = now - prev[0]
                    fish_v = 0.6 * fish_v + 0.4 * (rd.fish - prev[1]) / dt
                    bar_v = 0.6 * bar_v + 0.4 * (center - prev[2]) / dt
                prev = (now, rd.fish, center)
                want = decide_hold(rd.fish, rd.bar, fish_v, bar_v, left, right,
                                   c["lookahead_seconds"], c["deadzone_px"])
            else:
                aims = notes.look(t0, rd.notes, rd.bar, rd.red) if notes else rd.aims
                self.aria_gap = 0.18 if aims else 0.09
                if plan is not None:
                    place = lambda v: (v - left) / tw
                    way = plan.look(t0, rd.item and (place(rd.item[0]), rd.item[1]), rd.progress,
                                    (place(rd.bar[0]), place(rd.bar[1])), place(rd.fish))
                    ctl.item = None if way == "fish" else (way, plan.x)
                want = ctl.update(t0, rd.fish, rd.bar, now=time.time(), aims=aims)
            pressed = want and not self.holding
            self.hold(want)
            if metro and pressed and self.holding:
                self.beat_press(metro, ctl, time.time())
            if self.film:
                self.film[-1][6], self.film[-1][8], self.film[-1][9] = rd.progress, int(want), ctl.turn
                self.film[-1][11] = (time.time(), ctl.accel, ctl.delay) + (ctl.speeds or (None, None))
            if taps and self.holding != was_held:
                edges.append([time.time(), on_fish, None])
                was_held = self.holding
            if ctl.turn is not None and self.holding == want:
                self.plan_turn(ctl.turn, ctl.again)

    def tell_looks(self, looks, ctl):
        """For the rod test: how long a look takes, and which push and delay explain the bar best."""
        mid = lambda v: sorted(v)[len(v) // 2] * 1000 if v else 0
        fits, pts = [], [(q[0], q[3], 0) for q in looks if q[3] is not None]
        for a in ctl.ACCELS:
            for d in ctl.DELAYS:
                miss = []
                for i in range(12, len(pts), max(1, len(pts) // 40)):
                    past = [p for p in pts[max(0, i - 24):i] if p[0] <= pts[i][0] - 0.2][-6:]
                    if len(past) >= 3 and pts[i][0] - past[0][0] < 1.2:
                        x, v = ctl._state(past, a, d)
                        miss.append(abs(ctl._advance(x, v, past[-1][0], pts[i][0], a, d)[0] - pts[i][1]))
                if len(miss) > 5:
                    fits.append((mid(miss), a, d))
        fits.sort()
        print("   looks: %.0f a second, %d%% live; a look takes %.0f ms, the picture is %.0f ms old then, thinking %.0f ms; best fit %s"
              % (len(looks) / max(0.1, looks[-1][2] - looks[0][2]), 100 * sum(1 for q in looks if q[1]) / len(looks),
                 mid([q[2] - q[4] for q in looks]), mid([q[2] - q[0] for q in looks]),
                 mid([b[4] - a[2] for a, b in zip(looks, looks[1:])]),
                 ", ".join("%.1f/%.2f: %.0f" % (f[1], f[2], f[0]) for f in fits[:4])), flush=True)

    beat_period, beat_lag, beat_last = None, 0.1, None
    beat_seen = ()                                  # [(angles around a click, sections, was it a beat), ...]
    BEAT_LAGS = [0.01 * k for k in range(-2, 25)]

    def beat_learn(self):
        """How long after a press the game counts it: the delay that explains best which clicks were beats."""
        if len(self.beat_seen) < 6:
            return
        score = []
        for k in range(len(self.BEAT_LAGS)):
            good = 0.0
            for angles, sections, hit in self.beat_seen:
                on = any((-90 if lo <= 14 else lo) <= angles[k] <= (270 if hi >= 166 else hi) for lo, hi in sections)
                good += on == hit
            score.append(good)
        top = max(score)
        best = [k for k, v in enumerate(score) if v >= top - 0.5]
        runs = [[best[0]]]                          # the middle of the widest stretch of good ones
        for k in best[1:]:
            if k == runs[-1][-1] + 1:
                runs[-1].append(k)
            else:
                runs.append([k])
        wide = max(runs, key=len)
        self.beat_lag = self.BEAT_LAGS[wide[len(wide) // 2]]
        print("   beat: delay %.2f explains %d of %d clicks (%.2f to %.2f do)" % (
            self.beat_lag, top, len(self.beat_seen), self.BEAT_LAGS[wide[0]], self.BEAT_LAGS[wide[-1]]), flush=True)

    def watch_metro(self, metro):
        """The part of the picture with the Lullaby's metronome, from the same moment as the reel."""
        x, y, w, h = metro.box
        region = {"left": int(x), "top": int(y), "width": int(w), "height": int(h)}
        got = self.scr.stream.cut(region, self.scr.used - 1) if self.scr.stream is not None and self.scr.streamed else None
        if got:
            _, shot, shown = got
        else:
            shown = time.time()
            shot = self.scr.sct.grab(region)
        rgb = shot.rgb
        metro.box = (region["left"], region["top"], region["width"], region["height"])
        metro.look(shown, rgb, shot.size.width, shot.size.height, shot.size.width / float(region["width"]))

    def beat_press(self, metro, ctl, when):
        ctl.beat_used.append(when)
        del ctl.beat_used[:-12]
        ctl.beat_apart = metro.apart()
        if metro.ready():
            metro.presses.append(when)
            metro.told.append(([metro.angle(when + v) for v in self.BEAT_LAGS], list(metro.sections)))

    def tell_beat(self, metro, seconds):
        """One line about the clicks of this reel. If many of them miss, the game counts them
        sooner or later than expected: try another delay, and keep the best."""
        n, bad = len(metro.presses), len(metro.misses)
        self.beat_last = (n, bad, seconds)
        if metro.swing:
            self.beat_period = metro.swing[0]
        print("   beat: %d clicks, %d off (red %d times), swing %s, off by %s degrees, sections %s, delay %.2f"
              % (n, bad, metro.flashes, "%.3f s" % metro.swing[0] if metro.swing else "not found",
                 "-" if metro.off is None else "%.0f" % metro.off, metro.sections, self.beat_lag), flush=True)
        near = lambda k: k and metro.presses[k] - metro.presses[k - 1] < 0.2     # which of the two was red?
        self.beat_seen = (list(self.beat_seen) + [
            (a, b, p not in metro.misses) for k, (p, (a, b)) in enumerate(zip(metro.presses, metro.told))
            if not near(k) and p < metro.last - 0.4])[-60:]
        self.beat_learn()

    paths_told = 0

    def tell_path(self, looks, ctl):
        """For the first reels of a rod test: where the bar was, and when the button changed."""
        pts = [(q[0], q[3]) for q in looks if q[3] is not None]
        if self.went is None or self.paths_told >= 6 or len(pts) < 40:
            return
        self.paths_told += 1
        t0, last = pts[0][0], pts[0][0]
        out = []
        for t, x in pts:
            out.append("%d:%03d" % (round((t - last) * 1000), round(x * 1000)))
            last = t
        print("   path: half %.3f; %s" % (ctl.half, " ".join(out)))
        print("   button: " + " ".join("%s%.3f" % ("+" if on else "-", t - t0) for t, on in ctl.cmds if t > 0), flush=True)

    def tell_notes(self, notes, start):
        """Pinion's Aria: one line about the notes of this reel."""
        self.note_speed = notes.speed
        print("   notes: %d of %d under the bar, red %d times%s; falling %.2f/s; %s"
              % (sum(1 for n in notes.done if n[2]), len(notes.done), len(notes.reds),
                 " (at %s s)" % ", ".join("%.1f" % (r - start) for r in notes.reds) if notes.reds else "",
                 notes.speed, " ".join("%.1f%s" % (n[1] - start, "" if n[2] else "x(%.2f from %.1f high, %d looks, bar %.2f)" % (n[0], n[5], n[4], n[6]))
                                        for n in notes.done)), flush=True)
        # When a note really counts: the bar turns red right after one that was missed.
        late = []
        for r in notes.reds:
            near = min(notes.done, key=lambda n: abs(r - n[1]), default=None)
            if near and abs(r - near[1]) < 0.45:
                late.append("%+.2f%s" % (r - near[1], " (I thought it was a hit)" if near[2] else ""))
        if late:
            print("   red came %s s after the note's expected landing" % ", ".join(late), flush=True)

    # --- logging
    got_wanted = False                              # the last fish is the one the Angler wants
    counted_for, reel_over = None, 0.0              # the rod these numbers belong to; when the last reel ended
    casts = 0
    ends = {}                                       # how they ended: {what: how many}
    slips = []                                      # the last catches: True if the fish never left the bar, None if it can't tell

    def ended(self, how, stats=None, line=""):
        """One line for every cast, so that nothing gets lost quietly: reels it missed, slips, long gaps between looks."""
        self.ends[how] = self.ends.get(how, 0) + 1
        row = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "rod": self.cfg.get("rod_name", ""), "end": how,
               "wait": round(self.bites[-1] if stats and self.bites else time.time() - self.cast_time, 1)}
        if stats:
            self.reel_over = time.time()
            whole = None if stats["unseen"][0] + stats["unseen"][1] > 3 or stats["gap"] > 0.2 else stats["slip"] is None
            if stats["slip"] is not None:
                whole = False
            if how == "caught":
                self.slips = list(self.slips)[-199:] + [whole]
            row.update(seconds=round(stats["seconds"], 2), inside=round(stats["inside"], 4), whole=whole, margin=stats["margin"],
                       slip=None if stats["slip"] is None else round(stats["slip"][0], 2), unseen=stats["unseen"],
                       gap=round(stats["gap"], 3), looks=round(stats["fps"]), line=line)
        elif how == "no bite":
            row.update(refused=self.refused or {}, off=round(self.drawn_off, 1))
        try:
            if os.path.exists(CASTS_LOG) and os.path.getsize(CASTS_LOG) > 5000000:
                os.replace(CASTS_LOG, CASTS_LOG + ".old")
            with open(CASTS_LOG, "a") as f:
                f.write(json.dumps(row) + "\n")
        except (OSError, TypeError, ValueError):
            pass

    def no_bite(self):
        """Nothing bit, or it didn't notice: the game's own line about a catch gives that away.
        It stays for up to 8 seconds, so right after a reel it is still about that one."""
        how = "missed reel" if time.time() - self.reel_over > 14 and self.says_caught() else "no bite"
        self.ended(how)
        if how == "missed reel" or self.refused:
            print("   %s; not taken for a reel: %s; looked %.1f points from the usual row" % (
                "a fish came in without me, I didn't notice the reel" if how == "missed reel" else "nothing I took for a bite",
                ", ".join("%s %d times" % q for q in sorted(self.refused.items())) or "nothing seen", self.drawn_off), flush=True)
        self.noise_home = 0.0                       # maybe that was wrong: back to the usual row

    def known_reel(self):
        """Where reels were really played, as long as the window still has that size. Else None."""
        known = self.cfg.get("reel_proved")
        if not known or not self.win or abs(known[3] - self.win[2]) >= 1 or abs(known[4] - self.win[3]) >= 1:
            return None
        x, y = self.win[0], self.win[1]
        return x + known[0], x + known[1], y + known[2]

    def look_for_water(self):
        """Hook for fisch_night.py, which turns when the casts seem to end up on land."""

    def tell_casts(self):
        """For the log now and then: how the casts ended, and how many catches never let go of the fish."""
        known = [v for v in self.slips if v is not None]
        text = "%d casts: %s" % (self.casts, ", ".join("%d %s" % (n, k) for k, n in sorted(self.ends.items(), key=lambda q: -q[1])) or "-")
        if self.slips:
            text += "; fish never left the bar in %d of the last %d catches" % (sum(known), len(known))
            if len(known) < len(self.slips):
                text += " (%d more couldn't be judged)" % (len(self.slips) - len(known))
        return text

    def log_catch(self, result, stats):
        new = not os.path.exists(LOG_PATH)
        try:
            with open(LOG_PATH, "a", newline="") as f:
                wr = csv.writer(f)
                if new:
                    wr.writerow(["time", "rod", "result", "seconds", "fish_inside_bar_pct",
                                 "fps", "final_progress_pct", "time_of_day", "weather", "event"])
                wr.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), self.cfg.get("rod_name", ""),
                             result, "%.1f" % stats["seconds"], "%d" % int(100 * stats["inside"] + 1e-6),     # 99.6 isn't "never let go"
                             "%.0f" % stats["fps"], "%.0f" % (100 * stats["progress"]),
                             self.sky["time"] or "", self.sky["weather"] or "", self.sky["event"] or ""])
        except OSError:
            pass

    # --- menu actions
    learned_delay = None                            # how long the game takes to react to the button, from the last reel
    went = None                                     # the rod test: [(result, seconds, share inside), ...]

    def run(self, countdown=5):
        c, k = self.cfg, self.keys
        self.style = None                           # look of this rod's reel: "white" or "red"
        self.reds = self.pinks = 0
        self.blood = False                          # its bar turns red and shrinks (Ruinous Oath)
        self.drawn_off = self.drawn_look = 0
        self.noise_home = 0.0
        if self.counted_for != c.get("rod_name"):   # it goes on counting from round to round
            self.counted_for, self.casts, self.ends, self.slips = c.get("rod_name"), 0, {}, []
        self.zone, self.worth = None, []
        if c.get("reel_proved"):                    # a search during the last rod may have ended in the wrong place:
            self.win = None                         # refresh_window() goes back to where a reel was really played
        k.reset()
        if not self.refresh_window():
            say(c, "I can't find the Roblox window. Open Roblox and join Fisch first.")
            return
        goal = int(c.get("goal") or 0)
        say(c, "Starting in %d seconds. Click on Roblox, stand at water, and equip your rod. "
               "Press %s to pause, %s to stop.%s"
               % (countdown, key_label(c["hotkey_pause"]), key_label(c["hotkey_stop"]),
                  (" I'll stop after %d catches." % goal) if goal else ""))
        for _ in range(countdown * 10):
            if k.stop.is_set():
                say(c, "Stopped.")
                return
            time.sleep(0.1)

        if c.get("_focus"):
            focus_roblox()
            standard_window()
            self.refresh_window()
        awake = keep_awake()
        self.caught = self.lost = 0
        try:
            self._fish(goal)
        except KeyboardInterrupt:         # Ctrl-C in Terminal
            self.halted = True
        finally:
            self.hold(False)
            if self.nav_on and not roblox_in_front() and roblox_window():
                focus_roblox()            # stopped from the panel, so that is in front
            if self.nav_on and roblox_in_front():
                self.tap("\\")            # put Roblox UI navigation back the way it was
                self.nav_on = self.nav_confirmed = False
            if awake:
                awake.terminate()
        caught, lost = self.caught, self.lost
        total = caught + lost
        say(c, "Stopped. Caught %d, lost %d%s." % (
            caught, lost, (", %.0f percent" % (100.0 * caught / total)) if total else ""))

    def _fish(self, goal):
        c, k = self.cfg, self.keys
        timeouts = closes = 0
        background_said = False
        say(c, "Fishing.")
        while True:
            r = self.interrupted()
            if r == "stop":
                break
            if r == "pause":
                time.sleep(0.1)
                continue
            if r == "background":
                if not background_said:
                    say(c, "Roblox isn't in front, so I've paused. Click on Roblox to continue.")
                    background_said = True
                time.sleep(0.3)
                continue
            if background_said:
                say(c, "Roblox is back. Continuing.")
                background_said = False
                time.sleep(1.0)
            if not self.refresh_window():
                say(c, "The Roblox window is gone. Stopping.")
                break
            if closes < 2 and self.inventory_open():  # left open by an interruption
                closes += 1
                self._click(CLOSE_BTN)
                time.sleep(0.8)
                continue
            closes = 0
            if self.read_sky():
                self.tend_sky()
                if self.interrupted():
                    continue
            self.hold_rod()
            self.before_cast()
            if self.interrupted() or self.cast():
                continue
            self.casts += 1
            r = self.wait_for_reel()
            if r == "timeout":
                timeouts += 1
                self.no_bite()
                if self.rejoined():           # the game had disconnected
                    timeouts = 0
                    was, self.win, self.bites = self.win, None, []
                    if not self.refresh_window():
                        self.win = was
                    continue
                print("   no bite, recasting (%d in a row)" % timeouts, flush=True)
                if timeouts > 1:
                    self.bites = []           # slower water or weather now: learn it again
                elif self.after_catch and self.wait < 2.0:
                    self.wait += 0.4          # cast too soon after the catch
                    print("   waiting %.1fs after catches from now on" % self.wait, flush=True)
                self.after_catch = False
                # Maybe there was a reel and it couldn't read it: one odd look had settled on
                # the wrong colour for the bar (Evil Pitchfork: white on dark red). Learn it anew.
                self.style, self.blood, self.reds, self.pinks = None, False, 0, 0
                if timeouts % 2 == 0:
                    # Maybe it looks in the wrong place: back to where reels were really played. Only without such
                    # a place, or once after many tries, search anew: that can settle on something in the scenery.
                    if self.known_reel():
                        self.geom = None if timeouts % 8 == 6 else self.known_reel()
                    elif timeouts < 5:
                        self.geom = None
                    self.rod_away()
                self.look_for_water()
                if timeouts == 2:
                    say(c, "No bites for a while. Check that your rod is equipped and you are facing water.")
                if timeouts >= max(3, int(c["give_up_after_no_bites"])):
                    say(c, "Still no bites after %d casts, so something is wrong. Stopping." % timeouts)
                    break
                continue
            if r != "reel":
                self.ended("interrupted")
                continue
            timeouts = 0
            self.after_catch = False
            self.bites.append(time.time() - self.cast_time)
            print("   bite after %.1fs (shook %d times)" % (time.time() - self.cast_time, self.shakes),
                  flush=True)
            try:
                r, stats = self.reel()
            finally:
                self.scr.unfollow()
            if r == "caught" and self.geom and self.reel_kind() not in ("pair", "pink"):    # those find it themselves
                x, y, w, h = self.win
                spot = [self.geom[0] - x, self.geom[1] - x, self.geom[2] - y, w, h]
                if stats["inside"] > 0.5 and spot != c.get("reel_proved"):
                    c["reel_proved"] = spot
                    save_config(c)
            if r not in ("caught", "lost"):
                self.ended("interrupted")
                continue
            if stats["seconds"] < 1.0:        # a leftover glimpse of the last reel, not a fish
                self.ended("glimpse")
                if self.reel_kind() not in ("pair", "pink"):
                    self.geom = self.known_reel() or self.geom      # or a search that settled on the scenery
                continue
            if self.zone and stats["inside"] > 0.3 and stats["seconds"] > 2.0:
                self.noise_home = self.zone.get("entry", self.noise_home)      # a reel was really played there
            if r == "lost" and self.says_caught():
                r = "caught"                  # an enchant like Rage finished it before the bar was full
            if r == "caught":
                self.caught += 1
            else:
                self.lost += 1
            if self.went is not None:
                self.went.append((r, stats["seconds"], stats["inside"]))
            if self.reel_kind() == "glass":
                self.learn_taps(r, stats)
            if self.reel_kind() == "ink":           # why it wasn't perfect, to make it better
                s = stats["slip"]
                print("   %s; %.0f looks a second, fish unseen %d times, bar %d" % (
                    "never let go" if s is None else "slipped off after %.1f s: fish %.2f from the middle, moved %.2f since "
                    "the look before" % (s[0], s[1], s[3] - s[2] if s[2] is not None else 0),
                    stats["fps"], stats["unseen"][0], stats["unseen"][1]), flush=True)
            self.log_catch(r, stats)
            line = ""
            if self.zone and r == "caught":
                line = self.catch_line((0.27, 0.685, 0.5, 0.115))       # its extra fish has a line of its own
                self.tell_worth(line, stats)
            rest = time.time() + self.wait
            if self.otter is not None and (self.otter.x is not None and self.otter.top >= 0.3 or self.item_full is None):
                line = self.catch_line((0.27, 0.685, 0.5, 0.115))       # Ollie has a line of his own
                if self.note_item(line) and not self.item_full:      # the game says so: its meter was just hard to see
                    self.item_count, self.item_full = (self.item_count[0] + (self.item_full is None), self.item_count[1] + 1), True
                    print("   item: got it after all [items %d of %d]" % self.item_count[::-1], flush=True)
            if c.get("_lines") and not line and r == "caught":
                line = self.catch_line()            # in the pause that is there anyway
            self.ended(r, stats, line)
            wanted = c.get("_want")                 # the Angler's fish
            got_it = self.got_wanted = r == "caught" and wanted and re.sub(r"[^a-z]", "", wanted.lower()) in re.sub(r"[^a-z]", "", line.lower())
            if self.film:
                self.keep_film(r, stats, self.catch_line() if r == "caught" else "")
            if self.trace:
                with open(c["_trace"], "a") as f:
                    f.write(json.dumps({"rod": c.get("rod_name", ""), "result": r, "left": self.geom[0],
                                        "right": self.geom[1], "frames": self.trace}) + "\n")
            print("   %s: %.1fs, fish inside bar %.0f%%, %.0f fps, progress %.0f%%, "
                  "learned accel hold %.1f / release %.1f  [caught %d, lost %d]"
                  % (r.upper(), stats["seconds"], 100 * stats["inside"], stats["fps"],
                     100 * stats["progress"], stats["a_hold"], stats["a_rel"], self.caught, self.lost),
                  flush=True)
            if c["announce_each_catch"]:
                say(c, ("Caught %d." % self.caught) if r == "caught" else "Lost one.")
            if got_it:
                break
            if goal and self.caught >= goal:
                say(c, "Goal reached: %d catches." % self.caught)
                break
            if c.get("_most") and self.caught + self.lost >= c["_most"]:
                break
            if goal and not self.caught and self.lost >= 15:       # no use going on like this
                say(c, "Lost %d in a row without a catch. Stopping this round." % self.lost)
                break
            self.after_catch = True
            time.sleep(max(0.0, rest - time.time()))

    def keep_strip(self, rd):
        """Hold on to the picture of a few looks: one at random, and up to three odd ones (no fish, no
        bar, or a bar of another width). They are only written to disk after the reel."""
        n, shot = len(self.film) - 1, self.strip
        if shot is None:
            return
        if random.random() * (n + 1) < 1:
            self.film_pics[0] = (n, shot)
        wide = self.bar_known
        odd = (rd.bar is None) != (rd.fish is None) or bool(
            wide and rd.raw and rd.raw[0] is not None and abs(rd.raw[1] - rd.raw[0] - wide) > 0.06 * wide)
        if odd:
            self.film_odd += 1
            k = self.film_odd if self.film_odd <= 3 else 1 + int(random.random() * self.film_odd)
            if k <= 3:
                self.film_pics[k] = (n, shot)

    def save_strips(self, stamp):
        """Write those pictures. Returns [[which look, file name, is it an odd one], ...]"""
        out = []
        try:
            if not os.path.isdir(REEL_PICS):
                os.mkdir(REEL_PICS)
            odd, done = {p[0] for p in self.film_pics[1:] if p}, set()
            for i, (n, shot) in [(i, p) for i, p in enumerate(self.film_pics) if p]:
                if n in done:                       # the random one was an odd one too
                    continue
                done.add(n)
                name = "%s_%s_%03d.png" % ("odd" if i else "random", stamp, n)
                mss.tools.to_png(shot.rgb, (shot.size.width, shot.size.height), output=os.path.join(REEL_PICS, name))
                out.append([n, name, int(n in odd)])
            for kind, most in PICS_MOST.items():    # the oldest of each kind go first
                there = sorted(f for f in os.listdir(REEL_PICS) if re.match(kind + r"_\d{8}_\d{6}_\d+\.png$", f))
                for f in there[:-most]:
                    os.remove(os.path.join(REEL_PICS, f))
        except (OSError, ValueError):
            pass
        return out

    def keep_film(self, result, stats, line):
        """Write down everything about this reel, to compare the simulator with the real game.
        Places are parts of the track (0 is its left end), times are seconds since the reel began."""
        left, wide, t = self.geom[0], float(self.geom[1] - self.geom[0]), self.film_from

        def at(v):
            return None if v is None else round((v - left) / wide, 4)

        def sec(v):
            return None if v is None else round(v - t, 4)
        looks = [[sec(a), sec(b), sec(c), at(fish), at(bar and bar[0]), at(bar and bar[1]), at(dim and dim[0]),
                  at(dim and dim[1]), None if p is None else round(p, 4), held, want, sec(turn),
                  at(raw and raw[0]), at(raw and raw[1]), raw and round(raw[2], 2), raw and raw[3]]
                 + ([sec(plan[0])] + [None if v is None else round(v, 3) for v in plan[1:]] if plan else [None] * 5)
                 for a, b, c, fish, bar, dim, p, held, want, turn, raw, plan in self.film]
        stamp = time.strftime("%Y%m%d_%H%M%S")
        reel = {"format": 2, "version": self.version(), "held_at_start": self.film_held, "learned": self.film_learned, "row": self.ink_off,
                "bar_known": self.bar_known and round(self.bar_known / wide, 4), "horizon": self.cfg["horizon_seconds"],
                "pictures": self.save_strips(stamp), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "rod": self.cfg.get("rod_name", ""), "result": result,
                "seconds": round(stats["seconds"], 2), "inside": round(stats["inside"], 4), "line": line,
                "track": wide, "accel": [round(stats["a_hold"], 3), round(stats["a_rel"], 3)],
                "sky": [self.sky["time"], self.sky["weather"], self.sky["event"]],
                "looks": looks, "mouse": [[sec(a), sec(b), d] for a, b, d in self.clicks]}
        self.film = self.clicks = self.strip = None
        self.film_pics = []
        try:
            if os.path.exists(REELS_LOG) and os.path.getsize(REELS_LOG) > REELS_MOST:
                os.replace(REELS_LOG, REELS_LOG + ".old")
            with open(REELS_LOG, "a") as f:
                f.write(json.dumps(reel, separators=(",", ":")) + "\n")
        except (OSError, TypeError, ValueError):
            pass

    @staticmethod
    def version():
        try:
            with open(os.path.join(HERE, "version.json")) as f:
                return json.load(f).get("version")
        except (OSError, ValueError, AttributeError):
            return None

    WORTH = {"rhythmic": 11.0, "soultorn": 8.5, "flowed": 6.5}      # what the Noiseform's own mutations multiply a price by

    def tell_worth(self, text, stats):
        """Noiseform: what this catch brought, and the average so far. The game shows no prices, so it counts mutations."""
        fish = re.findall(r"caught an? (.+?) at ([\d.,]+)\s*kg", text, re.I)
        found = [next((m for m in self.WORTH if m in name.lower()), "") for name, _ in fish]
        told = self.zone["told"] if self.zone else []
        self.worth = list(self.worth) + [(time.time(), len(fish), sum(self.WORTH.get(m, 1.0) for m in found), found, stats["seconds"], len(told))]
        hours = max(0.02, (time.time() - self.worth[0][0] + 40) / 3600.0)
        every = [m for w in self.worth for m in w[3]]
        zoned = [w for w in self.worth if w[5]]
        print("   worth: %s | so far %d catches, %d fish, %s; %.1f fish an hour, worth %.0f plain ones an hour; reels %.1f s with zones, %.1f s without"
              % ("; ".join("%s %s kg" % q for q in fish) or "not read", len(self.worth), len(every),
                 ", ".join("%d %s" % (every.count(m), m.capitalize()) for m in self.WORTH), len(every) / hours,
                 sum(w[2] for w in self.worth) / hours, sum(w[4] for w in zoned) / max(1, len(zoned)),
                 sum(w[4] for w in self.worth if not w[5]) / max(1, len(self.worth) - len(zoned))), flush=True)

    def catch_line(self, area=None):
        """Hook for fisch_travel.py: what the game says about the fish just caught."""
        return ""

    def note_item(self, line):
        """Hook for fisch_night.py: what Ollie Otter found, from the game's own words."""

    def says_caught(self):
        """Hook for fisch_travel.py, which can read the game's "You just caught a ..." line."""
        return False

    def rejoined(self):
        """Hook for fisch_night.py, which can get back into the game after a disconnect."""
        return False

    # --- weather, day/night and totems
    def read_sky(self, seconds=2.5):
        """Update self.sky from the icons above "Max Level". False if they stay hidden."""
        x, y, w, h = self.win
        k = h / fisch_sky.REF_H                     # the HUD grows with the window height
        sx, sy, sw, sh = fisch_sky.STRIP
        left, top = x + w - (fisch_sky.REF_W - sx) * k, y + h - (fisch_sky.REF_H - sy) * k
        end = time.time() + seconds
        while True:
            shot, scale = self.scr.grab(left, top, sw * k, sh * k)
            rgb, iw, ih = shot.rgb, shot.size.width, shot.size.height

            def px(rx, ry):
                ix = min(iw - 1, max(0, int((rx - sx + 0.5) * k * scale)))
                iy = min(ih - 1, max(0, int((ry - sy + 0.5) * k * scale)))
                return _px(rgb, iw, ix, iy)

            sky, raw = fisch_sky.read(px, self.icons)
            if sky["time"] is not None:
                if raw and fisch_sky.remember_unknown(raw):
                    print("   new sky icon saved to sky_unknown.json", flush=True)
                if sky != self.sky:
                    more = [sky["event"]] if sky["event"] else []
                    if sky["surge"] and sky["event"] not in ("shiny surge", "luminous"):
                        more.append("luminous" if sky["surge"] == "sparkling" else "shiny surge")
                    print("   sky: " + ", ".join([sky["time"], sky["weather"] or "clear"] + more), flush=True)
                self.sky = sky
                return True
            if time.time() >= end or self.interrupted():
                return False
            time.sleep(0.2)

    def inventory_open(self):
        """True if the inventory is showing: its Weight, Rarity, Name and Value buttons, each in its
        own colour. (The red X alone won't do: red leaves or a red sky behind it look the same.)"""
        x, y, w, h = self.win
        left, top, wide, high = SORT_BTNS
        shot, _ = self.scr.grab(x + w * left, y + h * top, w * wide, h * high)
        rgb, iw, ih = shot.rgb, shot.size.width, shot.size.height
        for start, colour in SORT_COLOURS:
            rows = range(int(ih * start), min(ih, int(ih * (start + 0.155))))
            hits = 0
            for j in rows:
                for i in range(j * iw * 3, (j + 1) * iw * 3, 3):
                    hits += colour(rgb[i], rgb[i + 1], rgb[i + 2]) > 14
            if hits < 0.06 * iw * len(rows):
                return False
        return True

    def _slot_filled(self, spot):
        """Is there an item box at this inventory spot? (an empty panel is flat and dark)"""
        x, y, w, h = self.win
        shot, _ = self.scr.grab(x + w * (spot[0] - 0.03), y + h * (spot[1] - 0.045), w * 0.06, h * 0.09)
        rgb, n = shot.rgb, shot.size.width * shot.size.height
        return sum(1 for i in range(0, 3 * n, 3) if max(rgb[i:i + 3]) > 150) >= 0.02 * n

    typed = None                                    # what it typed into the inventory's search box last

    def _search(self, name, hold, keep=False):
        """Replace the inventory's search text. Returns whether the first and the second
        item box are filled (exactly one kind of item should be left).
        keep: leave the beginning that is the same as last time. Then read back what it says."""
        name = name.lower()
        old, self.typed = self.typed if keep else None, None
        same = 0 if old is None else len(os.path.commonprefix([old, name]))
        away = 40 if old is None else len(old) - same
        self._click(SEARCH_END)                     # cursor after the old search text
        time.sleep(0.3)
        for _ in range(3):                          # the click can land before the last letters
            self.tap(124, 0.05)                     # right arrow
        for key in ["delete"] * away + ["space" if ch == " " else ch for ch in name[same:]]:
            if self.interrupted():
                break
            self.tap(key, 0.05 if key == "delete" else hold)
        else:
            self.typed = name
        time.sleep(1.2)
        return self._slot_filled(FIRST_ITEM), self._slot_filled(SECOND_ITEM)

    def use_item(self, name):
        """Find an item in the inventory by name, use it once, then hold the rod again.
        Never types unless the inventory is really open, because letters walk the character."""
        ok = False
        if not self.inventory_open():
            self.tap("g")
            time.sleep(1.0)
        if self.inventory_open() and not self.interrupted():
            # Letters typed too fast get dropped when the game runs slowly.
            for hold in (0.05, 0.11):
                first, second = self._search(name, hold)
                if self.interrupted() or first:
                    break
            if self.interrupted():
                pass
            elif not first or second:
                print("   search for %s showed %s" % (name, "several items" if first else "nothing"), flush=True)
            else:
                self._click(FIRST_ITEM)
                time.sleep(0.6)
                ok = True
        if self.inventory_open():
            self._click(CLOSE_BTN)
            time.sleep(0.6)
        if ok and not self.inventory_open() and not self.interrupted():
            self._click(OPEN_WATER)
            time.sleep(1.5)
        self.hold_rod()
        return ok

    def rod_held(self, slot=1):
        """The first hotbar slot has a white edge while the rod is in your hand.
        The same goes for the other slots."""
        x, y, w, h = self.win
        fx, fy, fw, fh = ROD_SLOT
        fx += (slot - 1) * SLOT_STEP
        shot, _ = self.scr.grab(x + w * fx, y + h * fy, w * fw, h * fh)
        rgb, iw, ih = shot.rgb, shot.size.width, shot.size.height
        # The slot's border is one pixel wide: white when selected, else the same dark grey
        # whatever is behind it. Bright sand or a selected neighbour shows up next to it.
        for i in (iw // 2, iw // 2 + 1, iw // 2 - 1):
            column = [min(rgb[(j * iw + i) * 3:(j * iw + i) * 3 + 3]) for j in range(ih)]
            white = sum(v > 245 for v in column) / float(ih)
            grey = sum(24 <= v <= 36 for v in column) / float(ih)
            if max(white, grey) > 0.7:
                return white > grey
        return False

    def hold_rod(self):
        """Take the rod out if it's away. Pressing 1 also puts a held rod away, so look first."""
        for _ in range(2):
            if self.rod_held():
                return True
            if self.interrupted():
                return False
            self.tap("1")
            time.sleep(1.0)
        return self.rod_held()

    def rod_away(self):
        """Put the rod away. Now and then the game gets stuck in the middle of a cast: it takes no
        clicks any more until the rod has been away once. It comes out again before the next cast."""
        if self.interrupted() or not self.rod_held():
            return
        print("   putting the rod away once, in case the cast is stuck", flush=True)
        self.tap("1")
        time.sleep(1.2)

    def tend_sky(self):
        """Use totems if the sky isn't what "keep_sky" and "keep_surge" ask for."""
        if not self.tend_time():
            self.tend_surge()

    def tend_surge(self):
        """Keep the Night of the Luminous (10% more sparkling fish) or the Shiny Surge (3% more
        shiny ones) going. Both work by day and night and together with an aurora, but not with
        each other."""
        want, now = self.cfg.get("keep_surge"), time.time()
        if want not in ("sparkling", "shiny") or self.surge_tries >= 3 or now - self.last_surge < 30:
            return
        if self.sky["time"] is None:
            return
        seen = self.sky.get("surge")
        if seen == want:
            self.surge_tries = self.surge_missed = 0
            return
        self.surge_missed += 1
        if seen is None and self.surge_on and self.surge_on[0] == want and now - self.surge_on[1] < SURGE_SECONDS \
                and (self.surge_missed < 6 or self.surge_tries):
            return                                  # the star can't always be made out
        self.last_surge, self.surge_missed = now, 0
        used = self.use_item(want + " totem")
        if not used and self.interrupted():         # stopped halfway: not the totem's fault
            self.last_surge = 0.0
            return
        print("   %s %s totem" % ("used one" if used else "could not use one", want), flush=True)
        end = time.time() + (15 if used else 0)
        while time.time() < end and not self.interrupted():
            self.read_sky(1.0)
            if self.sky.get("surge") == want:
                self.surge_on, self.surge_tries = (want, time.time()), 0
                return
            time.sleep(0.5)
        if used:
            self.surge_on = (want, time.time())     # it may well be on, with its star hidden
        self.surge_tries += 1
        if self.surge_tries >= 3:
            say(self.cfg, "The %s totems aren't working, so I'll fish without them." % want)

    def tend_time(self):
        """Aurora, night or day. True if there was something to do for it, so nothing else now."""
        want = self.cfg.get("keep_sky")
        if not want or self.totem_tries >= 3:
            return False
        sky = self.sky
        if sky["time"] not in ("day", "night"):
            return True
        if sky["time"] == "day":
            self.aurora_on = False
            self.surge_missed = max(self.surge_missed, 4)   # in case it went with the night
        elif sky["event"] == "aurora":
            self.aurora_on = True
        if sky["event" if want == "aurora" else "time"] == want or (want == "aurora" and self.aurora_on):
            self.totem_tries = 0                    # an aurora lasts all night, even if its icon
            return False                            # can't be made out against the background
        if time.time() - self.last_totem < 30:
            return True
        totem = "aurora totem" if want == "aurora" and sky["time"] == "night" else "sundial totem"
        before = dict(sky)
        self.last_totem = time.time()
        used = self.use_item(totem)
        if not used and self.interrupted():         # stopped halfway: not the totem's fault
            self.last_totem = 0.0
            return True
        print("   %s %s" % ("used one" if used else "could not use one", totem), flush=True)
        end = time.time() + (25 if used else 0)
        while time.time() < end and not self.interrupted():
            self.read_sky(1.0)
            if (self.sky["time"], self.sky["event"]) != (before["time"], before["event"]):
                self.totem_tries, self.last_totem = 0, 0.0
                self.aurora_on = totem == "aurora totem" and self.sky["time"] == "night"
                return True
            time.sleep(0.5)
        self.totem_tries += 1
        if self.totem_tries >= 3:
            say(self.cfg, "The totems aren't working, so I'll fish without them.")
        return True

    def _dialog_open(self):
        x, y, w, h = self.win
        shot, _ = self.scr.grab(x + w * (CONFIRM_BTN[0] - CONFIRM_HALF[0]),
                                y + h * (CONFIRM_BTN[1] - CONFIRM_HALF[1]),
                                2 * w * CONFIRM_HALF[0], 2 * h * CONFIRM_HALF[1])
        return confirm_visible(shot.rgb, shot.size.width, shot.size.height)

    def _click(self, spot):
        """Click a spot in the game, but never when another app is in front."""
        if not self.gate():
            return
        x, y, w, h = self.win
        self.mouse.position = (x + w * spot[0], y + h * spot[1])
        time.sleep(0.04)
        self.mouse.move(1, 0)
        time.sleep(0.04)
        self.hold(True)
        time.sleep(self.click_time)
        self.hold(False)

    def _wait_dialog(self, want, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if self._dialog_open() == want:
                return True
            time.sleep(0.04)
        return False

    def appraise(self, countdown=5):
        """Appraise the fish you are holding again and again, with the inventory open."""
        c, k = self.cfg, self.keys
        k.reset()
        goal = int(c.get("goal") or 0)
        if goal <= 0:
            say(c, "Say how many appraisals to do, for example --goal 50.")
            return
        if not self.refresh_window():
            say(c, "I can't find the Roblox window.")
            return
        say(c, "Appraising %d times in %d seconds. Hold the fish and leave the inventory open. "
               "%s stops it." % (goal, countdown, key_label(c["hotkey_stop"])))
        for _ in range(countdown * 10):
            if k.stop.is_set():
                say(c, "Stopped.")
                return
            time.sleep(0.1)
        done = misses = 0
        while done < goal:
            r = self.interrupted()
            if r == "stop":
                break
            if r:
                time.sleep(0.2)
                continue
            if not self.refresh_window():
                say(c, "The Roblox window is gone. Stopping.")
                break
            if not self._dialog_open():
                self._click(APPRAISE_BTN)
                if not self._wait_dialog(True, 1.5):
                    misses += 1
                    if misses >= 4:
                        say(c, "The appraise window isn't opening. Stopping.")
                        break
                    continue
            if self.interrupted():
                continue
            time.sleep(0.08)
            self._click(CONFIRM_BTN)
            if not self._wait_dialog(False, 2.0):
                misses += 1
                if misses >= 4:
                    say(c, "The appraisal isn't going through. Stopping.")
                    break
                continue
            misses = 0
            done += 1
            if done % 10 == 0 or done == goal:
                print("   appraised %d of %d" % (done, goal), flush=True)
            time.sleep(0.35)
        say(c, "Stopped after %d appraisals." % done)

    def test(self):
        c, k = self.cfg, self.keys
        k.reset()
        if not self.refresh_window():
            say(c, "I can't find the Roblox window.")
            return
        say(c, "Test mode. Hook a fish and watch the line below. F is the fish, equals signs are "
               "your bar. Nothing is clicked. Press %s to stop." % key_label(c["hotkey_stop"]))
        while not k.stop.is_set():
            self.refresh_window()
            if self.geom is None:
                line = "looking for the reel bar..." + " " * 30
                if self.try_locate():
                    continue
            else:
                rd = self.read_reel()
                if rd.bar is None:
                    line = "reel bar not visible" + " " * 40
                else:
                    line = "%s fish:%s progress:%3.0f%%" % (
                        render_strip(rd.fish, rd.bar, self.geom[0], self.geom[1]),
                        "yes" if rd.fish is not None else "NO ",
                        100 * (rd.progress or 0))
            if self.shake_visible():
                line += "  SHAKE"
            print("\r" + line, end="", flush=True)
            time.sleep(0.1)
        print()
        k.reset()
        say(c, "Test finished.")


def render_strip(fish, bar, left, right, width=50):
    span = max(1.0, right - left)
    cells = ["."] * width

    def idx(x):
        return min(width - 1, max(0, int((x - left) / span * width)))

    if bar:
        for i in range(idx(bar[0]), idx(bar[1]) + 1):
            cells[i] = "="
    if fish is not None:
        cells[idx(fish)] = "F"
    return "[" + "".join(cells) + "]"


# --------------------------------------------------------------------------- permissions

def missing_permissions():
    """
    macOS fails SILENTLY without these: screenshots show only the wallpaper and
    clicks are dropped. So check up front. Returns a list of missing permission names.
    """
    missing = []
    try:
        if hasattr(Quartz, "CGPreflightScreenCaptureAccess") and not Quartz.CGPreflightScreenCaptureAccess():
            missing.append("Screen Recording")
            Quartz.CGRequestScreenCaptureAccess()  # makes Terminal appear in the list
        if hasattr(Quartz, "CGPreflightListenEventAccess") and not Quartz.CGPreflightListenEventAccess():
            missing.append("Input Monitoring")
            Quartz.CGRequestListenEventAccess()
    except Exception:
        pass
    try:
        import ApplicationServices
        if not ApplicationServices.AXIsProcessTrusted():
            missing.append("Accessibility")
    except Exception:
        pass
    return missing


# --------------------------------------------------------------------------- menu

def parse_args(argv, cfg):
    action, countdown = None, 5
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("--goal", "-g") and i + 1 < len(argv):
            cfg["goal"] = int(argv[i + 1]); i += 1
        elif a in ("--rod", "-r") and i + 1 < len(argv):
            cfg["rod_name"] = argv[i + 1]; i += 1
        elif a == "--countdown" and i + 1 < len(argv):
            countdown = int(argv[i + 1]); i += 1
        elif a == "--keep" and i + 1 < len(argv):
            cfg["keep_sky"] = argv[i + 1].lower(); i += 1
        elif a == "--set" and i + 1 < len(argv):       # any setting, e.g. --set cast_hold_seconds=1
            name, _, value = argv[i + 1].partition("="); i += 1
            if name in DEFAULTS and isinstance(DEFAULTS[name], (int, float)):
                cfg[name] = float(value)
            else:
                print("Unknown setting %r" % name)
        elif a == "--trace" and i + 1 < len(argv):
            cfg["_trace"] = argv[i + 1]; i += 1   # record every reel, for tuning
        elif a == "--focus":
            cfg["_focus"] = True
        elif a == "--quiet":
            cfg["speak"] = False
        elif action is None:
            action = a.lower()
        i += 1
    return action, countdown


def main(argv):
    if _IMPORT_ERROR is not None:
        print("Missing libraries (%s). Install them with:\n\n"
              "    python3 -m pip install --user --upgrade pip\n"
              "    python3 -m pip install --user mss pynput\n" % _IMPORT_ERROR)
        sys.exit(1)
    cfg = load_config()
    action, countdown = parse_args(argv, cfg)
    missing = missing_permissions()
    if missing:
        say(cfg, "The macro needs permission for: %s. Open System Settings, Privacy and Security, "
                 "turn on the app you started this from, usually Terminal, under each of those, "
                 "then quit and reopen it." % ", ".join(missing))
        sys.exit(1)
    macro = Macro(cfg)

    if action == "run":
        macro.run(countdown=countdown)
        return
    if action == "appraise":
        macro.appraise(countdown=countdown)
        return
    if action == "test":
        macro.test()
        return
    if action is not None:
        print("Unknown option %r. Use run, appraise or test." % action)
        return

    say(cfg, "Fisch macro ready.")
    while True:
        cfg = macro.cfg
        print("\n========== FISCH MACRO ==========")
        print("  1  Start fishing")
        print("  2  Start fishing until a goal (for masteries)")
        print("  3  Test detection (no clicking)")
        print("  4  Voice: %s" % ("ON" if cfg["speak"] else "OFF"))
        print("  5  Shaking: %s" % cfg["shake_mode"])
        print("  q  Quit")
        try:
            choice = input("Type a number and press Return: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            choice = "q"
        if choice == "1":
            cfg["goal"] = 0
            macro.run()
        elif choice == "2":
            try:
                cfg["goal"] = int(input("How many catches? ").strip())
                cfg["rod_name"] = input("Rod name for the log (optional): ").strip()
            except (ValueError, EOFError):
                print("Please type a number.")
                continue
            macro.run()
        elif choice == "3":
            macro.test()
        elif choice == "4":
            cfg["speak"] = not cfg["speak"]
            save_config(cfg)
            say(cfg, "Voice on.")
        elif choice == "5":
            cfg["shake_mode"] = "off" if cfg["shake_mode"] == "auto" else "auto"
            save_config(cfg)
            say(cfg, "Shaking is now %s." % cfg["shake_mode"])
        elif choice == "q":
            macro.hold(False)
            say(cfg, "Goodbye.")
            time.sleep(1)
            return
        else:
            print("Please type 1, 2, 3, 4, 5 or q.")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except KeyboardInterrupt:
        print("\nStopped.")
