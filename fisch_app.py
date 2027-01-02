#!/usr/bin/env python3
"""
Fisch Macro as an app: a small panel beside the game with Start, Pause and Stop, and a window
with the quest list, the log and the settings.

  Option + 1   start          (all three can be changed under Settings)
  Option + 2   pause / resume
  Option + 3   stop

The panel never takes the keyboard away from Roblox and never sits on top of the game, because
the macro reads the screen. While the bigger window is in front, the macro waits by itself.
"""
import collections
import csv
import ctypes
import fcntl
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import zipfile

import AppKit as A
import Foundation as F
import objc
import Quartz

import fisch_macro as fm
import fisch_travel as ft
import fisch_update as fu

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "app_settings.json")
APP_LOG = os.path.join(HERE, "app_log.txt")
QUESTS = os.path.join(HERE, "fisch_quests.json")
LIMITED = {"Lemonade Serenade"}                     # rods whose quests don't count toward the 98
DONE = os.path.join(HERE, "quests_done.json")
SERVER = os.path.join(HERE, "private_server.txt")
LAST_RUN = os.path.join(HERE, "last_run.json")
SETUPS = os.path.join(HERE, "setups.json")          # {"setups": [...], "spots": [...]}
LINEUP = os.path.join(HERE, "lineup.json")
DAYS = os.path.join(HERE, "days.json")              # what happened each day, for the Stats page
TRIPS = os.path.join(HERE, "trips.json")            # how the trips to each spot went
RODS = fm.RODS_PATH                                 # what you set for a rod yourself
SKIES = [("", "Any"), ("night", "Night"), ("day", "Day"), ("aurora", "Aurora")]
FISH = os.path.join(HERE, "fisch_fish.json")
CATCHES = os.path.join(HERE, "catch_log.csv")
REELS = os.path.join(HERE, "reels.jsonl")           # every look at some rods' reels; see reels_zip()
REEL_PICS = os.path.join(HERE, "reel_pictures")
REELS_GUIDE = """Recorded reels from the Fisch macro (Duskwire and Requiem).

reels.csv: one row per reel. looks.csv: one row per look at the screen. mouse.csv: one row per press or release.
"reel" is the same number in all three. Times are seconds since the reel began, all from one clock.
Places (fish, bar) are parts of the track: 0 is its left end, 1 its right end. Bar width = bar_right - bar_left.
Empty means it wasn't seen in that look. "dim" is the bar while the fish is outside it.
Values are as they were seen, before the macro guesses anything. Exception: progress.
raw_left, raw_right, raw_score: Duskwire's bar edges as found, before the known width is used to correct one of them,
and how clearly the bar stood out. fish_marks: how many things looked like the fish (it needs exactly 1). bar_left and bar_right are after that correction.
decided_s: when it was done deciding and any click had been sent (the end, not the beginning). accel, delay, bar_speed, fish_speed: what it believed at that
moment, in track widths and seconds (delay is one of 0.05, 0.085 and 0.12, whichever fits best).
held_at_start: the button when the reel began. With mouse.csv that gives the button at every moment.
learned_before: the push it had learned from earlier reels with this rod (track widths per second squared); empty
means it began with the usual 1.6. The delay always begins at 0.085.
pictures: one random look per reel out of ALL its looks (rows in looks.csv), also those without a fish or bar and the
few after the reel has gone; and up to three odd ones (no fish, no bar, or a bar of another width). For error rates use
only kind "random". Every reel counts the same there, however long it was. picture_look counts that reel's rows from 0.
The known width is used from the look after the third one with a bar; row_offset is fixed soon after that.
Not recorded: enchants and mastery. The person sending this should say which ones were on.
button_down: the state just after that picture was read, not when it was taken. wants_button_down: what the macro decided after it.
planned_switch_s: when it planned to press or release before the next look (the real time is in mouse.csv).

Mind these:
- The game never says whether a catch was perfect. "looks_with_fish_inside" = 1 only means the fish was inside at every
  look. Between two looks it can slip out unseen, and a misread look can count as a slip.
- game_text is the game's own line about the fish. Duskwire's Chaotic fish are far more common after a perfect
  catch (30% normally, 97% after a perfect one, says the wiki), so its share gives a second estimate.
- The time a click needs to reach the game isn't recorded. It shows as the delay between mouse.csv and the bar turning.
"""
MODES = [("quests", "Quests"), ("money", "Money"), ("fish", "Fish"), ("items", "Items"), ("buffs", "Buffs"), ("angler", "Angler"),
         ("lineup", "Line-up")]
DOES = [("quests", "Quests"), ("money", "Make money"), ("fish", "Just fish"), ("items", "Ollie's items"), ("buffs", "Lullaby buffs"),
        ("angler", "Angler quests")]
UNTIL = [("", "it's finished, or I stop it"), ("fish", "this many fish"), ("minutes", "this many minutes"),
         ("quests", "this many quests"), ("money", "this many C$ earned")]
CAMERA = [("steep", "Steeply down"), ("down", "Down at the water"), ("flat", "Slightly down"),
          ("level", "Straight ahead"), ("own", "Leave it as it is")]
ANGLER_EVERY = [(0, "Never"), (2, "Every 2 minutes"), (5, "Every 5 minutes"), (10, "Every 10 minutes"), (20, "Every 20 minutes")]
LEFT = 6.0                                          # seconds between leaving the game and joining it again
BUFFS = os.path.join(HERE, "buffs.json")
RUN = [sys.executable, "-u", os.path.join(HERE, "fisch_night.py"), "run"]
WHERE = [sys.executable, "-u", os.path.join(HERE, "fisch_night.py"), "here"]
TRACE = [sys.executable, "-u", os.path.join(HERE, "fisch_night.py"), "trace"]

ACTIONS = [("start", "Start"), ("pause", "Pause / resume"), ("stop", "Stop")]
DEFAULTS = {
    "hotkeys": {"start": [18, "option"], "pause": [19, "option"], "stop": [20, "option"]},
    "speak": True, "on_top": True, "boosts": True, "reopen": True, "stay": False, "enchant": True, "camera": "down", "saturday": True, "yell": False,
    "mode": "quests", "setup": "", "angler_every": 2,
    "sell": False, "sell_every": 100, "keep_over": 100000, "keep": "relic",
    "mastery_before": 58, "mastery_goal": 98,       # quests finished before this program kept a list
}
KEY_NAMES = {
    0: "A", 1: "S", 2: "D", 3: "F", 4: "H", 5: "G", 6: "Z", 7: "X", 8: "C", 9: "V", 11: "B", 12: "Q",
    13: "W", 14: "E", 15: "R", 16: "Y", 17: "T", 18: "1", 19: "2", 20: "3", 21: "4", 22: "6", 23: "5",
    24: "=", 25: "9", 26: "7", 27: "-", 28: "8", 29: "0", 30: "]", 31: "O", 32: "U", 33: "[", 34: "I",
    35: "P", 37: "L", 38: "J", 39: "'", 40: "K", 41: ";", 42: "\\", 43: ",", 44: "/", 45: "N", 46: "M",
    47: ".", 49: "Space", 50: "`", 122: "F1", 120: "F2", 99: "F3", 118: "F4", 96: "F5", 97: "F6",
    98: "F7", 100: "F8", 101: "F9", 109: "F10", 103: "F11", 111: "F12"}
F_KEYS = {c for c, n in KEY_NAMES.items() if re.fullmatch(r"F\d+", n)}
TAKEN = {97: "F6", 100: "F8", 109: "F10"}           # the macro listens to these itself
MODS = [("control", "\u2303", A.NSEventModifierFlagControl, 0x1000),
        ("option", "\u2325", A.NSEventModifierFlagOption, 0x0800),
        ("shift", "\u21e7", A.NSEventModifierFlagShift, 0x0200),
        ("command", "\u2318", A.NSEventModifierFlagCommand, 0x0100)]


def key_text(combo):
    code, mods = combo
    return "".join(s for n, s, _, _ in MODS if n in mods.split("+")) + KEY_NAMES.get(code, "key %d" % code)


def read_json(path, otherwise):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return otherwise


def write_json(path, data):
    """Through a second file, so a crash can't leave half a file."""
    with open(path + ".new", "w") as f:
        json.dump(data, f, indent=1)
    os.replace(path + ".new", path)


def hours(seconds):
    m = max(0, int(seconds // 60))
    return "%d h %02d min" % (m // 60, m % 60) if m >= 60 else "%d min" % m


def server_url(text):
    """The address that makes the Roblox app join a private server, from the link Roblox gives
    you to share. None if the text holds no such link."""
    m = re.search(r"roblox\.com/share(?:-links)?/?\?([^\s#]+)", text or "")
    if m:
        code = re.search(r"(?:^|&)code=([0-9A-Za-z_-]+)", m.group(1))
        if code and re.search(r"(?:^|&)type=Server", m.group(1)):
            return "roblox://navigation/share_links?code=%s&type=Server" % code.group(1)
    m = re.search(r"roblox\.com/(?:[a-z-]+/)?games/(\d+)[^\s]*?[?&]privateServerLinkCode=([0-9A-Za-z_-]+)", text or "")
    return "roblox://placeId=%s&linkCode=%s" % m.groups() if m else None


def saved_server():
    try:
        with open(SERVER) as f:
            return f.read()
    except OSError:
        return ""


def save_server(text):
    with open(os.open(SERVER, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text.strip() + "\n")
    os.chmod(SERVER, 0o600)                         # anyone with the link can join: only you may read it


WAYS = [""] + sorted(ft.ITEMS) + sorted(ft.WHISTLE)      # as in the list on the Routes page; "": it decides


# --------------------------------------------------------------------------- what the runner says

class Status(object):
    """What the runner is doing, read from the lines it prints."""
    def __init__(self):
        self.rod = self.quest = ""
        self.have = self.need = 0
        self.caught = self.lost = 0
        self.items = ""                             # Ollie Otter's: "5 of 6"
        self.angler = 0                             # quests handed in to him while farming those
        self.sky = ""
        self.doing = ""                             # what it is busy with, or waits for
        self.before_wait = ""                       # what it goes back to after waiting
        self.paused = False
        self.ready = False                          # it listens to Pause from here on
        self.rejoin = False                         # it asks for the game to be opened anew
        self.tally = ""                             # without a quest: fish, time and C$ so far
        self.mastery = None                         # finished mastery quests, as the game counts them
        self.way_back = ""                          # with "Fish where I stand": the spot it can get back to

    def line(self, text):
        s = re.sub(r"^(\d{4}-\d\d-\d\d )?(\d\d:\d\d:\d\d )?\s*(>> )?", "", text.rstrip())
        m = re.match(r"== (.+?): (.+)", s)
        if m:
            self.rod, self.quest = m.groups()
            self.have = self.need = 0
            self.tally = ""
            self.doing = "Getting this quest ready"
            return
        m = re.match(r"(?:at )?(\d+)/(\d+)(?:\.| after)", s)
        if m:
            self.have, self.need = int(m.group(1)), int(m.group(2))
        elif s.startswith("CAUGHT:"):
            self.caught += 1
            self.doing = "Fishing"
        elif s.startswith("LOST:"):
            self.lost += 1
            self.doing = "Fishing"
        elif s.startswith("sky: "):
            self.sky = s[5:]
        elif s == "Ready.":
            self.ready = True
        elif s == "Rejoin needed.":
            self.rejoin = True
            self.doing = "Opening the game again"
        elif s == "Paused.":
            self.paused = True
        elif s == "Resumed.":
            self.paused = False
        elif s.startswith("FINISHED"):
            self.have = self.need
            self.doing = "Quest finished"
        elif s.startswith(("Roblox isn't in front", "waiting until Roblox")) or re.match(r"waiting: .* in front", s):
            if not self.doing.startswith("Waiting"):
                self.before_wait = self.doing
            self.doing = "Waiting for Roblox to be in front"
        elif s.startswith("going on"):
            if self.doing.startswith("Waiting"):
                self.doing = self.before_wait or "Going to the water"
        elif s.startswith(("Fishing.", "Roblox is back", "bite after")):
            self.doing = "Fishing"
        elif s.startswith("putting back in the hotbar"):
            self.doing = "Setting up the hotbar"
        elif s.startswith("the hotbar is ready"):
            self.doing = "Going to the water"
        elif s.startswith("mastery quests: "):
            self.mastery = int(re.findall(r"\d+", s)[0])
        elif s.startswith("item: "):
            self.items = " of ".join(re.findall(r"items (\d+) of (\d+)", s)[-1])
        elif s.startswith("over to the Angler"):
            self.doing = "Visiting the Angler"
        elif s.startswith("the Angler took it: "):
            self.angler = int(re.findall(r"\d+", s)[0])
        elif s.startswith("tally: "):
            self.tally = s[7:]
        elif s.startswith(("sold: ", "not sold: ")):
            self.doing = s[:1].upper() + s[1:90]
        elif s.startswith("rod test: "):
            self.doing = s[10:]
        elif s.startswith("test trip: "):
            self.doing = "Test trip" + s[9:]
        elif s.startswith("going to "):
            self.doing = "Going to " + s[9:].split(":")[0]
        elif s.startswith("the way to ") and "keeps failing" in s:
            self.doing = s[:1].upper() + s[1:]
        elif s.startswith("way back known: "):
            self.way_back = s[16:]
        elif s.startswith(("you stand at ", "couldn't get back to ")) or "so I stay put" in s:
            self.way_back = ""
        elif s.startswith("topping up the boosts"):
            self.doing = "Buying boosts at Merlin"
        elif s.startswith("the game disconnected"):
            self.doing = "Reconnecting"
        elif s.startswith(("Error", "Missing permission", "couldn't", "can't")):
            self.doing = s[:90]


class Record(object):
    """What happened from Start to Stop, for the Last run tab."""
    def __init__(self):
        self.d = {"began": time.time(), "ended": 0.0, "caught": 0, "lost": 0, "rewards": 0, "quests": [],
                  "buffs": [], "enchants": [], "earned": 0, "reconnects": 0, "reopened": 0, "problems": []}
        self.told = {}                              # see keep_day()

    def line(self, text, status):
        s, d = re.sub(r"^(\d\d:\d\d:\d\d )?\s*(>> )?", "", text.rstrip()), self.d
        d["caught"], d["lost"] = status.caught, status.lost
        what = "%s: %s" % (status.rod, status.quest)
        m = re.search(r"Rewards claimed: (\d+)", s)
        if m:
            d["rewards"] += int(m.group(1))
        if (s.startswith("FINISHED") or (m and int(m.group(1)))) and what not in d["quests"]:
            d["quests"].append(what)
            return True
        m = re.match(r"boosts bought: (.+)", s)
        if m and m.group(1) != "none":
            d["buffs"] += m.group(1).split(", ")
        elif s.startswith("sold: "):
            d["earned"] = d.get("earned", 0) + int(re.sub(r"\D", "", s.split("C$")[0]) or 0)
        elif s.startswith("enchanted: "):
            d["enchants"].append("%s: %s" % (status.rod, s[11:].split(" (")[0]))
        elif s.startswith("the game disconnected"):
            d["reconnects"] += 1
        elif s.startswith(("Error", "couldn't")) or "skipping it" in s or "keeps failing" in s:
            here = "" if s.startswith(("Error", "couldn't buy", "couldn't reconnect")) or not status.rod else what + " - "
            if here + s not in d["problems"]:
                d["problems"] = d["problems"][-11:] + [here + s]
        return False


def short_run(d):
    return "Last run: %d quest%s, %d fish" % (len(d["quests"]), "" if len(d["quests"]) == 1 else "s", d["caught"])


def long_run(d):
    if not d:
        return "Nothing yet. After each run, this page shows what it did."
    day = lambda t: time.strftime("%b %d, %I:%M %p", time.localtime(t)).replace(" 0", " ")
    out = ["%s to %s (%s)" % (day(d["began"]), day(d["ended"]), hours(d["ended"] - d["began"])), "",
           "Quests finished: %d" % len(d["quests"])] + ["   " + q for q in d["quests"]]
    out += ["Rewards claimed: %d" % d["rewards"], "Fish: %d caught, %d lost" % (d["caught"], d["lost"]),
            "Merlin buffs bought: %s" % (", ".join(d["buffs"]) or "none"),
            "Enchanted: %s" % (", ".join(d.get("enchants", [])[-6:]) or "nothing"),
            "Earned by selling: %s C$" % format(d.get("earned", 0), ","),
            "Disconnects: %d" % d["reconnects"], "Game opened again: %d" % d["reopened"], ""]
    return "\n".join(out + (["Needs a look:"] + ["   " + p for p in d["problems"]] if d["problems"] else ["No problems."]))


def keep_day(record, status, path=DAYS, now=None):
    """Add what is new in this run to today's page of the diary. `record` remembers what it has handed over."""
    d, told = record.d, record.told
    new = {k: d[k][told.get(k, 0):] if len(d[k]) >= told.get(k, 0) else d[k][-1:] for k in ("quests", "enchants")}
    said = told.setdefault("said", [])
    new["problems"] = [p for p in d["problems"] if p not in said]
    earned = d.get("earned", 0) - told.get("earned", 0)
    what, count = "%s: %s" % (status.rod, status.quest), (status.have, status.need)
    moved = status.need > 1 and status.have and count != told.get(what)
    mastery = status.mastery if status.mastery != told.get("mastery") else None
    if not (any(new.values()) or earned or moved or mastery):
        return False
    days = read_json(path, {})
    days = days if isinstance(days, dict) else {}
    page = days.setdefault(time.strftime("%Y-%m-%d", time.localtime(now)), {})
    for k, v in new.items():
        page[k] = (page.get(k, []) + [x for x in v if x not in page.get(k, [])])[-20:]
    page["earned"] = page.get("earned", 0) + earned
    if moved:
        old = page.setdefault("counts", {}).get(what)
        page["counts"][what] = [old[0] if old else status.have, max(status.have, old[1] if old else 0), status.need]
    if mastery:
        old = page.get("mastery")
        page["mastery"] = [old[0] if old else mastery, mastery]
    write_json(path, {k: days[k] for k in sorted(days)[-60:]})
    told["said"] = said[-50:] + new["problems"]
    told.update({"quests": len(d["quests"]), "enchants": len(d["enchants"]), "earned": d.get("earned", 0), what: count,
                 "mastery": status.mastery})
    return True


def days_text(diary, fish, most=7, now=None):
    """The last days, newest first. `fish`: {day: [caught, lost, perfect]}"""
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    out = []
    for day in sorted(set(diary) | set(fish), reverse=True)[:most]:
        p, (got, lost, whole) = diary.get(day, {}), fish.get(day, (0, 0, 0))
        when = time.strftime("%A, %b %d", time.strptime(day, "%Y-%m-%d")).replace(" 0", " ")
        out.append(("Today, " if day == today else "") + when)
        out.append("   Fish: %s caught, %s lost%s" % (format(got, ","), format(lost, ","),
                                                      ", %d%% perfect" % round(100.0 * whole / got) if got else ""))
        if p.get("mastery"):
            a, b = p["mastery"][:2]
            out.append("   Mastery quests: %d of 98%s" % (b, " (%d new)" % (b - a) if b > a else ""))
        out += ["   Finished: " + q for q in p.get("quests", [])]
        out += ["   %s: %s to %s of %s" % ((q,) + tuple(format(v, ",") for v in c)) for q, c in p.get("counts", {}).items()
                if q not in p.get("quests", []) and c[1] > c[0]]
        if p.get("earned"):
            out.append("   Sold for %s C$" % format(p["earned"], ","))
        out += ["   Enchanted: " + e for e in p.get("enchants", [])]
        out += ["   Needs a look: " + x for x in p.get("problems", [])[-6:]]
        out.append("")
    return "\n".join(out)


def catch_stats(path=CATCHES, now=None):
    """The Stats page, from the list of all catches the macro keeps: for each rod how many fish,
    how many got away, how many were (about) perfect, and how many it catches in an hour."""
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    rods, days = {}, {"today": [0, 0], "all": [0, 0], "each": {}}
    was = None
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.DictReader(f):
                try:
                    at = time.mktime(time.strptime(row["time"], "%Y-%m-%d %H:%M:%S"))
                    inside = float(row["fish_inside_bar_pct"])
                except (KeyError, TypeError, ValueError):
                    continue
                d = rods.setdefault(row["rod"] or "Unknown rod", [0, 0, 0, 0.0, 0])
                good = row["result"] == "caught"
                d[0 if good else 1] += 1
                d[2] += good and inside >= 99.5
                e = days["each"].setdefault(row["time"][:10], [0, 0, 0])
                e[0 if good else 1] += 1
                e[2] += good and inside >= 99.5
                if was and was[1] == row["rod"] and 0 < at - was[0] < 180:      # not the time in between
                    d[3] += at - was[0]
                    d[4] += good
                was = (at, row["rod"])
                for k in ("today", "all") if row["time"].startswith(today) else ("all",):
                    days[k][0 if good else 1] += 1
    except OSError:
        pass
    return rods, days


def reels_zip(out, paths=(REELS + ".old", REELS), most=400):
    """Pack the newest recorded reels as plain tables, for someone else to look at. Returns how many."""
    reels = collections.deque(maxlen=most)
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for row in f:
                    try:
                        r = json.loads(row)
                        r["looks"][0], r["mouse"], r["rod"]
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue                    # cut off, or not a reel
                    reels.append(r)
        except OSError:
            pass
    if not reels:
        return 0
    tables = [io.StringIO() for _ in range(3)]
    each, looks, mouse = [csv.writer(t) for t in tables]
    each.writerow(["reel", "time", "rod", "result", "seconds", "looks_with_fish_inside", "game_text", "track_px",
                   "learned_accel_hold", "learned_accel_release", "time_of_day", "weather", "event", "version",
                   "held_at_start", "row_offset", "known_bar_width", "horizon", "learned_before"])
    looks.writerow(["reel", "look_start_s", "picture_taken_s", "picture_read_s", "fish", "bar_left", "bar_right",
                    "dim_bar_left", "dim_bar_right", "progress", "button_down", "wants_button_down", "planned_switch_s",
                    "raw_left", "raw_right", "raw_score", "fish_marks", "decided_s", "accel", "delay", "bar_speed", "fish_speed"])
    shots, pics = [["reel", "picture_look", "file", "kind", "is_odd"]], []
    mouse.writerow(["reel", "sent_s", "done_s", "button_down"])
    for n, r in enumerate(reels, 1):
        each.writerow([n, r.get("time"), r["rod"], r.get("result"), r.get("seconds"), r.get("inside"), r.get("line"),
                       r.get("track")] + list(r.get("accel") or ["", ""]) + list(r.get("sky") or ["", "", ""])
                      + [r.get(k) for k in ("version", "held_at_start", "row", "bar_known", "horizon", "learned")])
        looks.writerows([n] + (list(v) + [None] * 21)[:21] for v in r["looks"])
        for look, name, odd in r.get("pictures") or []:
            if re.match(r"(random|odd)_\d{8}_\d{6}_\d+\.png$", str(name)) and os.path.exists(os.path.join(REEL_PICS, name)):
                shots.append([n, look, name, name.split("_")[0], odd])
                pics.append(name)
        mouse.writerows([n] + list(v) for v in r["mouse"])
    with zipfile.ZipFile(out + ".new", "w", zipfile.ZIP_DEFLATED) as z:
        for name, t in zip(("reels.csv", "looks.csv", "mouse.csv"), tables):
            z.writestr(name, t.getvalue())
        z.writestr("pictures.csv", "\r\n".join(",".join(str(v) for v in row) for row in shots) + "\r\n")
        for name in pics:
            z.write(os.path.join(REEL_PICS, name), "pictures/" + name)
        z.writestr("READ_ME.txt", REELS_GUIDE)
    os.replace(out + ".new", out)
    return len(reels)


def recent_landing(path=CATCHES, most=100):
    """{rod: (caught, of how many)} for the last hundred fish of each rod."""
    last = {}
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.DictReader(f):
                if row.get("rod") and row.get("result") in ("caught", "lost"):
                    last.setdefault(row["rod"], collections.deque(maxlen=most)).append(row["result"] == "caught")
    except OSError:
        pass
    return {rod: (sum(got), len(got)) for rod, got in last.items()}


def stats_text(rods, days):
    if not rods:
        return "Nothing yet. This page fills up as the macro fishes."
    out = ["Today: %s caught, %s lost" % tuple(format(v, ",") for v in days["today"]),
           "All time: %s caught, %s lost" % tuple(format(v, ",") for v in days["all"]), "",
           "%-28s %7s %7s %8s %9s" % ("Rod", "Caught", "Landed", "Perfect", "Per hour")]
    for rod, (got, lost, whole, secs, n) in sorted(rods.items(), key=lambda kv: -kv[1][0]):
        out.append("%-28s %7s %6d%% %7d%% %9s" % (rod[:28], format(got, ","), round(100.0 * got / max(1, got + lost)),
                                                 round(100.0 * whole / max(1, got)),
                                                 int(n * 3600 / secs) if secs > 600 else "-"))
    return "\n".join(out + ["", "Landed: how many of the hooked fish it got.",
                            "Perfect: the fish never left the bar, as far as the macro saw."])


def find_fish(rows, words):
    """The fish that have all these words somewhere: "night squid", "moosewood legendary"."""
    words = words.lower().split()
    return [r for r in rows if all(w in r[-1] for w in words)] if words else list(rows)


class Rows(F.NSObject):
    """What a plain table shows: lists of texts, one per row."""
    def init(self):
        self = objc.super(Rows, self).init()
        self.rows, self.names = [], []
        self.back = {}
        return self

    def numberOfRowsInTableView_(self, _):
        return len(self.rows)

    def tableView_objectValueForTableColumn_row_(self, _, col, i):
        v = self.rows[i][self.names.index(col.identifier())]
        return format(v, ",") if isinstance(v, int) else v

    def tableView_shouldEditTableColumn_row_(self, _, __, ___):
        return False

    def tableView_didClickTableColumn_(self, t, col):
        """Sort by this column; once more turns it around."""
        i = self.names.index(col.identifier())
        if not self.sorts:
            return
        self.back[i] = not self.back.get(i, isinstance(self.rows[0][i], int) if self.rows else False) if i in self.back \
            else isinstance(self.rows[0][i], int) if self.rows else False
        self.rows.sort(key=lambda r: r[i] if isinstance(r[i], int) else (r[i] == "", r[i].lower()), reverse=self.back[i])
        t.reloadData()
    sorts = False


def table(columns, x, y, w, h, sorts=False):
    """(scroll view, table, its Rows) for [(title, width), ...]."""
    box = A.NSScrollView.alloc().initWithFrame_(A.NSMakeRect(x, y, w, h))
    t, rows = A.NSTableView.alloc().initWithFrame_(box.bounds()), Rows.alloc().init()
    rows.sorts = sorts
    for title, width in columns:
        col = A.NSTableColumn.alloc().initWithIdentifier_(title)
        col.setTitle_(title)
        col.setWidth_(width)
        col.setEditable_(False)
        t.addTableColumn_(col)
        rows.names.append(title)
    t.setUsesAlternatingRowBackgroundColors_(True)
    t.setRowHeight_(20)
    t.setDataSource_(rows)
    t.setDelegate_(rows)
    box.setDocumentView_(t)
    box.setHasVerticalScroller_(True)
    return box, t, rows


def field(text, x, y, w, name, hint=""):
    f = A.NSTextField.alloc().initWithFrame_(A.NSMakeRect(x, y, w, 24))
    f.setStringValue_(text)
    f.setPlaceholderString_(hint)
    f.setAccessibilityLabel_(name)
    return f


def combo(items, x, y, w, name, hint=""):
    """A text field with suggestions."""
    c = A.NSComboBox.alloc().initWithFrame_(A.NSMakeRect(x, y, w, 26))
    c.addItemsWithObjectValues_(items)
    c.setCompletes_(True)
    c.setPlaceholderString_(hint)
    c.setAccessibilityLabel_(name)
    return c


def popup(items, x, y, w, name):
    b = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(A.NSMakeRect(x, y, w, 26), False)
    b.addItemsWithTitles_(items)
    b.setAccessibilityLabel_(name)
    return b


def number(text):
    """1000, "2,500", "50k" or "1.5m" as a whole number. 0 if it is none."""
    m = re.fullmatch(r"\s*([\d,.]*\d)\s*([kmb]?)\s*", str(text).lower())
    if not m:
        return 0
    n, unit = m.groups()
    if unit:
        return int(float(n.replace(",", "") if n.count(".") < 2 else 0) * {"k": 1e3, "m": 1e6, "b": 1e9}[unit])
    return int(float(n)) if re.fullmatch(r"\d+\.\d{1,2}", n) else int(re.sub(r"[,.]", "", n))


def short(n):
    """1234567 as 1.2M"""
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= size:
            return "%.3g%s" % (n / size, unit)
    return str(n)


class Runner(object):
    """Starts, pauses and stops the quest runner, without ever making the window wait."""
    def __init__(self, command=None):
        self.command = command or RUN
        self.child, self.lines, self.stopping = None, collections.deque(), 0.0
        self.paused, self.extra = False, {}         # extra: for the Saturday hour

    def running(self):
        return self.child is not None and self.child.poll() is None

    def start(self, rejoined=False, command=None):
        if self.running():
            return False
        env = dict(os.environ)
        env.pop("FISCH_REJOINED", None)
        env.pop("FISCH_MODE", None)
        env.update(self.extra)
        if rejoined:                                # it first waits until the game has loaded
            env["FISCH_REJOINED"] = "1"
        for sig in (signal.SIGUSR1, signal.SIGUSR2):
            signal.signal(sig, signal.SIG_IGN)      # passed on: a pause too early mustn't end it
        # its own process group: a Ctrl-C in the terminal must reach it only once
        self.child = subprocess.Popen(command or self.command, cwd=HERE, env=env, start_new_session=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.stopping, self.paused = 0.0, False
        threading.Thread(target=self._read, args=(self.child.stdout,), daemon=True).start()
        return True

    def _read(self, pipe):
        with open(APP_LOG, "a") as log:
            for raw in pipe:
                text = raw.decode("utf-8", "replace").rstrip("\n")
                self.lines.append(text)
                log.write(text + "\n")
                log.flush()

    def pause(self, on):
        if self.running() and not self.stopping:
            self.child.send_signal(signal.SIGUSR1 if on else signal.SIGUSR2)
            self.paused = on

    def stop(self):
        if self.running() and not self.stopping:
            self.child.send_signal(signal.SIGINT)   # it lets go of all keys, then ends
            self.stopping = time.time()

    def tick(self):
        """If it didn't end by itself within 8 seconds, end it and let go of the keys."""
        if self.stopping and self.running() and time.time() - self.stopping > 8:
            self.child.kill()
            self.child.wait()
            for code in (13, 0, 1, 2, 49):          # w a s d space
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateKeyboardEvent(None, code, False))
            if Quartz.CGEventSourceButtonState(Quartz.kCGEventSourceStateCombinedSessionState, 0):
                spot = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(
                    None, Quartz.kCGEventLeftMouseUp, spot, 0))
        if not self.running():
            self.stopping = 0.0


# --------------------------------------------------------------------------- hotkeys

class _Id(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


class _Type(ctypes.Structure):
    _fields_ = [("cls", ctypes.c_uint32), ("kind", ctypes.c_uint32)]


class Hotkeys(object):
    """System-wide hotkeys the way Mac apps make them. They need no permission, and the key
    press goes only to this app, so Option+1 doesn't also reach the hotbar in the game."""
    def __init__(self, pressed):
        self.pressed, self.refs = pressed, {}
        c = self.c = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        P = ctypes.c_void_p
        c.GetApplicationEventTarget.restype = P
        c.GetEventParameter.argtypes = [P, ctypes.c_uint32, ctypes.c_uint32, P, ctypes.c_ulong, P, P]
        c.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _Id, P, ctypes.c_uint32, P]
        c.UnregisterEventHotKey.argtypes = [P]
        proto = ctypes.CFUNCTYPE(ctypes.c_int32, P, P, P)
        c.InstallEventHandler.argtypes = [P, proto, ctypes.c_ulong, P, P, P]
        self.handler = proto(self._fire)            # keep it, or it is thrown away
        kind = _Type(0x6B657962, 5)                 # 'keyb', hot key pressed
        c.InstallEventHandler(c.GetApplicationEventTarget(), self.handler, 1, ctypes.byref(kind), None, None)

    def _fire(self, _, event, __):
        which = _Id()
        self.c.GetEventParameter(event, 0x2D2D2D2D, 0x686B6964, None, ctypes.sizeof(which), None, ctypes.byref(which))
        if 1 <= which.id <= len(ACTIONS):
            self.pressed(ACTIONS[which.id - 1][0])
        return 0

    def set(self, combos):
        """Returns the actions whose keys another app already has."""
        self.clear()
        bad = []
        for i, (name, _) in enumerate(ACTIONS, 1):
            code, mods = combos[name]
            mask = sum(m for n, _, _, m in MODS if n in mods.split("+"))
            ref = ctypes.c_void_p()
            if self.c.RegisterEventHotKey(code, mask, _Id(0x46697363, i), self.c.GetApplicationEventTarget(),
                                          0, ctypes.byref(ref)):
                bad.append(name)
            else:
                self.refs[name] = ref
        return bad

    def clear(self):
        for ref in self.refs.values():
            self.c.UnregisterEventHotKey(ref)
        self.refs = {}


# --------------------------------------------------------------------------- small view helpers

def color(r, g, b, a=1.0):
    return A.NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255.0, g / 255.0, b / 255.0, a)


GREEN, AMBER, GREY, RED = color(74, 201, 126), color(240, 180, 70), color(140, 146, 156), color(235, 95, 90)


def label(text, x, y, w, h, size=12, bold=False, tint=None, wrap=False):
    f = A.NSTextField.labelWithString_(text)
    f.setFrame_(A.NSMakeRect(x, y, w, h))
    f.setFont_(A.NSFont.boldSystemFontOfSize_(size) if bold else A.NSFont.systemFontOfSize_(size))
    f.setTextColor_(tint or A.NSColor.labelColor())
    f.setLineBreakMode_(A.NSLineBreakByWordWrapping if wrap else A.NSLineBreakByTruncatingTail)
    if wrap:
        f.cell().setWraps_(True)
    return f


def button(text, x, y, w, h, target, action):
    b = A.NSButton.buttonWithTitle_target_action_(text, target, action)
    b.setBezelStyle_(A.NSBezelStyleRegularSquare if h > 26 else A.NSBezelStyleRounded)
    b.setFrame_(A.NSMakeRect(x, y, w, h))
    return b


NIGHT, CARD, EDGE = color(12, 16, 28), color(24, 31, 50), color(46, 58, 88)
PICKED = color(52, 98, 190)
SOFT, BLUE, MINT = color(150, 162, 190), color(110, 160, 255), color(126, 231, 160)


def rounded(rect, radius, fill, edge=None):
    path = A.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)
    fill.set()
    path.fill()
    if edge:
        edge.set()
        path.stroke()


class Card(A.NSView):
    """A plain rounded box behind some text."""
    def drawRect_(self, _):
        rounded(F.NSInsetRect(self.bounds(), 0.5, 0.5), 11, CARD, EDGE)


class Bar(A.NSView):
    """A thin progress bar, 0 to 1. It is only drawn again when the value changes."""
    value, tint = 0.0, MINT

    def doubleValue(self):
        return self.value

    def setDoubleValue_(self, value):
        self.value = value
        self.setNeedsDisplay_(True)

    def drawRect_(self, _):
        b = self.bounds()
        rounded(b, b.size.height / 2, EDGE)
        if self.value > 0:
            w = max(b.size.height, b.size.width * min(1.0, self.value))
            rounded(A.NSMakeRect(0, 0, w, b.size.height), b.size.height / 2, self.tint)

    def isAccessibilityElement(self):
        return True

    def accessibilityRole(self):
        return A.NSAccessibilityProgressIndicatorRole

    def accessibilityValue(self):
        return "%d percent" % round(100 * self.value)


class Face(A.NSButton):
    """A button that draws itself: "play", "pause" and "stop" are round, "pill" shows its title."""
    look, tint, size = "pill", CARD, 12.5

    def acceptsFirstMouse_(self, _):
        return True                                 # the first click counts, also from another app

    @objc.python_method
    def wear(self, look, tint):
        if (look, tint) != (self.look, self.tint):
            self.look, self.tint = look, tint
            self.setNeedsDisplay_(True)

    def drawRect_(self, _):
        b = F.NSInsetRect(self.bounds(), 1, 1)
        w, h = b.size.width, b.size.height
        fade = 1.0 if self.isEnabled() else 0.35
        tint = self.tint.colorWithAlphaComponent_(fade)
        if self.isHighlighted():
            tint = tint.blendedColorWithFraction_ofColor_(0.25, A.NSColor.blackColor())
        if self.look == "pill":
            rounded(b, 10, tint, EDGE.colorWithAlphaComponent_(fade))
            how = {A.NSFontAttributeName: A.NSFont.systemFontOfSize_weight_(self.size, A.NSFontWeightMedium),
                   A.NSForegroundColorAttributeName: A.NSColor.whiteColor().colorWithAlphaComponent_(fade)}
            t = A.NSString.stringWithString_(self.title())
            size = t.sizeWithAttributes_(how)
            t.drawAtPoint_withAttributes_(A.NSMakePoint(1 + (w - size.width) / 2, 1 + (h - size.height) / 2), how)
            return
        rounded(b, h / 2, tint)
        NIGHT.colorWithAlphaComponent_(0.9 * fade).set()
        x, y, u = 1 + w / 2, 1 + h / 2, h / 2                       # the middle, and half the height
        if self.look == "play":
            p = A.NSBezierPath.bezierPath()
            tip = 1 if self.isFlipped() else -1
            p.moveToPoint_((x - 0.26 * u, y - 0.42 * u * tip))
            p.lineToPoint_((x - 0.26 * u, y + 0.42 * u * tip))
            p.lineToPoint_((x + 0.46 * u, y))
            p.closePath()
            p.fill()
        elif self.look == "pause":
            for left in (-0.34, 0.10):
                rounded(A.NSMakeRect(x + left * u, y - 0.38 * u, 0.24 * u, 0.76 * u), 2,
                        NIGHT.colorWithAlphaComponent_(0.9 * fade))
        else:
            rounded(A.NSMakeRect(x - 0.3 * u, y - 0.3 * u, 0.6 * u, 0.6 * u), 2.5,
                    NIGHT.colorWithAlphaComponent_(0.9 * fade))


def face(title, x, y, w, h, target, action, look="pill", tint=CARD):
    b = Face.alloc().initWithFrame_(A.NSMakeRect(x, y, w, h))
    b.setBordered_(False)
    b.setTitle_(title)
    b.setTarget_(target)
    b.setAction_(action)
    b.wear(look, tint)
    return b


def bar(x, y, w, name, tint=MINT):
    p = Bar.alloc().initWithFrame_(A.NSMakeRect(x, y, w, 6))
    p.tint = tint
    p.setAccessibilityLabel_(name)
    return p


def set_text(field, text):
    if field.stringValue() != text:                 # no redraw when nothing changed
        field.setStringValue_(text)


def free_spot(size, screen, game):
    """Top left corner (from the top of the screen) for the panel, off the game's window.
    `screen` and `game` are (x, y, w, h). The side with the most room wins."""
    w, h = size
    sx, sy, sw, sh = screen
    if not game:
        return sx + 8, sy + 60
    gx, gy, gw, gh = game
    left, right = gx - sx, sx + sw - (gx + gw)
    y = min(max(gy, sy + 8), sy + sh - h - 8)
    if left >= w + 8 and left >= right:
        return gx - w - 8, y
    if right >= w + 8:
        return gx + gw + 8, y
    if left >= w:
        return gx - w, y
    return None


def overlaps(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


# --------------------------------------------------------------------------- the app

PW, PH = 206, 542                                   # fits beside the game on a 1440 x 900 screen


class App(F.NSObject):
    def initWithCommand_(self, command):
        self = objc.super(App, self).init()
        self.cfg = json.loads(json.dumps(DEFAULTS))
        saved = read_json(SETTINGS, {})
        self.cfg.update({k: v for k, v in saved.items() if k != "hotkeys"})
        self.cfg["hotkeys"].update(saved.get("hotkeys", {}))
        self.runner, self.status = Runner(command), Status()
        self.log = collections.deque(maxlen=400)
        for text in self.old_log():
            self.status.line(text)
            self.log.append(text)
        self.status.caught = self.status.lost = 0
        self.status.sky = self.status.doing = self.status.items = ""
        self.status.angler = 0
        self.new = self.looking = self.outcome = None   # a newer version, the search for it, what came of it
        self.looked, self.installing = 0.0, False
        self.repo = fu.info()["repo"]
        self.quests, self.recording, self.leaving = [], None, False
        self.checked = self.was_running = 0
        self.record, self.last_run, self.testing = None, read_json(LAST_RUN, None), False
        self.joining = None
        self.recover, self.reopened, self.gone, self.why_ended = None, collections.deque(maxlen=4), 0, ""
        self.message = ""
        self.voice = None
        self.placing, self.filling, self.where_command = None, False, WHERE
        self.tracing, self.trace_command, self.trip, self.trip_command = None, TRACE, "", RUN[:-1] + ["trip"]
        self.fixed, self.rod_names, self.landed = [], [], {}
        self.saved, self.lineup, self.shown_fish = {"setups": [], "spots": []}, [], False
        self.build_panel()
        self.build_window()
        self.load_quests()
        self.load_setups()
        self.hotkeys = None
        self.refresh()
        return self

    @objc.python_method
    def old_log(self):
        try:
            with open(os.path.join(HERE, "night_log.txt"), encoding="utf-8", errors="replace") as f:
                return [t.rstrip("\n") for t in collections.deque(f, 60)]
        except OSError:
            return []

    # --- building
    @objc.python_method
    def build_panel(self):
        style = (A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskUtilityWindow
                 | A.NSWindowStyleMaskNonactivatingPanel)
        p = self.panel = A.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            A.NSMakeRect(8, 300, PW, PH), style, A.NSBackingStoreBuffered, False)
        p.setTitle_("Fisch Macro")
        p.setAppearance_(A.NSAppearance.appearanceNamed_(A.NSAppearanceNameDarkAqua))
        p.setBecomesKeyOnlyIfNeeded_(True)          # clicking it leaves the keyboard with Roblox
        p.setHidesOnDeactivate_(False)
        p.setReleasedWhenClosed_(False)
        p.setDelegate_(self)
        p.setBackgroundColor_(NIGHT)
        p.setTitlebarAppearsTransparent_(True)
        v, w = p.contentView(), PW - 24
        self.p_state = label("Stopped", 12, 516, w, 20, 14, True)
        self.b_modes = []
        for i, (mode, title) in enumerate(MODES):
            b = face(title, 6 + i % 4 * 49, 497 - i // 4 * 20, 46, 18, self, "mode:")
            b.setTag_(i)
            b.size = 9.5
            b.setAccessibilityLabel_("Mode: " + title)
            self.b_modes.append(b)
            v.addSubview_(b)
        self.b_main = face("Start", (PW - 84) / 2, 390, 84, 84, self, "main:", "play", MINT)
        self.b_stop = face("Stop", 156, 412, 38, 38, self, "stop:", "stop", RED)
        self.p_stop = label("", 145, 392, 60, 16, 11, tint=SOFT)
        self.p_main = label("", 12, 368, w, 18, 12.5, True)
        self.p_doing = label("", 12, 334, w, 30, 11, tint=SOFT, wrap=True)
        for x in (self.p_state, self.p_stop, self.p_main, self.p_doing):
            x.setAlignment_(A.NSTextAlignmentCenter)
        card = Card.alloc().initWithFrame_(A.NSMakeRect(10, 206, PW - 20, 122))
        self.p_rod = label("", 22, 304, w - 20, 18, 13, True)
        self.p_quest = label("", 22, 287, w - 20, 16, 11.5, tint=SOFT)
        self.p_bar = bar(22, 275, w - 20, "Quest progress")
        self.p_count = label("", 22, 253, w - 20, 16, 11.5)
        self.p_fish = label("", 22, 235, w - 20, 16, 11.5)
        self.p_sky = label("", 22, 214, w - 20, 16, 11, tint=SOFT)
        self.p_total = label("", 12, 182, w, 16, 11.5, True)
        self.p_total_bar = bar(12, 171, w, "Mastery quests finished", BLUE)
        self.p_buffs = label("Merlin buffs", 12, 143, w - 44, 16, 11.5, True)
        self.p_next = label("", 12, 126, w - 44, 16, 11, tint=SOFT)
        self.s_buffs = A.NSSwitch.alloc().initWithFrame_(A.NSMakeRect(PW - 52, 132, 40, 24))
        self.s_buffs.setTarget_(self)
        self.s_buffs.setAction_("boosts:")
        self.s_buffs.setState_(1 if self.cfg["boosts"] else 0)
        self.s_buffs.setAccessibilityLabel_("Recharge Merlin buffs")
        self.p_stay = label("Fish where I stand", 12, 101, w - 44, 16, 11.5, True)
        self.s_stay = A.NSSwitch.alloc().initWithFrame_(A.NSMakeRect(PW - 52, 97, 40, 24))
        self.s_stay.setTarget_(self)
        self.s_stay.setAction_("stay:")
        self.s_stay.setState_(1 if self.cfg["stay"] else 0)
        self.s_stay.setAccessibilityLabel_("Fish where I stand, never walk")
        self.b_join = face("Join Fisch", 10, 52, PW - 20, 34, self, "join:")
        self.b_more = face("Quests and settings", 10, 12, PW - 20, 34, self, "more:")
        for x in (self.p_state, self.b_main, self.b_stop, self.p_stop, self.p_main, self.p_doing, card, self.p_rod,
                  self.p_quest, self.p_bar, self.p_count, self.p_fish, self.p_sky, self.p_total, self.p_total_bar,
                  self.p_buffs, self.p_next, self.s_buffs, self.p_stay, self.s_stay, self.b_join, self.b_more):
            v.addSubview_(x)
        self.apply_on_top()

    @objc.python_method
    def build_window(self):
        style = A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskMiniaturizable
        n = self.window = A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            A.NSMakeRect(0, 0, 806, 470), style, A.NSBackingStoreBuffered, False)
        n.setTitle_("Fisch Macro: quests and settings")
        n.setAppearance_(A.NSAppearance.appearanceNamed_(A.NSAppearanceNameDarkAqua))
        n.setReleasedWhenClosed_(False)
        n.setDelegate_(self)
        n.setBackgroundColor_(NIGHT)
        n.setTitlebarAppearsTransparent_(True)
        tabs = self.tabs = A.NSTabView.alloc().initWithFrame_(A.NSMakeRect(8, 6, 790, 458))
        n.contentView().addSubview_(tabs)
        tabs.setDelegate_(self)
        for name, view in (("Quests", self.quest_tab()), ("Line-up", self.lineup_tab()), ("Setups", self.setup_tab()),
                           ("Routes", self.route_tab()), ("Rods", self.rod_tab()),
                           ("Money", self.money_tab()), ("Fish", self.fish_tab()), ("Stats", self.stats_tab()),
                           ("Last run", self.run_tab()), ("Log", self.log_tab()), ("Settings", self.settings_tab()),
                           ("Updates", self.update_tab())):
            item = A.NSTabViewItem.alloc().initWithIdentifier_(name)
            item.setLabel_(name)
            item.setView_(view)
            tabs.addTabViewItem_(item)

    @objc.python_method
    def page(self):
        return A.NSView.alloc().initWithFrame_(A.NSMakeRect(0, 0, 724, 412))

    @objc.python_method
    def quest_tab(self):
        v = self.page()
        box = A.NSScrollView.alloc().initWithFrame_(A.NSMakeRect(8, 62, 708, 342))
        t = self.table = A.NSTableView.alloc().initWithFrame_(box.bounds())
        for name, title, width in (("on", "Do it", 44), ("rod", "Rod", 210), ("quest", "Quest", 300), ("state", "", 90)):
            col = A.NSTableColumn.alloc().initWithIdentifier_(name)
            col.setTitle_(title or "Status")
            col.setWidth_(width)
            col.setEditable_(name == "on")
            if name == "on":
                cell = A.NSButtonCell.alloc().init()
                cell.setButtonType_(A.NSButtonTypeSwitch)
                cell.setTitle_("")
                col.setDataCell_(cell)
            t.addTableColumn_(col)
        t.setUsesAlternatingRowBackgroundColors_(True)
        t.setRowHeight_(20)
        t.setDataSource_(self)
        t.setDelegate_(self)
        box.setDocumentView_(t)
        box.setHasVerticalScroller_(True)
        v.addSubview_(box)
        v.addSubview_(button("Move up", 6, 30, 96, 26, self, "moveUp:"))
        v.addSubview_(button("Move down", 102, 30, 106, 26, self, "moveDown:"))
        v.addSubview_(button("Move to top", 208, 30, 112, 26, self, "moveTop:"))
        v.addSubview_(label("The macro works from top to bottom. Changes count from the next Start.",
                            12, 8, 580, 16, 11, tint=A.NSColor.secondaryLabelColor()))
        return v

    # --- the line-up
    @objc.python_method
    def lineup_tab(self):
        v = self.page()
        soft = A.NSColor.secondaryLabelColor()
        box, self.l_table, self.l_rows = table((("Do", 130), ("Setup", 210), ("Until", 300)), 8, 176, 708, 228)
        self.l_do = popup([t for _, t in DOES], 60, 136, 130, "What to do")
        self.l_setup = popup(["As I am"], 262, 136, 200, "With which setup")
        self.l_until = popup([t for _, t in UNTIL], 60, 104, 220, "Until when")
        self.l_n = field("", 290, 106, 100, "How many", "how many")
        self.l_note = label("", 14, 30, 700, 34, 12, tint=soft, wrap=True)
        for x in (box, label("Do", 14, 140, 44, 18, 12.5), self.l_do, label("Setup", 212, 140, 48, 18, 12.5), self.l_setup,
                  label("Until", 14, 108, 44, 18, 12.5), self.l_until, self.l_n,
                  button("Add to the line-up", 400, 104, 160, 26, self, "lineAdd:"),
                  button("Move up", 8, 68, 96, 26, self, "lineUp:"), button("Move down", 104, 68, 106, 26, self, "lineDown:"),
                  button("Remove", 210, 68, 96, 26, self, "lineRemove:"), self.l_note,
                  label("Pick Line-up on the small panel to use it. It goes from top to bottom, then stops. "
                        "Changes count from the next Start.", 14, 8, 700, 16, 11, tint=soft)):
            v.addSubview_(x)
        return v

    @objc.python_method
    def show_lineup(self):
        self.lineup = [x for x in read_json(LINEUP, []) if x.get("do") in dict(DOES)]
        names = dict(DOES)
        rows = []
        for x in self.lineup:
            u = x.get("until") or {}
            unit = {"fish": "%s fish", "minutes": "%s minutes", "quests": "%s quests finished", "money": "%s C$ earned"}
            rows.append([names[x["do"]], "-" if x["do"] == "quests" else x.get("setup") or "As I am",
                         unit[u["what"]] % format(u["n"], ",") if u.get("what") in unit and u.get("n") else
                         "all are finished" if x["do"] == "quests" else "you press Stop"])
        self.l_rows.rows = rows
        self.l_table.reloadData()
        keep = self.l_setup.titleOfSelectedItem()
        self.l_setup.removeAllItems()
        self.l_setup.addItemsWithTitles_(["As I am"] + [x["name"] for x in self.saved["setups"]])
        if keep:
            self.l_setup.selectItemWithTitle_(keep)
        self.l_setup.selectItemAtIndex_(max(0, self.l_setup.indexOfSelectedItem()))

    @objc.python_method
    def change_lineup(self, rows, pick=None):
        write_json(LINEUP, rows)
        self.show_lineup()
        if pick is not None and rows:
            self.l_table.selectRowIndexes_byExtendingSelection_(F.NSIndexSet.indexSetWithIndex_(pick), False)

    def lineAdd_(self, _):
        do, what = DOES[self.l_do.indexOfSelectedItem()][0], UNTIL[self.l_until.indexOfSelectedItem()][0]
        n, note = number(self.l_n.stringValue()), "Added."
        if what and not n:
            return self.l_note.setStringValue_("Type how many, for example 500 or 2m.")
        if what == "quests" and do != "quests":
            return self.l_note.setStringValue_("Only Quests can end after a number of quests.")
        if what == "money" and (do != "money" or not self.cfg["sell"]):
            return self.l_note.setStringValue_("C$ only count in Make money, with selling switched on (Money tab).")
        step = {"do": do, "until": {"what": what, "n": n} if what else None}
        if do != "quests" and self.l_setup.indexOfSelectedItem() > 0:
            step["setup"] = self.l_setup.titleOfSelectedItem()
        if self.lineup and not self.lineup[-1].get("until") and self.lineup[-1]["do"] != "quests":
            note = "Added, but the step above it only ends when you press Stop, so this one never comes."
        self.change_lineup(self.lineup + [step], len(self.lineup))
        self.l_note.setStringValue_(note)

    @objc.python_method
    def line_move(self, step):
        i = self.l_table.selectedRow()
        j = i + step
        if 0 <= i < len(self.lineup) and 0 <= j < len(self.lineup):
            rows = list(self.lineup)
            rows[i], rows[j] = rows[j], rows[i]
            self.change_lineup(rows, j)

    def lineUp_(self, _):
        self.line_move(-1)

    def lineDown_(self, _):
        self.line_move(1)

    def lineRemove_(self, _):
        i = self.l_table.selectedRow()
        if 0 <= i < len(self.lineup):
            self.change_lineup(self.lineup[:i] + self.lineup[i + 1:], min(i, len(self.lineup) - 2) if len(self.lineup) > 1 else None)

    # --- setups and spots
    @objc.python_method
    def setup_tab(self):
        v = self.page()
        soft = A.NSColor.secondaryLabelColor()
        rods = sorted({q["rod"] for q in read_json(QUESTS, [])})
        baits = sorted({b.strip() for f in read_json(FISH, {}).get("fish", []) for b in f[3].split(",") if b.strip()})
        box, self.s_table, self.s_rows = table((("Setup", 170), ("Rod", 200), ("Bait", 130), ("Spot", 160)), 8, 262, 708, 142)
        self.s_name = field("", 66, 226, 170, "Name of the setup", "Name")
        self.s_rod = combo(rods, 290, 225, 200, "Rod", "the rod you hold")
        self.s_bait = combo(baits, 540, 225, 176, "Bait", "as it is")
        self.s_spot = popup(["The harbour deck"], 62, 192, 178, "Spot")
        self.s_note = label("", 14, 126, 700, 32, 12, tint=soft, wrap=True)
        for x in (box, label("Name", 14, 230, 50, 18, 12.5), self.s_name, label("Rod", 254, 230, 36, 18, 12.5), self.s_rod,
                  label("Bait", 504, 230, 36, 18, 12.5), self.s_bait, label("Spot", 14, 196, 50, 18, 12.5), self.s_spot,
                  button("Save setup", 250, 192, 110, 26, self, "setupSave:"), button("Remove", 360, 192, 90, 26, self, "setupRemove:"),
                  button("Use for Money and Fish", 450, 192, 190, 26, self, "setupUse:"), self.s_note,
                  label("A spot comes from the Routes page. What you leave empty here, the rod's own page under Rods decides.",
                        14, 100, 700, 18, 11, tint=soft)):
            v.addSubview_(x)
        self.s_table.setTarget_(self)
        self.s_table.setAction_("setupPick:")
        return v

    @objc.python_method
    def load_setups(self):
        saved = read_json(SETUPS, {})
        self.saved = {"setups": [x for x in saved.get("setups", []) if x.get("name")],
                      "spots": [x for x in saved.get("spots", []) if x.get("name")]}
        self.show_setups()

    @objc.python_method
    def show_setups(self):
        spots = [x["name"] for x in self.saved["spots"]]
        self.s_rows.rows = [[("\u2713 " if x["name"] == self.cfg["setup"] else "") + x["name"], x.get("rod") or "the rod you hold",
                             x.get("bait") or "as it is", x.get("spot") if x.get("spot") in spots else "The harbour deck"]
                            for x in self.saved["setups"]]
        self.s_table.reloadData()
        for p, items in ((self.s_spot, ["The harbour deck"] + spots),):
            keep = p.titleOfSelectedItem()
            p.removeAllItems()
            p.addItemsWithTitles_(items)
            if keep in items:
                p.selectItemWithTitle_(keep)
        self.show_lineup()
        self.show_routes()

    @objc.python_method
    def keep_setups(self, note):
        write_json(SETUPS, self.saved)
        self.show_setups()
        self.s_note.setStringValue_(note)

    def setupPick_(self, _):
        i = self.s_table.selectedRow()
        if 0 <= i < len(self.saved["setups"]):
            x = self.saved["setups"][i]
            self.s_name.setStringValue_(x["name"])
            self.s_rod.setStringValue_(x.get("rod", ""))
            self.s_bait.setStringValue_(x.get("bait", ""))
            self.s_spot.selectItemWithTitle_(x.get("spot") or "The harbour deck")
            self.s_spot.selectItemAtIndex_(max(0, self.s_spot.indexOfSelectedItem()))

    def setupSave_(self, _):
        name, rod, bait = (str(f.stringValue()).strip() for f in (self.s_name, self.s_rod, self.s_bait))
        name = name or rod
        if not name:
            return self.s_note.setStringValue_("Give the setup a name or pick a rod first.")
        if bait and not rod:
            return self.s_note.setStringValue_("Pick a rod too. The bait is put on together with it.")
        new = {"name": name, "rod": rod, "bait": bait,
               "spot": self.s_spot.titleOfSelectedItem() if self.s_spot.indexOfSelectedItem() > 0 else ""}
        old = [x["name"] for x in self.saved["setups"]]
        if name in old:
            self.saved["setups"][old.index(name)] = new
        else:
            self.saved["setups"].append(new)
        self.keep_setups("Saved.")

    def setupRemove_(self, _):
        i = self.s_table.selectedRow()
        if 0 <= i < len(self.saved["setups"]):
            gone = self.saved["setups"].pop(i)["name"]
            if self.cfg["setup"] == gone:
                self.cfg["setup"] = ""
                self.save()
            self.keep_setups("Removed %s." % gone)

    def setupUse_(self, _):
        i = self.s_table.selectedRow()
        if 0 <= i < len(self.saved["setups"]):
            self.cfg["setup"] = self.saved["setups"][i]["name"]
            self.save()
            self.show_setups()
            self.s_note.setStringValue_("Money and Fish on the small panel now use %s." % self.cfg["setup"])
        else:
            self.s_note.setStringValue_("Click a setup in the list first.")

    # --- routes: spots, and the walk that leads there
    @objc.python_method
    def route_tab(self):
        v = self.page()
        soft = A.NSColor.secondaryLabelColor()
        box, self.r_table, self.r_rows = table((("Spot", 130), ("Gets there by", 130), ("Last stretch", 124),
                                                ("For the quest", 170), ("Trips", 56)), 8, 250, 708, 154)
        self.w_name = field("", 66, 214, 170, "Name of the spot", "Name")
        self.w_way = popup(["Walk or boat, it decides"] + [("Item: " if n in ft.ITEMS else "Whistle: ") + n for n in WAYS[1:]], 318, 213, 236,
                           "How to get there")
        self.w_quest = popup(["No quest in particular"], 318, 181, 320, "For which quest")
        self.b_trace = button("Record the walk", 10, 142, 160, 26, self, "traceStart:")
        self.b_here = button("Save where I stand", 170, 142, 160, 26, self, "spotSave:")
        self.b_trip = button("Test the trip", 330, 142, 130, 26, self, "tripTest:")
        self.w_note = label("", 14, 100, 700, 34, 12, tint=soft, wrap=True)
        for x in (box, label("Name", 14, 218, 50, 18, 12.5), self.w_name, label("Get there", 252, 218, 64, 18, 12.5), self.w_way,
                  label("Quest", 252, 186, 64, 18, 12.5), self.w_quest, self.b_trace, self.b_here, self.b_trip,
                  button("Remove", 460, 142, 90, 26, self, "spotRemove:"), self.w_note,
                  label("To record: take the boat, whistle or item there first, then press Record the walk. Walk to the water, look at it, "
                        "and press %s. Stand still for a second at corners and before jumps. The macro gets to the start by itself "
                        "and then walks the way you walked. Save where I stand keeps only the spot, for open places where a "
                        "straight line works." % "Stop", 14, 14, 700, 78, 12, tint=soft, wrap=True)):
            v.addSubview_(x)
        self.r_table.setTarget_(self)
        self.r_table.setAction_("spotPick:")
        return v

    @staticmethod
    def failing(trips):
        return trips.get("last", []).count(False) >= 3

    @objc.python_method
    def show_routes(self):
        trips = read_json(TRIPS, {})
        rows = []
        for s in self.saved["spots"]:
            t, trail = trips.get(s["name"], {}), s.get("trail") or []
            tried = t.get("ok", 0) + t.get("bad", 0)
            first = ft.way_to(s)[-1]
            rows.append([s["name"], "Whistle, " + s["way"] if s.get("way") in ft.WHISTLE else s["way"] if s.get("way") in ft.ITEMS else
                         {"deck": "Walking", "mirror": "Mystic Mirror"}.get(first, "Boat"),
                         "%d studs recorded" % ft.trail_length(trail) if trail else "Straight line",
                         "%s: %s" % tuple(s["quest"]) if s.get("quest") else "",
                         ("%d of %d" % (t.get("ok", 0), tried) if tried else "None") + (" \u26a0" if self.failing(t) else "")])
        self.r_rows.rows = rows
        self.r_table.reloadData()
        self.fixed = [[q["rod"], q["quest"]] for q in self.quests if q.get("place") or q.get("stand")]
        titles = ["No quest in particular"] + ["%s: %s" % tuple(q) for q in self.fixed]
        if [str(x) for x in self.w_quest.itemTitles()] != titles:
            self.w_quest.removeAllItems()
            self.w_quest.addItemsWithTitles_(titles)

    @objc.python_method
    def new_spot(self):
        """The name, way and quest filled in above the buttons. None if it can't start."""
        name, say = str(self.w_name.stringValue()).strip(), self.w_note.setStringValue_
        if not name:
            say("Give the spot a name first.")
        elif self.runner.running() or self.recover or self.joining or self.placing or self.tracing:
            say("Stop the macro first.")
        elif not fm.roblox_window() and self.where_command is WHERE:
            say("Fisch isn't open.")
        else:
            i, q = self.w_way.indexOfSelectedItem(), self.w_quest.indexOfSelectedItem()
            return {"name": name, "way": WAYS[max(0, i)],
                    "quest": self.fixed[q - 1] if q > 0 else None}
        return None

    @objc.python_method
    def keep_spot(self, spot):
        """Save it. A quest has only one spot, and trips to an older one of that name don't count."""
        trips = read_json(TRIPS, {})
        if trips.pop(spot["name"], None):
            write_json(TRIPS, trips)
        for q in self.saved["spots"]:
            if spot.get("quest") and q.get("quest") == spot["quest"]:
                q.pop("quest")
        spot = {k: v for k, v in spot.items() if v is not None and v != []}
        self.saved["spots"] = [q for q in self.saved["spots"] if q["name"] != spot["name"]] + [spot]
        self.w_name.setStringValue_("")
        self.w_quest.selectItemAtIndex_(0)
        write_json(SETUPS, self.saved)
        self.show_setups()
        said = "Saved %s at %d, %d, %d" % (spot["name"], spot["x"], spot["y"], spot["z"])
        if spot.get("trail"):
            said += ", with %d studs of walking" % ft.trail_length(spot["trail"])
        off = spot.get("quest") and any(q.get("off") and [q["rod"], q["quest"]] == spot["quest"] for q in self.quests)
        self.w_note.setStringValue_(said + "." + (" Tick its quest on the Quests page when it should do it." if off else ""))

    @objc.python_method
    def picked_spot(self):
        i = self.r_table.selectedRow()
        if 0 <= i < len(self.saved["spots"]):
            return self.saved["spots"][i]
        self.w_note.setStringValue_("Click a spot in the list first.")
        return None

    def spotPick_(self, _):
        i = self.r_table.selectedRow()
        if 0 <= i < len(self.saved["spots"]):
            s = self.saved["spots"][i]
            self.w_name.setStringValue_(s["name"])
            self.w_way.selectItemAtIndex_(WAYS.index(s["way"]) if s.get("way") in WAYS else 0)
            self.w_quest.selectItemAtIndex_(self.fixed.index(s["quest"]) + 1 if s.get("quest") in self.fixed else 0)
            self.w_note.setStringValue_("The way to %s failed at least 3 of the last 5 times. Record that walk again." % s["name"]
                                        if self.failing(read_json(TRIPS, {}).get(s["name"], {})) else "")

    def spotSave_(self, _):
        """Let the runner read where the character stands, while the window waits."""
        new = self.new_spot()
        if not new:
            return
        self.placing = {"spot": new, "said": None}
        self.b_here.setEnabled_(False)
        self.w_note.setStringValue_("Reading the GPS. Leave the mouse alone for a moment.")
        job = self.placing

        def work():
            try:
                got = subprocess.run(self.where_command, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
                job["said"] = got.stdout.decode("utf-8", "replace")
            except (OSError, subprocess.TimeoutExpired):
                job["said"] = ""
        threading.Thread(target=work, daemon=True).start()

    @objc.python_method
    def spot_read(self):
        """From the timer, once the runner has said where it stands."""
        job, self.placing = self.placing, None
        self.b_here.setEnabled_(True)
        m = re.search(r"^SPOT (\[.+\])$", job["said"], re.M)
        if not m:
            missing = re.search(r"^Missing permission.*", job["said"], re.M)
            return self.w_note.setStringValue_(missing.group(0) if missing else
                                               "The GPS couldn't be read here. Take one step to the side and try again.")
        x, y, z, facing = json.loads(m.group(1))
        self.keep_spot(dict(job["spot"], x=x, y=y, z=z, facing=facing))

    def traceStart_(self, _):
        """Record a walk: you play, the runner only watches the GPS."""
        if self.tracing:
            return self.trace_end()
        new = self.new_spot()
        if not new:
            return
        job = {"spot": new, "at": "", "points": 0, "going": False, "ending": 0.0, "lines": collections.deque(), "over": False}
        try:
            job["child"] = subprocess.Popen(self.trace_command, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            start_new_session=True)
        except OSError:
            return self.w_note.setStringValue_("The recorder didn't start.")

        def listen():
            for raw in job["child"].stdout:
                job["lines"].append(raw.decode("utf-8", "replace").rstrip("\n"))
            job["child"].wait()
            job["over"] = True
        threading.Thread(target=listen, daemon=True).start()
        self.tracing = job
        self.w_note.setStringValue_("Getting the GPS out. Wait until it says you can walk. If that takes long, take one step to the side.")
        self.refresh()

    @objc.python_method
    def trace_end(self):
        """You are there: the runner reads the last position and hands over the walk."""
        job = self.tracing
        if job["going"] and not job["ending"]:
            job["child"].send_signal(signal.SIGUSR1)
            job["ending"] = time.time()
            self.say("One moment, stand still")
        elif not job["going"]:
            job["child"].terminate()                # called off before it began
        self.refresh()

    @objc.python_method
    def trace_step(self):
        """From the timer, while a walk is being recorded."""
        job, route = self.tracing, None
        while job["lines"]:
            text = job["lines"].popleft()
            self.log.append(text)
            if text == "TRACING":
                job["going"] = True
                self.w_note.setStringValue_("Recording. Walk to the spot with the GPS in your hand, look at the water, then press %s."
                                            % key_text(self.cfg["hotkeys"]["stop"]))
                self.say("You can walk now")
            elif text.startswith("TRACE "):
                _, points, job["at"] = text.split(" ", 2)
                job["points"] = int(points)
            elif text.startswith("ROUTE "):
                route = json.loads(text[6:])
            elif text.startswith(("Missing permission", "Error")):
                job["why"] = text
        if route:
            job["route"] = route
        if job["ending"] and not job["over"] and time.time() - job["ending"] > 40:
            job["child"].kill()
        if not job["over"] or job["lines"]:
            return
        self.tracing = None
        if job.get("route"):
            self.keep_spot(dict(job["spot"], **job["route"]))
            self.say("Saved")
        else:
            why = job.get("why") or ("Nothing was saved: the GPS couldn't be read%s. Try again with the GPS in your hand."
                                     % (" at the end" if job["ending"] else "") if job["going"] or job["ending"] else
                                     "Nothing was recorded. Stand where the GPS can be read and try again.")
            self.w_note.setStringValue_(why)
            self.say("Not saved")

    def tripTest_(self, _):
        """Go to the picked spot once, from the harbour, and catch a fish there."""
        s = self.picked_spot()
        if not s:
            return
        if self.runner.running() or self.recover or self.placing or self.tracing:
            return self.w_note.setStringValue_("Stop the macro first.")
        self.trip = s["name"]
        self.do("start")
        self.w_note.setStringValue_("Going to %s, from Merlin on. The small panel shows how it goes." % s["name"]
                                    if self.runner.running() else self.message)

    def spotRemove_(self, _):
        s = self.picked_spot()
        if s:
            gone = s["name"]
            self.saved["spots"] = [q for q in self.saved["spots"] if q["name"] != gone]
            for x in self.saved["setups"]:
                if x.get("spot") == gone:
                    x["spot"] = ""
            write_json(SETUPS, self.saved)
            self.show_setups()
            self.w_note.setStringValue_("Removed %s." % gone)

    # --- rods
    @objc.python_method
    def rod_tab(self):
        v = self.page()
        soft = A.NSColor.secondaryLabelColor()
        baits = sorted({b.strip() for f in read_json(FISH, {}).get("fish", []) for b in f[3].split(",") if b.strip()})
        box, self.k_table, self.k_rows = table((("Rod", 150), ("Reel", 170), ("Enchant", 104), ("Bait", 74),
                                                ("Weather", 56), ("Landed", 56)), 8, 206, 708, 198)
        self.k_rod = combo([], 66, 169, 210, "Rod", "Name of the rod")
        self.k_reel = popup([t for _, t in fm.REELS], 340, 169, 230, "How its reel works")
        self.k_enchant = field("", 66, 138, 210, "Enchants you want on it", "like: Lucky, Hasty")
        self.k_bait = combo(baits, 340, 137, 170, "Bait", "as it is")
        self.k_sky = popup([t for _, t in SKIES], 580, 137, 136, "Weather to keep")
        self.k_gap = field("", 580, 103, 50, "Shortest time between press and release", "400")
        self.k_note = label("", 14, 60, 446, 32, 12, tint=soft, wrap=True)
        for x in (box, label("Rod", 14, 174, 50, 18, 12.5), self.k_rod, label("Reel", 294, 174, 44, 18, 12.5), self.k_reel,
                  label("Enchant", 14, 142, 52, 18, 12.5), self.k_enchant, label("Bait", 294, 142, 44, 18, 12.5), self.k_bait,
                  label("Weather", 520, 142, 58, 18, 12.5), self.k_sky,
                  label("Timed taps (Requiem): at least", 384, 107, 194, 18, 12.5), self.k_gap, label("ms apart", 636, 107, 70, 18, 12.5),
                  button("Save rod", 10, 102, 110, 26, self, "rodSave:"),
                  button("Back to normal", 114, 102, 130, 26, self, "rodReset:"), self.k_note,
                  button("Test this rod", 470, 60, 120, 26, self, "rodTest:"),
                  button("Test all rods", 594, 60, 122, 26, self, "rodTestAll:"),
                  label("Most rods need nothing here. Money and Fish use the enchant, bait and weather unless the setup says "
                        "otherwise. Quests keep their own enchant and weather. Landed: how many of its last 100 fish it got. "
                        "Below 85% a rod needs a look.", 14, 8, 700, 48, 12, tint=soft, wrap=True)):
            v.addSubview_(x)
        self.k_table.setTarget_(self)
        self.k_table.setAction_("rodPick:")
        return v

    @objc.python_method
    def show_rods(self):
        self.landed = recent_landing()
        mine = read_json(RODS, {})
        names = {q["rod"] for q in self.quests} | set(mine) | set(fm.KNOWN_RODS) | set(self.landed) \
            | {r for r, _ in fm.TEST_RODS} | set(fm.BY_HAND)
        self.rod_names = sorted(n for n in names if n)
        rows = []
        for n in self.rod_names:
            p, (got, of) = fm.rod_profile(n, mine), self.landed.get(n, (0, 0))
            share = 100.0 * got / of if of else 0
            rows.append([n, dict(fm.REELS)[p["reel"]], ", ".join(p["enchant"]) or "as it is", p["bait"] or "as it is",
                         dict(SKIES)[p["sky"] if p["sky"] in dict(SKIES) else ""],
                         ("%d%%" % share + (" \u26a0" if share < 85 and of >= 20 else "")) if of else "-"])
        self.k_rows.rows = rows
        self.k_table.reloadData()
        self.k_rod.removeAllItems()
        self.k_rod.addItemsWithObjectValues_(self.rod_names)

    def rodPick_(self, _):
        i = self.k_table.selectedRow()
        if 0 <= i < len(self.rod_names):
            name = self.rod_names[i]
            p, (got, of) = fm.rod_profile(name), self.landed.get(name, (0, 0))
            self.k_rod.setStringValue_(name)
            self.k_reel.selectItemAtIndex_([k for k, _ in fm.REELS].index(p["reel"]))
            self.k_enchant.setStringValue_(", ".join(p["enchant"]))
            self.k_bait.setStringValue_(p["bait"])
            self.k_gap.setStringValue_(str(p["gap"] or fm.TAP_GAP) if p["reel"] == "glass" else "")
            self.k_sky.selectItemAtIndex_([k for k, _ in SKIES].index(p["sky"]) if p["sky"] in dict(SKIES) else 0)
            self.k_note.setStringValue_(" ".join(x for x in (
                p["notes"], "It got %d of its last %d fish." % (got, of) if of else "No fish with it yet.") if x))

    def rodSave_(self, _):
        name = str(self.k_rod.stringValue()).strip()
        if not name:
            return self.k_note.setStringValue_("Pick a rod first.")
        same = next((n for n in self.rod_names if n.lower() == name.lower()), name)
        wanted = [w.strip() for w in str(self.k_enchant.stringValue()).split(",") if w.strip()]
        odd = [w for w in wanted if not re.fullmatch(r"[A-Za-z' ]{3,24}", w)]
        if odd:
            return self.k_note.setStringValue_("That is no enchant: %s" % ", ".join(odd))
        gap = str(self.k_gap.stringValue()).strip()
        if gap and not (gap.isdigit() and 200 <= int(gap) <= 900):
            return self.k_note.setStringValue_("The time between taps has to be from 200 to 900 ms.")
        mine = read_json(RODS, {})
        new = {"reel": fm.REELS[self.k_reel.indexOfSelectedItem()][0], "enchant": wanted,
               "bait": str(self.k_bait.stringValue()).strip(), "sky": SKIES[self.k_sky.indexOfSelectedItem()][0]}
        if gap and int(gap) != fm.TAP_GAP:
            new["gap"] = int(gap)
        if new["reel"] == fm.KNOWN_RODS.get(same, {}).get("reel"):
            new["reel"] = ""                        # that is what it does anyway
        mine[same] = {k: v for k, v in new.items() if v}
        write_json(RODS, {k: v for k, v in mine.items() if v})
        self.show_rods()
        self.k_note.setStringValue_("Saved %s. It counts from the next Start." % same)

    def rodTest_(self, _):
        """Put the picked rod on, catch 10 fish and say how it went."""
        name = str(self.k_rod.stringValue()).strip()
        if not name:
            return self.k_note.setStringValue_("Pick a rod first.")
        self.start_rod_test(name, "Trying %s: 10 fish." % name)

    def rodTestAll_(self, _):
        self.start_rod_test("*", "Trying every rod, 5 or 10 fish each. It goes on where it left off. The Log says how each one did.")

    @objc.python_method
    def start_rod_test(self, name, text):
        if self.runner.running() or self.recover or self.placing or self.tracing:
            return self.k_note.setStringValue_("Stop the macro first.")
        self.trip = "rods:" + name
        self.do("start")
        self.k_note.setStringValue_(text if self.runner.running() else self.message)

    def rodReset_(self, _):
        name, mine = str(self.k_rod.stringValue()).strip(), read_json(RODS, {})
        if mine.pop(name, None) is None:
            return self.k_note.setStringValue_("Nothing was changed for %s." % name if name else "Pick a rod first.")
        write_json(RODS, mine)
        self.show_rods()
        self.k_note.setStringValue_("%s is back to normal." % name)

    # --- money
    @objc.python_method
    def money_tab(self):
        v = self.page()
        soft = A.NSColor.secondaryLabelColor()
        self.c_sell = A.NSButton.checkboxWithTitle_target_action_("Sell fish while making money", self, "sell:")
        self.c_sell.setFrame_(A.NSMakeRect(16, 372, 560, 22))
        self.c_sell.setState_(1 if self.cfg["sell"] else 0)
        self.m_every = field(format(self.cfg["sell_every"], ","), 250, 330, 110, "Sell after this many fish")
        self.m_over = field(format(self.cfg["keep_over"], ","), 250, 296, 110, "Keep everything worth at least")
        self.m_keep = field(self.cfg["keep"], 250, 262, 300, "Also keep", "relic, secret, shiny")
        self.m_note = label("", 16, 190, 690, 32, 12, tint=soft, wrap=True)
        for x in (self.c_sell, label("Sell after this many fish", 16, 334, 230, 18, 12.5), self.m_every,
                  label("Keep everything worth at least (C$)", 16, 300, 230, 18, 12.5), self.m_over,
                  label("Also keep (rarities or words)", 16, 266, 230, 18, 12.5), self.m_keep,
                  button("Save", 246, 226, 90, 26, self, "moneySave:"), self.m_note,
                  label("Before each sale it stars everything you want to keep, and the game never sells starred things. "
                        "Everything else in your bag is sold, also older fish. If it can't make sure the right things "
                        "are starred, it doesn't sell. It needs the Sell Anywhere gamepass and never spends Robux.",
                        16, 110, 690, 64, 12, tint=soft, wrap=True)):
            v.addSubview_(x)
        return v

    def sell_(self, sender):
        self.cfg["sell"] = bool(sender.state())
        self.save()
        self.m_note.setStringValue_("It sells from the next Start in Money mode." if self.cfg["sell"] else "It won't sell anything.")

    def moneySave_(self, _):
        every, over = number(self.m_every.stringValue()), number(self.m_over.stringValue())
        words = [w.strip().lower() for w in str(self.m_keep.stringValue()).split(",") if w.strip()]
        bad = [w for w in words if not re.fullmatch(r"[a-z0-9' ]{2,24}", w)]
        if every < 10 or bad:
            return self.m_note.setStringValue_("At least 10 fish between sales." if every < 10 else
                                               "Only letters and numbers in: %s" % ", ".join(bad))
        if "relic" not in words:
            words.insert(0, "relic")                # they are for enchanting
        self.cfg.update(sell_every=every, keep_over=over, keep=", ".join(words))
        self.m_keep.setStringValue_(self.cfg["keep"])
        self.save()
        self.m_note.setStringValue_("Saved. Relics are always kept.")

    # --- the fish index
    @objc.python_method
    def fish_tab(self):
        v = self.page()
        self.f_find = A.NSSearchField.alloc().initWithFrame_(A.NSMakeRect(8, 378, 420, 26))
        self.f_find.setPlaceholderString_("Fish, place, bait or weather, like: night squid")
        self.f_find.setAccessibilityLabel_("Search the fish")
        self.f_find.setSendsSearchStringImmediately_(True)
        self.f_find.setTarget_(self)
        self.f_find.setAction_("fishFind:")
        self.f_count = label("", 440, 382, 276, 18, 12, tint=A.NSColor.secondaryLabelColor())
        box, self.f_table, self.f_rows = table((("Fish", 112), ("Rarity", 62), ("Where", 98), ("Bait", 68), ("Weather", 52),
                                                ("Time", 40), ("Season", 56), ("C$", 60)), 8, 26, 708, 344, sorts=True)
        self.f_source = label("", 12, 5, 700, 16, 11, tint=A.NSColor.secondaryLabelColor())
        for x in (self.f_find, self.f_count, box, self.f_source):
            v.addSubview_(x)
        self.fish = None
        return v

    @objc.python_method
    def show_fish(self):
        if self.fish is None:
            got = read_json(FISH, {})
            if not got.get("fish"):
                self.f_count.setStringValue_("The fish list is being downloaded" if self.repo else "The fish list is missing")
                return self.fill_in()
            self.fish = [r + [" ".join(str(c) for c in r[:7]).lower()] for r in got["fish"]]
            self.f_source.setStringValue_("From %s, %s. Empty means any. Click a title to sort." % (got["source"], got["date"]))
        self.f_rows.rows = find_fish(self.fish, str(self.f_find.stringValue()))
        self.f_count.setStringValue_("%s fish" % format(len(self.f_rows.rows), ","))
        self.f_table.reloadData()

    def fishFind_(self, _):
        self.show_fish()

    @objc.python_method
    def fill_in(self):
        """An older version's updater leaves out files it doesn't know. Fetch them now."""
        if self.filling or not self.repo or os.path.exists(FISH):
            return
        self.filling = True

        def work():
            try:
                fu.fill_in()
            except Exception:                       # no internet: the next try is when the Fish tab opens
                pass
            self.filling = False
        threading.Thread(target=work, daemon=True).start()

    @objc.python_method
    def stats_tab(self):
        v, self.stats_view = self.text_page("Stats", A.NSFont.userFixedPitchFontOfSize_(12))
        self.stats_view.enclosingScrollView().setFrame_(A.NSMakeRect(8, 44, 708, 360))
        self.reels_note = label("Duskwire's and Requiem's reels are recorded, look by look.", 176, 12, 540, 18, 12)
        for part in (button("Pack recorded reels", 8, 8, 160, 26, self, "packReels:"), self.reels_note):
            v.addSubview_(part)
        return v

    def packReels_(self, _):
        out = os.path.join(HERE, "Fisch reels.zip")
        try:
            n = reels_zip(out)
        except (OSError, ValueError, TypeError) as e:
            return self.reels_note.setStringValue_("That didn't work: %s" % e)
        if not n:
            return self.reels_note.setStringValue_("Nothing recorded yet. It starts with the next Duskwire or Requiem fish.")
        self.reels_note.setStringValue_("The newest %d reels are in Fisch reels.zip, shown in the Finder." % n)
        self.show_file(out)

    @objc.python_method
    def show_file(self, path):
        A.NSWorkspace.sharedWorkspace().selectFile_inFileViewerRootedAtPath_(path, "")

    def tabView_didSelectTabViewItem_(self, _, item):
        if item.identifier() == "Fish":
            self.show_fish()
        elif item.identifier() == "Stats":
            rods, days = catch_stats()
            diary = read_json(DAYS, {})
            self.stats_view.setString_(days_text(diary if isinstance(diary, dict) else {}, days["each"]) + "\n" +
                                       stats_text(rods, days))
        elif item.identifier() in ("Setups", "Routes"):
            self.show_setups()
        elif item.identifier() == "Rods":
            self.show_rods()

    @objc.python_method
    def run_tab(self):
        v, self.run_view = self.text_page("Last run", A.NSFont.systemFontOfSize_(13))
        return v

    @objc.python_method
    def log_tab(self):
        v, self.log_view = self.text_page("Log", A.NSFont.userFixedPitchFontOfSize_(11))
        return v

    @objc.python_method
    def text_page(self, name, font):
        v = self.page()
        box = A.NSScrollView.alloc().initWithFrame_(A.NSMakeRect(8, 8, 708, 396))
        t = A.NSTextView.alloc().initWithFrame_(A.NSMakeRect(0, 0, 690, 396))
        t.setEditable_(False)
        t.setFont_(font)
        t.setAutoresizingMask_(A.NSViewWidthSizable)
        t.setAccessibilityLabel_(name)
        box.setDocumentView_(t)
        box.setHasVerticalScroller_(True)
        v.addSubview_(box)
        return v, t

    @objc.python_method
    def settings_tab(self):
        v = self.page()
        v.addSubview_(label("Hotkeys", 16, 386, 300, 20, 14, True))
        self.key_buttons = {}
        for i, (name, text) in enumerate(ACTIONS):
            y = 326 - 30 * i
            v.addSubview_(label(text, 16, y + 4, 130, 18, 13))
            b = button("", 150, y, 150, 26, self, "record:")
            b.setTag_(i)
            b.setAccessibilityLabel_("Change the hotkey for " + text)
            self.key_buttons[name] = b
            v.addSubview_(b)
        v.addSubview_(label("Camera while fishing", 350, 386, 240, 20, 14, True))
        self.c_camera = popup([t for _, t in CAMERA], 346, 350, 200, "Camera while fishing")
        self.c_camera.selectItemAtIndex_(max(0, [k for k, _ in CAMERA].index(self.cfg["camera"])
                                             if self.cfg["camera"] in dict(CAMERA) else 1))
        self.c_camera.setTarget_(self)
        self.c_camera.setAction_("camera:")
        v.addSubview_(self.c_camera)
        v.addSubview_(label("Set after every arrival at the water. A change counts from the next Start.",
                            350, 304, 236, 40, 12, tint=A.NSColor.secondaryLabelColor(), wrap=True))
        v.addSubview_(label("Items mode: fish for Sunstone's Angler", 350, 288, 250, 18, 12.5, True))
        self.c_angler = popup([t for _, t in ANGLER_EVERY], 346, 258, 200, "How often to hand the Angler a fish in Items mode")
        self.c_angler.selectItemAtIndex_([k for k, _ in ANGLER_EVERY].index(self.cfg["angler_every"])
                                         if self.cfg["angler_every"] in dict(ANGLER_EVERY) else 1)
        self.c_angler.setTarget_(self)
        self.c_angler.setAction_("anglerEvery:")
        v.addSubview_(self.c_angler)
        v.addSubview_(button("Use the original keys", 146, 237, 180, 26, self, "resetKeys:"))
        self.key_note = label("Click a button, then press the new keys. They work in every app.",
                              16, 353, 310, 32, 12, tint=A.NSColor.secondaryLabelColor(), wrap=True)
        v.addSubview_(self.key_note)
        v.addSubview_(label("Options", 16, 218, 300, 20, 14, True))
        for y, key, does, text in ((196, "saturday", "saturday:", "Saturdays 11 to 12 New York time: Masterline Rod at Sunstone"),
                             (174, "speak", "speak:", "Say out loud when it starts, pauses or stops"),
                             (152, "on_top", "onTop:", "Keep the small panel above other windows"),
                             (130, "boosts", "boosts:", "Recharge Merlin's Luck and Lure buffs when they run out"),
                             (108, "reopen", "reopen:", "Open Fisch again if it closes during a run"),
                             (86, "enchant", "enchant:", "Enchant rods that need it, and fill up a Sovereign enchant's "
                                                         "power, with relics")):
            b = A.NSButton.checkboxWithTitle_target_action_(text, self, does)
            b.setFrame_(A.NSMakeRect(16, y, 560, 20))
            b.setState_(1 if self.cfg[key] else 0)
            if key == "boosts":
                self.c_buffs = b
            v.addSubview_(b)
        b = A.NSButton.checkboxWithTitle_target_action_("Yell at Ollie in the game's chat when he brings a boot", self, "yell:")
        b.setFrame_(A.NSMakeRect(220, 218, 366, 20))
        b.setState_(1 if self.cfg["yell"] else 0)
        v.addSubview_(b)
        v.addSubview_(label("Private server", 16, 62, 300, 20, 14, True))
        v.addSubview_(button("Paste the link", 12, 34, 130, 26, self, "pasteLink:"))
        self.link_note = label("", 152, 26, 440, 32, 12, tint=A.NSColor.secondaryLabelColor(), wrap=True)
        v.addSubview_(self.link_note)
        self.perm = label("", 16, 0, 570, 32, 12, wrap=True)
        v.addSubview_(self.perm)
        return v

    @objc.python_method
    def update_tab(self):
        v = self.page()
        self.u_version = label("", 16, 376, 570, 20, 14, True)
        self.u_note = label("", 16, 326, 570, 40, 12, tint=A.NSColor.secondaryLabelColor(), wrap=True)
        self.u_button = button("Check for updates", 10, 286, 190, 32, self, "update:")
        self.u_news = label("", 16, 90, 570, 180, 12, wrap=True)
        for x in (self.u_version, self.u_note, self.u_button, self.u_news):
            v.addSubview_(x)
        set_text(self.u_version, "You have version %d" % fu.info()["version"])
        set_text(self.u_note, "Updates come from your GitHub page. Your settings, server link and finished quests stay.")
        return v

    # --- updates
    @objc.python_method
    def look(self, install=False):
        """Ask GitHub in the background, so the window never waits for the internet."""
        if self.looking:
            return
        self.looked, self.installing = time.time(), install

        def work():
            try:
                if install:
                    fu.install(self.new[1])
                    self.outcome = ("installed", None)
                else:
                    new, files = fu.fetch(self.repo)
                    self.outcome = ("new", (new, files)) if new["version"] > fu.info()["version"] else ("same", None)
            except fu.Problem as e:
                self.outcome = ("problem", str(e))
            except Exception as e:
                self.outcome = ("problem", "Something went wrong, nothing was changed: %r" % (e,))
        self.looking = threading.Thread(target=work, daemon=True)
        self.looking.start()

    @objc.python_method
    def show_update(self):
        """What the search or the install found out. Called from the timer."""
        if self.outcome and self.looking and not self.looking.is_alive():
            (what, extra), self.outcome, self.looking = self.outcome, None, None
            self.installing = False
            if what == "installed":
                return self.restart()
            if what == "new":
                self.new = extra
                set_text(self.u_note, "Version %d is ready to install." % extra[0]["version"])
                set_text(self.u_news, "What's new: " + str(extra[0].get("notes", ""))[:900])
            elif what == "same":
                self.new = None
                set_text(self.u_note, "You have the newest version.")
                set_text(self.u_news, "")
            else:
                set_text(self.u_note, extra)
        title = "Working on it" if self.looking else "Update now" if self.new else "Check for updates"
        if self.u_button.title() != title:
            self.u_button.setTitle_(title)
        busy = bool(self.looking) or bool(self.new and (self.runner.running() or self.recover))
        if bool(self.u_button.isEnabled()) == busy:
            self.u_button.setEnabled_(not busy)
        more = "Update available" if self.new else "Quests and settings"
        if self.b_more.title() != more:
            self.b_more.setTitle_(more)
            self.b_more.wear("pill", color(38, 84, 170) if self.new else CARD)

    def update_(self, _):
        if self.looking:
            return
        if self.new and (self.runner.running() or self.recover):
            set_text(self.u_note, "Stop the macro first, then update.")
        else:
            set_text(self.u_note, "Checking and installing the new version." if self.new else "Asking GitHub.")
            self.look(install=bool(self.new))
        self.show_update()

    @objc.python_method
    def restart(self):
        """The same program again, now with the new files."""
        if self.hotkeys:
            self.hotkeys.clear()
        os.execv(sys.executable, [sys.executable, os.path.join(HERE, "fisch_app.py"), "--updated"])

    # --- running
    @objc.python_method
    def go(self):
        """Called once the app is up: hotkeys, timer, panel on screen."""
        self.hotkeys = Hotkeys(self.do)
        self.set_keys()
        A.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(A.NSEventMaskKeyDown, self.on_key)
        t = F.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(0.4, self, "tick:", None, True)
        t.setTolerance_(0.1)
        F.NSRunLoop.mainRunLoop().addTimer_forMode_(t, F.NSRunLoopCommonModes)
        # or macOS slows the timer down while another app is in front (App Nap)
        self.awake = F.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            F.NSActivityUserInitiatedAllowingIdleSystemSleep, "Shows and controls the macro")
        self.place_panel(True)
        self.panel.orderFrontRegardless()
        self.fill_in()

    @objc.python_method
    def say(self, text):
        self.message = text
        if self.cfg["speak"]:
            if self.voice and self.voice.poll() is None:
                self.voice.terminate()
            self.voice = subprocess.Popen(["/usr/bin/say", text])

    @objc.python_method
    def do(self, what):
        if self.recording:
            return
        r, trip = self.runner, self.trip
        self.trip = ""
        if self.tracing:                            # Stop means: I'm there
            return self.trace_end() if what == "stop" else self.say("Press Stop when you are at the spot")
        if self.recover:
            if what != "stop":
                return self.say("Opening the game again. Press Stop to cancel")
            self.recover, self.message = None, ""
            if not r.running():
                self.end_run()
                self.say("Cancelled")
                self.refresh()
                return
        if what == "start":
            if r.running():
                if r.paused:
                    return self.do("pause")
                return self.say("Already running")
            if self.installing:
                return self.say("Updating, one moment")
            if self.placing:
                return self.say("Reading where you stand, one moment")
            if self.cfg["mode"] == "lineup" and not self.lineup and not trip:
                self.message = "Error: the line-up is empty. Fill it under Quests and settings"
                self.refresh()
                return
            if r.command is RUN and not fm.roblox_window():
                self.message = "Error: Fisch isn't open. Press Join Fisch first"
                self.refresh()
                return
            missing = fm.missing_permissions() if r.command is RUN else []
            if missing:
                self.message = "Allow it in System Settings: " + ", ".join(missing)
                self.refresh()
                return
            self.status.paused = self.status.ready = self.status.rejoin = False
            self.record, self.gone, self.why_ended = Record(), 0, ""
            self.reopened.clear()
            self.status.caught = self.status.lost = 0
            self.status.items, self.status.angler = "", 0
            self.status.doing = "Going to the water"
            self.place_panel()
            rods = trip.startswith("rods:")
            r.start(self.going_on, command=self.trip_command[:-1] + ["try", trip[5:]] if rods else self.trip_command + [trip] if trip else None)
            self.testing = bool(trip)
            self.say("Rod test started" if rods else "Test trip started" if trip else "Macro started")
        elif what == "pause":
            if not r.running():
                return self.say("Not running")
            if not r.stopping and self.status.ready:
                r.pause(not r.paused)
                self.status.paused = r.paused
                self.say("Paused" if r.paused else "Going on")
        elif r.running():
            if not self.switching:                  # you pressed Stop yourself
                self.end_saturday()
            r.stop()
        else:
            self.say("Not running")
        self.refresh()

    # --- Saturdays, 11 to 12 in New York: the admin hour
    saturday, saturday_day, switching, going_on, went_well = "", "", False, False, False

    @objc.python_method
    def end_saturday(self):
        self.saturday, self.runner.extra = "", {}

    @objc.python_method
    def saturday_step(self, now):
        """While the macro runs, that hour goes to the Masterline Rod at Sunstone. Then it takes up again what
        it was doing. It never starts by itself when the macro is off, because then you may be playing."""
        r, left = self.runner, ft.admin_left()
        if self.recover or self.joining or self.leaving:
            return
        if not self.saturday:
            today = time.strftime("%Y-%m-%d")
            if left > 3 and now and self.cfg["saturday"] and self.saturday_day != today and self.status.ready \
                    and not (r.paused or r.stopping or self.testing or self.tracing or self.cfg["stay"]):
                self.saturday, self.saturday_day, self.switching = "begin", today, True
                self.do("stop")
                self.switching = False
                self.say("Saturday admin hour")
        elif self.saturday == "begin" and not now:
            self.saturday, r.extra, self.went_well = "on", {"FISCH_MODE": "admin"}, False
            self.do("start")
            if not r.running():
                self.end_saturday()
        elif self.saturday == "on" and not now:
            well = self.went_well                   # over by itself, not by F10 or an error
            self.end_saturday()
            if well:
                self.going_on = self.cfg["mode"] == "lineup"
                self.do("start")
                self.going_on = False

    def tick_(self, _):
        r, new = self.runner, 0
        r.tick()
        while r.lines:
            text = r.lines.popleft()
            before = self.status.paused
            if "Night runner finished." in text:
                self.went_well = "stopped:" not in text
            self.status.line(text)
            if self.status.paused != before:        # F8 was pressed: the macro did it by itself
                r.paused = self.status.paused
            if self.record and self.record.line(text, self.status):
                self.keep_run()
            if self.record:
                self.new_day(text)
            if text.strip():
                self.log.append(text)
                new += 1
        now = r.running()
        if now and self.status.rejoin and not self.recover:
            self.reopen("The game needs to be joined again", 3)
        if self.was_running and not now and not r.lines and self.status.rejoin and not self.recover:
            self.reopen("The game needs to be joined again", 3)
        if self.was_running and not now and not r.lines and not self.recover:
            self.status.doing = self.why_ended or self.status.doing
            self.end_run()
            self.say("Macro stopped" if self.status.doing[:5] not in ("Error", "Missi") else self.status.doing)
            self.status.paused = False
            self.load_quests()
            if self.testing:
                self.testing = False
                self.show_setups()
                self.w_note.setStringValue_(self.status.doing[:1].upper() + self.status.doing[1:])
        self.was_running = now
        self.saturday_step(now)
        if self.joining:
            self.join_step()
        if self.placing and self.placing["said"] is not None:
            self.spot_read()
        if self.tracing:
            self.trace_step()
        if self.recover:
            self.recovering()
        if self.repo and not now and not self.recover and time.time() - self.looked > 6 * 3600 and not self.new:
            self.look()
        self.show_update()
        if self.leaving and not now:
            A.NSApp.terminate_(None)
        if time.time() - self.checked > 2:
            self.checked = time.time()
            self.size_window()
            if now:
                self.place_panel()
                self.watch_game()
            self.show_buffs()
        if new and self.window.isVisible():
            self.show_log()
            if any("FINISHED" in t for t in list(self.log)[-new:]):
                self.load_quests()
        self.refresh()

    # --- the game closed by itself
    @objc.python_method
    def game_open(self):
        """Is there a Roblox window, also minimized or on another desktop? The program itself says
        nothing: after closing it starts again by itself as a small thing in the menu bar."""
        for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or []:
            b = w.get("kCGWindowBounds") or {}
            if str(w.get("kCGWindowOwnerName", "")) == "Roblox" and w.get("kCGWindowLayer", 1) == 0 \
                    and b.get("Width", 0) >= 400 and b.get("Height", 0) >= 300:
                return True
        return False

    @objc.python_method
    def quit_game(self, force=False):
        for a in A.NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.roblox.RobloxPlayer"):
            a.forceTerminate() if force else a.terminate()

    sizing, sizer = 0.0, None

    @objc.python_method
    def size_window(self):
        """From the timer, right after joining. Roblox's window gets a bit smaller every time you leave, and Fisch
        lays out its hotbar only once, while it loads: in a small window the macro can't find anything in it."""
        if self.sizing and time.time() > self.sizing:
            self.sizing = 0.0
        if self.sizing and not (self.sizer and self.sizer.is_alive()) and not self.runner.running() and self.game_window():
            self.sizer = threading.Thread(target=fm.standard_window, daemon=True)      # it waits a second in between
            self.sizer.start()

    @objc.python_method
    def left_game(self, c):
        """Leave the game completely: joining a server straight from the same one can end in a black
        screen. True once it has been closed for a moment. Remembers in `c` what it has done."""
        now = time.time()
        if self.game_open():
            c["closed"] = 0
            if now - c.get("asked", 0) > 30:        # closing can take 15 seconds
                self.quit_game("asked" in c)
                c["asked"] = now
            return False
        c["closed"] = c.get("closed") or now
        return now - c["closed"] >= LEFT

    @objc.python_method
    def watch_game(self):
        """Every 2 seconds during a run. Paused means you are busy with it yourself."""
        self.gone = 0 if self.game_open() or self.runner.paused else self.gone + 1
        if self.gone >= 2 and not self.recover and not self.runner.stopping:
            if self.cfg["reopen"] and (not self.cfg["stay"] or self.status.way_back):     # else it couldn't walk back to your spot
                self.reopen("Fisch closed", 20)
            else:
                self.gone, self.why_ended = 0, "Error: Fisch closed"
                self.runner.stop()

    @objc.python_method
    def reopen(self, why, wait):
        """Stop the runner, join the private server again, and go on with the same quest."""
        self.gone, self.status.rejoin = 0, False
        if self.testing:                            # opened again, it would start on the quests
            self.why_ended = "Error: %s, so the test ended" % (why[:1].lower() + why[1:] if why[:5] != "Fisch" else why)
            if self.runner.running():
                return self.runner.stop()
            self.status.doing = self.why_ended
            return self.end_run()
        url, now = server_url(saved_server()), time.time()
        often = len(self.reopened) == 4 and now - self.reopened[0] < 3600
        if not url or often:
            self.why_ended = ("Error: Fisch keeps closing, so I stopped" if often else
                              "Error: Fisch closed, and there is no server link to join again")
            if self.runner.running():
                return self.runner.stop()
            self.status.doing = self.why_ended
            self.end_run()
            self.say(self.why_ended)
            return
        self.reopened.append(now)
        self.recover = {"why": why, "at": now + wait, "url": url, "opened": 0.0, "seen": 0.0}
        self.runner.stop()
        self.say("%s. Opening it again" % why)

    @objc.python_method
    def recovering(self):
        """One small step at a time, called from the timer."""
        c, r, now = self.recover, self.runner, time.time()
        self.message = "%s. Opening it again%s" % (
            c["why"], "" if c["opened"] else " in %d s" % max(0, round(c["at"] - now)))
        if r.running():
            return
        if not c["opened"]:
            if c["why"] == "Fisch closed":
                gone = not self.game_open() or now > c["at"] + 15
            else:                                   # it hangs on a message that has no way back
                gone = self.left_game(c)
            if now >= c["at"] and gone:
                self.open_url(c["url"])
                c["opened"] = now
        elif self.game_window():
            c["seen"] = c["seen"] or now
            if now - c["seen"] > 8:
                self.recover, self.message = None, ""
                self.status.ready = self.status.paused = self.status.rejoin = False
                self.status.doing = "Waiting for the game to load"
                if self.record:
                    self.record.d["reopened"] += 1
                r.start(rejoined=True)
        elif now - c["opened"] > 120:
            self.recover = None
            self.reopen("Fisch didn't open", 30)

    @objc.python_method
    def game_window(self):
        return fm.roblox_window()

    # --- the summary, and the buffs
    @objc.python_method
    def new_day(self, text):
        """After a line from the runner: the diary, the game's count, and what you should hear about."""
        got = self.status.mastery
        if got and got != self.cfg.get("mastery_done"):
            self.cfg["mastery_done"] = got
            self.save()
            self.show_total()
        try:
            keep_day(self.record, self.status)
        except (OSError, ValueError, TypeError, KeyError):
            pass                                    # a damaged diary mustn't stop anything
        if "loses too many fish" in text:
            self.say("%s loses too many fish. Going on with the next quest" % self.status.rod)
        elif "keeps failing" in text:
            self.say("A route keeps failing. Record that walk again")

    @objc.python_method
    def show_total(self):
        """How many mastery quests are finished: the game's own count once it has been read, else our list."""
        counted = [q for q in self.finished if q[0] not in LIMITED]
        total = self.cfg.get("mastery_done") or self.cfg["mastery_before"] + len(counted)
        goal = self.cfg["mastery_goal"]
        set_text(self.p_total, "Mastery quests: %d of %d" % (total, goal))
        self.p_total_bar.setDoubleValue_(min(1.0, total / float(goal)))

    @objc.python_method
    def keep_run(self):
        self.record.d["ended"] = time.time()
        self.last_run = self.record.d
        write_json(LAST_RUN, self.last_run)

    @objc.python_method
    def end_run(self):
        if self.record:
            if self.status.doing.startswith("Error") and self.status.doing not in self.record.d["problems"]:
                self.record.d["problems"].append(self.status.doing)
            self.keep_run()
            self.record = None
            self.show_run()

    @objc.python_method
    def show_run(self):
        self.run_view.setString_(long_run(self.last_run))
        self.run_view.layoutManager().ensureLayoutForTextContainer_(self.run_view.textContainer())
        self.run_view.scrollToBeginningOfDocument_(None)
        self.run_view.setNeedsDisplay_(True)

    @objc.python_method
    def show_buffs(self):
        """When it goes to Merlin next: the runner notes the time in buffs.json."""
        saved = read_json(BUFFS, {})
        try:
            due = min(float(saved.get(k, 0)) for k in ("luck", "lure")) + fm.BUFF_HOURS * 3600 - time.time()
        except (AttributeError, TypeError, ValueError):
            due = 0
        # In words too: a switch on a panel that isn't in front is grey either way.
        set_text(self.p_buffs, "Merlin buffs: %s" % ("on" if self.cfg["boosts"] else "off"))
        set_text(self.p_stay, "Fish where I stand: %s" % ("on" if self.cfg["stay"] else "off"))
        set_text(self.p_next, "No recharging" if not self.cfg["boosts"] else "Not while it stays put" if self.cfg["stay"] and not (self.runner.running() and self.status.way_back) else "Next in " + hours(due) if due >= 60 else
                 "Due now" if self.runner.running() else "Checked at Start")

    @objc.python_method
    def refresh(self):
        r, s = self.runner, self.status
        t = self.tracing
        if t:
            state, tint = "Recording" if t["going"] and not t["ending"] else "One moment", RED if t["going"] else AMBER
            doing = ("Saving the walk, stand still" if t["ending"] else "Getting the GPS out" if not t["going"] else
                     "I can't see the GPS. Hold it in your hand" if t["at"] == "no GPS" else
                     "Walk to the spot, then press %s. %d points so far" % (key_text(self.cfg["hotkeys"]["stop"]), t["points"]))
        elif self.recover:
            state, tint, doing = "Reopening", AMBER, self.message
        elif r.stopping:
            state, tint, doing = "Stopping", AMBER, "Letting go of all keys"
        elif r.running() and r.paused:
            state, tint, doing = "Paused", AMBER, "Press %s to go on" % key_text(self.cfg["hotkeys"]["pause"])
        elif r.running():
            waits = s.doing.startswith("Waiting")
            state, tint, doing = "Waiting" if waits else "Running", AMBER if waits else GREEN, s.doing
        else:
            state, tint = "Stopped", GREY
            doing = self.message if self.message.startswith(("Allow", "Error", "Joining", "Leaving")) else (
                (short_run(self.last_run) + ". " if self.last_run else "") +
                "Press %s to start" % key_text(self.cfg["hotkeys"]["start"]))
        set_text(self.p_state, "\u25cf  " + state)
        self.p_state.setTextColor_(tint)
        set_text(self.p_doing, doing)
        rod, quest = s.rod or "No quest yet", s.quest
        free = quest in ("Making money", "Just fishing", "Ollie's items", "Lullaby buffs", "Angler quests")
        mode = self.cfg["mode"]
        if not r.running() and not self.recover and (mode != "quests" or free):     # what Start will do
            rod = dict(MODES)[mode] if mode in ("quests", "lineup") else "Lullaby" if mode == "buffs" else self.cfg["setup"] or "The rod you hold"
            quest = ("%d step%s, one after the other" % (len(self.lineup), "" if len(self.lineup) == 1 else "s")
                     if mode == "lineup" else "Your quest list" if mode == "quests" else "Making money" if mode == "money"
                     else "Lullaby buffs" if mode == "buffs" else "Angler quests" if mode == "angler" else
                     "Ollie's items" if mode == "items" else "Just fishing")
            free = True
        set_text(self.p_rod, rod)
        farming = quest == "Ollie's items" and bool(s.items)
        set_text(self.p_quest, quest + ": " + s.items if farming else quest)
        money = re.search(r"([\d,]+) C\$ earned \(([\d,]+)", s.tally) if free else None
        spent = s.tally.split(" min")[0] + " min" if s.tally else ""
        if farming and s.angler:                    # the fish are counted in the next line anyway
            spent = ", ".join(spent.split(" fish, ")[1:] + ["Angler quests %d" % s.angler])
        set_text(self.p_count, spent if free else "%d of %d" % (s.have, s.need) if s.need else "Count not read yet")
        share = s.have / float(s.need) if s.need and not free else 0.0
        for b, (name, _) in zip(self.b_modes, MODES):
            b.wear("pill", PICKED if name == mode else CARD)
            if bool(b.isEnabled()) == r.running():
                b.setEnabled_(not r.running())
        if self.p_bar.doubleValue() != share:
            self.p_bar.setDoubleValue_(share)
        set_text(self.p_fish, "%s C$, %s an hour" % tuple(short(number(g)) for g in money.groups()) if money else
                 "Caught %d   Lost %d" % (s.caught, s.lost))
        set_text(self.p_sky, "Sky: " + s.sky if s.sky else "")
        k = self.cfg["hotkeys"]
        if not r.running():
            what, look, tint, key, on = "Start", "play", MINT, "start", not self.recover and not t
        elif r.paused:
            what, look, tint, key, on = "Resume", "play", MINT, "pause", not r.stopping
        else:
            what, look, tint, key, on = "Pause", "pause", AMBER, "pause", s.ready and not r.stopping
        self.b_main.wear(look, tint)
        set_text(self.p_main, "%s  \u00b7  %s" % (what, key_text(k[key])))
        set_text(self.p_stop, key_text(k["stop"]))
        for b, text, on in ((self.b_main, what, on), (self.b_join, "Join Fisch", not r.running() and not self.recover and not t),
                            (self.b_trace, "I'm there, save it" if t and t["going"] else "Cancel" if t else "Record the walk", not (t and t["ending"])),
                            (self.b_stop, "Stop", bool(self.recover) or bool(t and not t["ending"]) or r.running() and not r.stopping)):
            if b.title() != text:
                b.setTitle_(text)
                b.setAccessibilityLabel_(text)
            if bool(b.isEnabled()) != bool(on):
                b.setEnabled_(on)

    @objc.python_method
    def place_panel(self, first=False):
        """The macro reads the screen, so the panel must never cover the game."""
        game = fm.roblox_window()
        top = A.NSScreen.screens()[0].frame().size.height
        f = self.panel.frame()
        mine = (f.origin.x, top - f.origin.y - f.size.height, f.size.width, f.size.height)
        if not first and (not game or not overlaps(mine, game)):
            return
        s = A.NSScreen.screens()[0].visibleFrame()
        room = (s.origin.x, top - s.origin.y - s.size.height, s.size.width, s.size.height)
        spot = free_spot((f.size.width, f.size.height), room, game)
        if spot:
            self.panel.setFrameTopLeftPoint_(A.NSMakePoint(spot[0], top - spot[1]))
        elif not first:
            self.panel.orderOut_(None)              # the Dock icon brings it back

    # --- the bigger window
    @objc.python_method
    def load_quests(self):
        self.quests = read_json(QUESTS, [])
        done = [tuple(d) for d in read_json(DONE, [])]
        self.finished = set(done)
        self.show_total()
        self.rows = [q for q in self.quests if (q["rod"], q["quest"]) not in self.finished]
        self.rows += [q for q in self.quests if (q["rod"], q["quest"]) in self.finished]
        self.table.reloadData()

    @objc.python_method
    def show_log(self):
        self.log_view.setString_("\n".join(self.log))
        self.log_view.scrollToEndOfDocument_(None)

    @objc.python_method
    def move(self, step):
        i, open_ = self.table.selectedRow(), len(self.rows) - len([q for q in self.rows if self.is_done(q)])
        if i < 0 or i >= open_:
            return
        j = 0 if step is None else min(max(i + step, 0), open_ - 1)
        self.rows.insert(j, self.rows.pop(i))
        write_json(QUESTS, self.rows)
        self.load_quests()
        self.table.selectRowIndexes_byExtendingSelection_(F.NSIndexSet.indexSetWithIndex_(j), False)
        self.table.scrollRowToVisible_(j)

    @objc.python_method
    def is_done(self, q):
        return (q["rod"], q["quest"]) in self.finished

    def numberOfRowsInTableView_(self, _):
        return len(getattr(self, "rows", []))

    def tableView_objectValueForTableColumn_row_(self, _, col, i):
        q, name = self.rows[i], col.identifier()
        if name == "on":
            return not q.get("off") and not self.is_done(q)
        if name == "state":
            if self.is_done(q):
                return "Done"
            if self.runner.running() and (q["rod"], q["quest"]) == (self.status.rod, self.status.quest):
                return "Now"
            return "Off" if q.get("off") else ""
        return q[name]

    def tableView_setObjectValue_forTableColumn_row_(self, _, value, col, i):
        q = self.rows[i]
        if col.identifier() != "on" or self.is_done(q):
            return
        if value:
            q.pop("off", None)
        else:
            q["off"] = True
        write_json(QUESTS, self.rows)
        self.load_quests()

    # --- hotkey settings
    @objc.python_method
    def set_keys(self):
        bad = self.hotkeys.set(self.cfg["hotkeys"]) if self.hotkeys else []
        for name, b in self.key_buttons.items():
            b.setTitle_(key_text(self.cfg["hotkeys"][name]))
        if bad:
            self.key_note.setStringValue_("Another app already uses the keys for: %s. Pick others." % ", ".join(bad))
        return bad

    @objc.python_method
    def on_key(self, event):
        """While a new hotkey is being chosen, the next key press is it. Escape cancels."""
        if not self.recording:
            return event
        self.pick(event.keyCode(), "+".join(n for n, _, flag, _ in MODS if event.modifierFlags() & flag))
        return None

    @objc.python_method
    def pick(self, code, mods):
        name, note = self.recording, "Saved."
        others = [v for k, v in self.cfg["hotkeys"].items() if k != name]
        if code == 53:
            note = "Nothing changed."
        elif code not in KEY_NAMES:
            note = "That key can't be used. Click the button to try another."
        elif code not in F_KEYS and not set(mods.split("+")) & {"control", "option", "command"}:
            note = "Hold Control, Option or Command with it. A plain key would also do something in the game."
        elif code in TAKEN and not mods:
            note = "%s is already used inside the macro. Pick another." % TAKEN[code]
        elif [code, mods] in [list(o) for o in others]:
            note = "You already use %s for something else here." % key_text((code, mods))
        else:
            old = self.cfg["hotkeys"][name]
            self.cfg["hotkeys"][name] = [code, mods]
            if self.hotkeys and name in self.hotkeys.set(self.cfg["hotkeys"]):
                self.cfg["hotkeys"][name] = old
                note = "Another app already uses %s. Pick another." % key_text((code, mods))
            else:
                self.save()
        self.recording = None
        self.key_note.setStringValue_(note)
        self.set_keys()
        self.refresh()

    @objc.python_method
    def save(self):
        write_json(SETTINGS, self.cfg)

    @objc.python_method
    def apply_on_top(self):
        self.panel.setLevel_(A.NSFloatingWindowLevel if self.cfg["on_top"] else A.NSNormalWindowLevel)

    # --- buttons
    def main_(self, _):
        self.do("pause" if self.runner.running() else "start")

    def join_(self, _):
        """Open Roblox in the private server. It loads by itself; Start comes after that."""
        if self.runner.running() or self.recover:
            return
        url = server_url(saved_server())
        if not url:
            self.more_(None)
            self.tabs.selectTabViewItemWithIdentifier_("Settings")
            return
        self.joining = {"url": url}
        self.message = "Leaving the game first, then joining"
        self.join_step()
        self.refresh()

    @objc.python_method
    def join_step(self):
        """Called from the timer until the game is closed and joined again."""
        if self.runner.running() or self.recover:
            self.joining = None
            return
        if self.joining.get("asked") is None and not self.game_open():
            self.joining["closed"] = 1              # nothing to leave
        if not self.left_game(self.joining):
            return
        url, self.joining = self.joining["url"], None
        opened = self.open_url(url)
        self.message = ("Joining. Press %s once you are standing in the game" % key_text(self.cfg["hotkeys"]["start"])
                        if opened else "Error: Roblox isn't installed on this Mac")
        self.refresh()

    @objc.python_method
    def open_url(self, url):
        self.sizing = time.time() + 75              # see size_window()
        return bool(A.NSWorkspace.sharedWorkspace().openURL_(F.NSURL.URLWithString_(url)))

    @objc.python_method
    def show_link(self, note=""):
        self.link_note.setStringValue_(note or (
            "A link is saved. Join Fisch opens it." if server_url(saved_server()) else
            "Copy your private server link in Roblox, then click the button."))

    def pasteLink_(self, _):
        text = A.NSPasteboard.generalPasteboard().stringForType_(A.NSPasteboardTypeString) or ""
        if server_url(text):
            save_server(re.search(r"\S*roblox\.com/\S+", text).group(0))
            self.show_link("Saved. Join Fisch opens it now.")
        else:
            self.show_link("That isn't a private server link. Copy the link again, then click the button.")

    def stop_(self, _):
        self.do("stop")

    def mode_(self, sender):
        if not self.runner.running():
            self.cfg["mode"], self.message = MODES[sender.tag()][0], ""
            self.save()
            self.refresh()

    def more_(self, _):
        if self.new:
            self.tabs.selectTabViewItemWithIdentifier_("Updates")
        self.load_quests()
        self.load_setups()
        self.show_link()
        self.show_log()
        self.show_run()
        missing = fm.missing_permissions()
        self.perm.setStringValue_(
            "Permissions: all set." if not missing else
            "Missing permissions: %s. Turn them on in System Settings, Privacy & Security, then quit and "
            "reopen this app." % ", ".join(missing))
        self.perm.setTextColor_(RED if missing else A.NSColor.secondaryLabelColor())
        if not self.window.isVisible():
            self.window.center()
        A.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def record_(self, sender):
        self.recording = ACTIONS[sender.tag()][0]
        self.set_keys()
        self.hotkeys.clear()                        # so the present keys can be pressed too
        sender.setTitle_("Press the keys")
        self.key_note.setStringValue_("Press the new keys now. Escape cancels.")

    def resetKeys_(self, _):
        self.recording = None
        self.cfg["hotkeys"] = json.loads(json.dumps(DEFAULTS["hotkeys"]))
        self.save()
        if not self.set_keys():
            self.key_note.setStringValue_("The original keys are back.")
        self.refresh()

    def speak_(self, sender):
        self.cfg["speak"] = bool(sender.state())
        self.save()

    def boosts_(self, sender):
        self.cfg["boosts"] = bool(sender.state())
        for b in (self.s_buffs, self.c_buffs):      # the panel and the settings show the same
            b.setState_(sender.state())
        self.save()
        self.show_buffs()

    def stay_(self, sender):
        self.cfg["stay"] = bool(sender.state())
        self.save()
        self.show_buffs()

    def saturday_(self, sender):
        self.cfg["saturday"] = bool(sender.state())
        self.save()

    def yell_(self, sender):
        self.cfg["yell"] = bool(sender.state())
        self.save()

    def enchant_(self, sender):
        self.cfg["enchant"] = bool(sender.state())
        self.save()

    def camera_(self, sender):
        self.cfg["camera"] = CAMERA[max(0, sender.indexOfSelectedItem())][0]
        self.save()

    def anglerEvery_(self, sender):
        self.cfg["angler_every"] = ANGLER_EVERY[max(0, sender.indexOfSelectedItem())][0]
        self.save()

    def reopen_(self, sender):
        self.cfg["reopen"] = bool(sender.state())
        self.save()

    def onTop_(self, sender):
        self.cfg["on_top"] = bool(sender.state())
        self.save()
        self.apply_on_top()

    def moveUp_(self, _):
        self.move(-1)

    def moveDown_(self, _):
        self.move(1)

    def moveTop_(self, _):
        self.move(None)

    # --- closing
    def windowWillClose_(self, note):
        if note.object() is self.window:
            if self.recording:
                self.pick(53, "")
            if self.runner.running():               # the macro was waiting for this
                fm.focus_roblox()

    def windowShouldClose_(self, window):
        if window is self.panel:                    # the panel is the app
            A.NSApp.terminate_(None)
            return False
        return True

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _, __):
        self.panel.orderFrontRegardless()
        return True

    def applicationShouldTerminate_(self, _):
        self.recover = None
        if self.tracing and not self.tracing["over"]:
            self.tracing["child"].terminate()
        if self.runner.running():                   # let it put the keys down first
            self.leaving = True
            self.runner.stop()
            return A.NSTerminateCancel
        return A.NSTerminateNow


def menu():
    bar_, item, m = A.NSMenu.alloc().init(), A.NSMenuItem.alloc().init(), A.NSMenu.alloc().init()
    m.addItemWithTitle_action_keyEquivalent_("Quit Fisch Macro", "terminate:", "q")
    item.setSubmenu_(m)
    bar_.addItem_(item)
    return bar_


def icon():
    img = A.NSImage.alloc().initWithSize_(A.NSMakeSize(256, 256))
    img.lockFocus()
    color(22, 62, 92).set()
    A.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(A.NSMakeRect(16, 16, 224, 224), 50, 50).fill()
    A.NSString.stringWithString_("\U0001F3A3").drawAtPoint_withAttributes_(
        A.NSMakePoint(48, 44), {A.NSFontAttributeName: A.NSFont.systemFontOfSize_(140)})
    img.unlockFocus()
    return img


def main(argv):
    lock = open(os.path.join(HERE, ".fisch_app.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Fisch Macro is already open.")
        return 1
    A.NSBundle.mainBundle().infoDictionary()["CFBundleName"] = "Fisch Macro"
    app = A.NSApplication.sharedApplication()
    app.setActivationPolicy_(A.NSApplicationActivationPolicyRegular)
    app.setMainMenu_(menu())
    app.setApplicationIconImage_(icon())
    updated = "--updated" in argv
    me = App.alloc().initWithCommand_([a for a in argv[1:] if a != "--updated"] or None)    # a command: for testing
    app.setDelegate_(me)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: app.terminate_(None))  # runs at the next timer tick
    me.go()
    if updated:
        me.say("Updated to version %d" % fu.info()["version"])
    print("Fisch Macro is open.", flush=True)
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
