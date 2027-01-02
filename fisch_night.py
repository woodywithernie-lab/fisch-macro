#!/usr/bin/env python3
"""
Goes through mastery quests by itself: puts on the rod and bait, tracks the quest, checks the
enchant, fishes, reads the real count from the Quest Book, claims the reward, next quest.

  python fisch_night.py list            show the queue and each quest's setup
  python fisch_night.py check           read every queued quest's count, without fishing
  python fisch_night.py rods            read every queued rod's card (stats and enchant)
  python fisch_night.py hotbar          only put the macro's things back in the hotbar
  python fisch_night.py run             work through the queue (F10 or Ctrl-C stops it)
  python fisch_night.py run "Heaven's"  only quests whose rod or name contains this
  python fisch_night.py here            say where you stand and look (for saving a spot)
  python fisch_night.py trace           write down where you walk, until you press Stop
  python fisch_night.py trip "Name"     go to a saved spot once and catch a fish there, as a test

"run" does what the app's settings say: the quests, making money, just fishing, or a line-up of
these one after the other. It sells only in money mode, and only after you switched selling on.
Progress is written to night_log.txt.
"""
import difflib
import json
import math
import os
import re
import signal
import sys
import threading
import time
import traceback

import Quartz

import fisch_macro as fm
import fisch_travel as ft

HERE = os.path.dirname(os.path.abspath(__file__))
TRIPS = os.path.join(HERE, "trips.json")            # {spot: {"ok": 3, "bad": 1, "hops": [points where a jump helps]}}
QUEUE_PATH, LOG_PATH = os.path.join(HERE, "fisch_quests.json"), os.path.join(HERE, "night_log.txt")

# Places in the game window, as parts of its width and height.
ROD_SEARCH, ROD_EQUIP, CROWN, BACK = (0.679, 0.230), (0.260, 0.652), (0.324, 0.306), (0.640, 0.273)
ROD_VIEW = (0.463, 0.227)                           # small tiles or big cards
ROD_CARD = (0.175, 0.27, 0.17, 0.42)
BAIT_SEARCH, BAIT_CARD = (0.805, 0.273), (0.695, 0.32, 0.13, 0.19)
BOOK_SEARCH, BOOK_LIST, BOOK_PAGE = (0.30, 0.193), (0.085, 0.21, 0.32, 0.63), (0.41, 0.17, 0.51, 0.62)
EQUIP = r"^\W*[a-z1]?\W*equip\W*[jl1i]?\W*$"        # its brackets can look like an L
CLAIM = r"^\W*claim(?!\s*all|ed\b)"                  # it covers the title, whose letters stick to it
MASTERY_LIST = (0.30, 0.27, 0.40, 0.44)


def problem(q, why):
    """One line in problems.txt for everything that needs a person to look at it."""
    try:
        with open(PROBLEMS, "a") as f:
            f.write("%s  %s: %s - %s\n" % (time.strftime("%Y-%m-%d %H:%M"), q["rod"], q["quest"], why))
    except OSError:
        pass


def note(text):
    note.last = text.strip()
    line = "%s  %s" % (time.strftime("%H:%M:%S"), text)
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a") as f:
            f.write(time.strftime("%Y-%m-%d ") + line + "\n")
    except OSError:
        pass


# Enchanting (Enchant Anywhere gamepass). These come from a plain Enchant Relic and may be replaced. Exalted,
# Sovereign and event enchants, and names it doesn't know, stay on the rod unless the macro put them there.
COMMON = ("Hasty", "Swift", "Lucky", "Divine", "Breezed", "Storming", "Controlled", "Resilient", "Quality",
          "Unbreakable", "Long", "Sea King", "Steady", "Blessed", "Mutated", "Ghastly", "Noir", "Abyssal", "Insight",
          "Clever", "Scrapper", "Wormhole", "Scavenger", "Chaotic", "Flashline", "Blood Reckoning", "Chronos",
          "Momentum", "Hunter", "Sacrificial")
EXALTED = ("Immortal", "Mystical", "Herculean", "Piercing", "Quantum", "Sea Overlord", "Anomalous", "Ferocious",
           "Invincible")
COSMIC = ("Overclocked", "Tenacity", "Tryhard", "Wise", "Sea Prince", "Glittered", "Cryogenic", "Vicious")
MOST_RELICS = 100                                   # for one rod at a time, in case it misreads the enchants
PLAIN_FIRST = 40                                    # then Exalted ones, if the quest wants one of theirs
# What the box says, and the price on its label. Mutated, shiny and big relics cost more, so they are left alone.
RELICS = {"enchant relic": r"3\s?[,.]?\s?500", "exalted relic": r"12\s?[,.]?\s?000"}
ENCHANTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "enchants.json")
# A rod with a Sovereign enchant has a Power Level that sinks while fishing. Relics fill it up again: they don't
# replace such an enchant. The bar with "85% Power" stands above the hotbar while the rod is in hand.
POWER = (0.3, 0.825, 0.4, 0.07)
POWER_LOOKS = ((POWER, 2), ((0.36, 0.85, 0.28, 0.035), 2), ((0.42, 0.853, 0.16, 0.028), 3))
SOVEREIGN = ("Steady Crown", "Glimmering Crown", "Stonewake Crown", "Immortal Might", "Magnitude Might", "Swift Might",
             "Menacing Spirit", "Starforged Spirit", "Propensity Spirit")
STAND = os.path.join(HERE, "stand.json")            # where you started it with "Fish where I stand", and the way back
CHARGE_AGAIN = (5, 10, 20, 40)                      # minutes until it tries to fill up again, after one failure, two, ...
SWINGS = (35, -35, 70, -70, 105, -105, 140, -140, 180)    # degrees to turn when casts seem to end up on land
POWER_LOW = 50                                      # fill it up from here down
POWER_EACH = 5                                      # what a plain Enchant Relic adds
SAYS = (0.2, 0.31, 0.6, 0.055)                      # "Successfully refilled the Power Level for ... by 5%!"
BOX = (0.3, 0.58, 0.4, 0.15)                        # the game's little question and its buttons
# longest first, so "Immortal Might" isn't taken for something shorter
KNOWN = sorted((re.sub(r"[^a-z]", "", e.lower()) for e in COMMON + EXALTED + SOVEREIGN), key=len, reverse=True)
SLOT_1 = (0.19, 0.893, 0.0685, 0.1)
RELIC_GRID = (0.19, 0.49, 0.622, 0.385)


def rod_name(card):
    """The rod's own name: what stands in the first brackets on its card."""
    for name in re.findall(r"\[([^\[\]]{4,34})\]", card or ""):
        if plain(name) not in ("more", "equip", "equipped"):
            return name
    return None


def power_in(text):
    """The number in "85% Power" or "94.3% Power" (without what comes after the point), or None. Older Macs
    read the % as 8, 96 or 9/6 and the point as a colon: "38.88 Power", "46:4% Power", "8596 Power"."""
    m = re.search(r"(?<![\d.,:;+])(\d{1,3})(?:\s*[.,:;]\s*\d\s?\S{0,3}|\s*(?:%\s?\S?|96|9/6))\s*P[o0]wer", text or "", re.I)
    return int(m.group(1)) if m and int(m.group(1)) <= 100 else None


def sovereign_on(slot):
    """The Sovereign enchant in front of the rod's name on the hotbar, or None. The slot is see-through, so
    the end of a quest's name can come first ("ess 1 Glimmering Crown"), and one letter may be misread."""
    words = plain(slot)
    for e in SOVEREIGN:
        name = plain(e)
        some = [name] + [name[:i] + name[i + 1:] for i in range(1, len(name))] \
            + [name[:i] + "." + name[i + 1:] for i in range(len(name) - 1)]
        if re.search("|".join(some), words[:len(name) + 14]):
            return e
    return None


def enchant_on(slot, name):
    """The enchant on the rod, from the hotbar ("Hasty Depthseeker Rod"): "" for none, None if unsure.
    A second, Cosmic one comes after it ("Blessed Glittered Seraphic Rod") and is left out."""
    words, own = plain(slot), plain(name or "")
    words = re.sub(r"^[a-z]{0,14}1", "", words)      # the slot's number, and quest text showing through before it
    end = words.rfind(own) + len(own) if len(own) >= 4 and own in words else 0
    if end and len(words) - end <= 14:              # quest text can show through after it, too
        words = words[:end]
    if len(own) > 9 and not words.endswith(own):    # the last letter can stick out of the slot
        own = own[:-1]
    if len(own) < 4 or not words.endswith(own):
        return None
    words = words[:-len(own)]
    for second in COSMIC:
        if words.endswith(plain(second)):
            words = words[:-len(plain(second))]
            break
    for known in KNOWN:                             # quest text can also show through before it
        if words.endswith(known):
            return known
    return words


def card_enchant(card):
    """What stands right above the rod's name on its card in the bag, where nothing shows
    through: letters only, "" for none, None if there is no name on it."""
    text = card or ""
    name = rod_name(text)
    if not name:
        return None
    above = text[:text.index("[%s]" % name)]
    for known in KNOWN:
        if known in plain(above):
            return known
    above = plain(re.split(r"\d", above)[-1])
    return above if len(above) > 3 else ""


def plain_relics(words, kind="enchant relic"):
    """[(x, y)] of the boxes that say just the relic's name and its weight, from the words in the inventory."""
    out = []
    for text, x, y in words:
        if re.fullmatch(r"\d+\s*kg", text.strip(), re.I):
            col = 0.2245 + round((x - 0.2445) / 0.069) * 0.069
            box = [w for w in words if abs(w[1] - col) < 0.034 and 0.005 < y - w[2] < 0.098]
            said = re.sub(r"x\d+", "", "".join(re.sub(r"\s", "", w[0].lower()) for w in sorted(box, key=lambda w: w[2])))
            if re.sub(r"[^a-z]", "", said) == plain(kind):
                out.append((col, y - 0.045))
    return out


def plain(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


class Tuning(object):
    """
    Which of the Lullaby's six modes to play next. The user's way: ten minutes of one buff, then on to
    the next (Q), round and round with ten minutes more each time. A buff about to run out goes first.
    """
    NAMES = ("Resistant", "Quickening", "Strengthening", "Fortuitous", "Prismatic", "Serenity")     # the order of Q
    WANTED = ("Resistant", "Quickening", "Fortuitous", "Prismatic")     # the user doesn't need the other two
    STEP, SOON = 600, 120

    def __init__(self, cap=7.5 * 3600):
        self.at = None                              # the mode the rod is in; None: not known yet
        self.goal, self.cap = self.STEP, cap
        self.last, self.unseen = {}, {}             # name: (seconds left, when); looks in a row without it
        self.peak, self.stuck, self.top = {}, {}, {}
        self.turned = self.gained = self.played = 0.0

    def left(self, name, now):
        s, when = self.last.get(name, (0, now))
        return max(0.0, s - (now - when))

    def seen(self, now, times, clicks):
        """The time left on each buff before the next cast, and how many beats the last reel had."""
        grew = {}
        for i, name in enumerate(self.NAMES):
            before = self.left(name, now)
            if name in times:
                # more than that was misread before, and one that was hidden may only look new
                if clicks and 4 < times[name] - before < 22 * clicks + 20 and (i == self.at or not self.unseen.get(name)):
                    grew[i] = times[name] - before
                self.last[name], self.unseen[name] = (times[name], now), 0
            elif before:                            # one look can miss it: go by the clock for a while
                self.unseen[name] = self.unseen.get(name, 0) + 1
                if self.unseen[name] >= 4:
                    self.last.pop(name)
        if grew:
            i = max(grew, key=grew.get)
            if grew.get(self.at, 0) > 0.4 * grew[i]:
                i = self.at
            self.at, self.gained, self.played = i, self.gained + grew[i], self.played + clicks
        if self.at is not None and clicks >= 5 and self.NAMES[self.at] in times:
            name, value = self.NAMES[self.at], times[self.NAMES[self.at]]
            if value > self.peak.get(name, 0) + 2:
                self.peak[name], self.stuck[name] = value, 0
            else:                                   # plenty of beats and no higher: that's as far as it goes
                self.stuck[name] = self.stuck.get(name, 0) + 1
                if self.stuck[name] >= 3 and value >= 1500:
                    self.top[name] = self.peak[name]
        return grew

    def full(self, name, now):
        return self.left(name, now) >= self.top.get(name, self.cap) - 90

    def presses(self, now):
        """How many times to press Q before the next cast."""
        if self.at is None:
            return 0
        left = [self.left(n, now) for n in self.NAMES]
        mine = [i for i, n in enumerate(self.NAMES) if n in self.WANTED]
        ahead = [i for i in ((self.at + k) % 6 for k in range(1, 6)) if i in mine]
        soon = [i for i in ahead if 0 < left[i] < self.SOON]
        if soon and (left[self.at] >= 1.5 * self.SOON or self.at not in mine):
            return (min(soon, key=lambda i: left[i]) - self.at) % 6
        while True:
            open_ = [i for i in mine if left[i] < self.goal and not self.full(self.NAMES[i], now)]
            if open_ or self.goal >= self.cap:
                break
            self.goal += self.STEP
        if self.at in open_:
            return 0
        if not open_:                               # all full: keep up the lowest
            return (min(mine, key=lambda i: left[i]) - self.at) % 6
        return next((i - self.at) % 6 for i in ahead if i in open_)

    def turn(self, n):
        self.at = (self.at + n) % 6


def buff_times(words):
    """{"Serenity": 244, ...} from [(text, x, y)]: the name of each buff with its time right under it."""
    out, clocks = {}, []
    for text, x, y in words:
        t = text.strip().replace("O", "0").replace("o", "0").replace(".", ":").replace(";", ":").replace(" ", "")
        if re.fullmatch(r"(\d{1,2}:)?\d{1,2}:\d{2}", t):
            n = 0
            for part in t.split(":"):
                n = 60 * n + int(part)
            clocks.append((n, x, y))
    for text, x, y in words:
        name = difflib.get_close_matches(plain(text), [plain(n) for n in Tuning.NAMES], 1, 0.78)
        under = [(cy - y, n) for n, cx, cy in clocks if abs(cx - x) < 0.022 and 0.02 < cy - y < 0.075]
        if name and under:
            out[next(n for n in Tuning.NAMES if plain(n) == name[0])] = min(under)[1]
    return out


PROBLEMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "problems.txt")
DONE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quests_done.json")
PLAN = os.path.join(HERE, "lineup.json")            # the app's line-up: what to do, one after the other
PLAN_AT = os.path.join(HERE, "lineup_at.json")      # how far it is, in case the game has to be opened anew
FISH = os.path.join(HERE, "fisch_fish.json")
CHAT_ICON, CHAT_BOX = (0.138, 0.055), (0.174, 0.435)
CHAT_LINE = (0.055, 0.405, 0.285, 0.06)             # where you type; empty it says "To chat click here or press / key"
CHAT_TABS = (0.0, 0.1, 0.42, 0.06)                  # "Here", "Friends", "Events", "Catches"
BOOTS = ("OLLIE!! %d BOOTS?! WHO IS LOSING ALL THESE BOOTS?!",
         "OLLIE NO! ANOTHER BOOT! I ASKED FOR SHELLS!",
         "YOU ARE LEVEL 10, OLLIE! LEVEL 10! AND YOU BRING ME BOOT NUMBER %d?!",
         "DON'T GIVE ME THOSE BIG WET EYES, OLLIE! THAT IS BOOT %d!",
         "OKAY FINE, GOOD BOY, OLLIE. NOW GO GET ANOTHER BOOT.")
OTTER = os.path.join(HERE, "otter_items.json")      # {item: how many Ollie Otter brought}
SETUPS = os.path.join(HERE, "setups.json")          # {"setups": [...], "spots": [...]}
ROD_TEST = os.path.join(HERE, "rod_test.json")     # how each rod did in the rod test
CASH = (0.84, 0.93, 0.16, 0.06)                     # your C$, bottom right
NOTHING = "price:>=999999999999"                    # a filter that must leave nothing over
RARITIES = ("trash", "common", "uncommon", "unusual", "rare", "legendary", "mythical", "exotic", "secret", "relic",
            "fragment", "gemstone", "limited", "apex", "special", "extinct")
MOST_STARS = 60                                     # at one sale; more than that means something is off
LOADING = (0.0, 0.82, 0.4, 0.14)                    # "Taking Too Long? Click Here To Skip!", bottom left
TRACKER = (0.0, 0.085, 0.36, 0.36)                  # the tracked quests, top left
FOLD = (0.314, 0.121)                               # the arrow beside them
BOARD = (0.55, 0.05, 0.44, 0.16)                    # where the leaderboard's first line stands


def count_in(text):
    """(have, need) from "... (34/100)". The slash is sometimes read as another sign."""
    m = re.search(r"\(\s*([\d,.]+)\s*[/|lI(\\]\s*([\d,.]+)\s*\)?", text)
    if not m:
        return None
    try:
        have, need = (int(re.sub(r"\D", "", g)) for g in m.groups())
    except ValueError:
        return None
    return (have, need) if 0 <= have <= need and need else None


def same_goal(got, before):
    """The ")" after a count can be read as one more digit: "(282/3001" is 282 of 300."""
    if isinstance(got, tuple) and got[1] != before[1] and str(got[1])[:-1] == str(before[1]) and got[0] <= before[1]:
        return got[0], before[1]
    return got


def rod_key(q):
    """Enough of the rod's name to know it by. Many begin with "Rod Of The"."""
    name = plain(q["rod"])
    return name[:13 if name.startswith("rodofthe") else 8]


def without_rod(q, text):
    """The text without the rod's name: "The Exalted One" is a quest, and also part of its rod's name."""
    text, rod = re.sub(r"r[o0]d[o0]f", "rodof", plain(text)), plain(q["rod"])
    return text if rod in plain(q["quest"]) else text.replace(rod, "|")      # "Requiem: Requiem of the Husk"


def pick_row(rows, q):
    """The Quest Book row of this quest. Long names wrap onto a second line, and the tracked
    quests behind the book shine through, so look for the rod's name and all the words."""
    whole, words = plain(q["quest"]), [plain(w) for w in q["quest"].split() if plain(w)]
    mine = [(i, without_rod(q, row[0])) for i, row in enumerate(rows) if rod_key(q) in plain(row[0])]
    for i, text in mine:                            # the full name on one line is the surest
        if whole in text:
            return rows[i]
    for i, text in mine:
        after = without_rod(q, rows[i + 1][0]) if i + 1 < len(rows) and rod_key(q) not in plain(rows[i + 1][0]) else ""
        if words[0] in text and all(w in text + after for w in words):
            return rows[i]
    return None


# Where the macro expects its things. Slot 1 is the rod; 6 and 9 are yours and never touched.
HOTBAR = {2: "equipment bag", 3: "quest book", 4: "gps", 5: "aurora totem", 7: "sundial totem", 8: "mystic mirror"}


LOOKALIKE = str.maketrans("\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u043c\u0442\u043a\u0456", "aeopcyxmtki")   # Cyrillic


def otter_item(line):
    """"... Extra! Your Ollie Otter caught a Driftwood at 0.6kg! (1/1)" -> "Driftwood". "" without one."""
    m = re.search(r"[o0][lt1i]{2}er\W*(?:just )?(?:caught|found|got) (?:an? )?(.{3,40}?)(?: at [\d.,]+ ?k?g?|\W*[(!]|$)", line or "", re.I)
    return m.group(1).strip(" .!,") if m else ""


def fish_named(said, fish):
    """The fish from the list whose name comes closest to what was read, as its row. None if none is close."""
    names = {plain(f[0]): f for f in fish}
    near = difflib.get_close_matches(plain(said), list(names), 1, 0.8)
    return names[near[0]] if near else None


LISTED = (0.175, 0.42, 0.6, 0.18)              # the inventory's count, the search text and the first row of boxes


def listed(words):
    """From one look at LISTED: (how many items there are, the search text, {box: what it says})."""
    n, typed, boxes = None, [], {}
    for t, x, y in sorted(words, key=lambda w: (round(w[2], 2), w[1])):
        if y < 0.483:
            m = re.search(r"([\d,.]+)\s*items?\b", t, re.I) if x < 0.45 else None
            if m and re.search(r"\d", m.group(1)):
                n = int(re.sub(r"\D", "", m.group(1)))
            elif x > 0.45:
                typed.append(t)
        else:
            i = int(round((x - fm.FIRST_ITEM[0]) / (fm.SECOND_ITEM[0] - fm.FIRST_ITEM[0])))
            boxes[i] = (boxes.get(i, "") + " " + t).strip()
    return n, " ".join(typed), boxes


def has_name(text, name):
    text = re.sub(r"\W", "", text.lower().translate(LOOKALIKE))
    return all(re.sub(r"\W", "", part) in text for part in name.lower().split())


def no_rod(text):
    """Is slot 1 empty, or taken by one of the macro's other things?"""
    return len(re.sub(r"\W", "", text)) < 4 or any(has_name(text, name) for name in HOTBAR.values())


class Night(ft.Traveler):
    home_slots = {name: slot for slot, name in HOTBAR.items()}
    debug = False
    fishing = False                                 # on the harbour deck, in the fishing loop
    enchanting = False                              # may use plain Enchant Relics (a setting in the app)
    bar_said = ""                                   # what was read last where the Power bar is
    dry = 0                                         # times in a row it found no relics for the Power Level
    charge_from = 0.0                               # filling up the Power Level didn't work: not again before this time
    stay = False                                    # fish where you stand: never walk or teleport
    mine = None                                     # unless the way back there is known: that spot
    placed = False                                  # it has looked where you put it
    folds = False                                   # the list of tracked quests isn't needed, so it stays folded in
    looks = None                                    # the direction it fishes in where you stand, in degrees
    boards = 0                                      # rounds in a row that began with the leaderboard open
    swung, dry_casts = 0, 0                         # degrees it turned away from there; casts in a row without a bite
    on_deck = False                                 # it went to the deck and nothing took it away since
    checked = False                                 # and it has lined itself up there
    spot = None                                     # a saved spot to fish at, instead of the deck
    until = None                                    # {"what": "fish", "n": 500}: when this step is over
    landed = finished = earned = 0                  # fish, quests and C$ in this step so far
    spent = 0.0                                     # seconds this step took before the game was opened anew
    began = 0.0
    selling = False                                 # you switched selling on
    sell_every, keep_over, keep = 100, 100000, ("relic",)
    unsold = 0                                      # sales in a row that didn't work
    mastery = mastery_seen = None                   # finished mastery quests, as the game counts them
    last_chance = False                             # the second try: what is skipped now is not tried again
    warned = ()                                     # spots it has said are hard to get to
    lost_ways = 0                                   # trips in a row that didn't get to the deck
    new_game = False                                # the game was just opened anew: that didn't help
    routes = {}                                     # (rod, quest) -> the saved spot you made for it
    routed = False                                  # at such a spot now
    stranded = False                                # and it couldn't get there
    moved = False                                   # it has left the deck for one
    disturbed = False                               # paused, or another app came in front

    def interrupted(self):
        r = super(Night, self).interrupted()
        if r in ("pause", "background"):
            self.disturbed, self.looking, self.zoomed, self.typed = True, None, None, None
            if r == "pause":                        # maybe you walked somewhere else. With another app in
                self.stood, self.placed = 0, False  # front nobody can
        return r

    def set_pause(self, on):
        """Pause or go on, for the app's button (sent as a signal)."""
        if self.keys.paused != on:
            self.keys.paused = on
            self.keys.pause_pressed.set()
            print("\n>> " + ("Paused." if on else "Resumed."), flush=True)

    def home(self):
        """The way to the deck. If it fails twice in a row, stop: going round in circles all
        night helps nobody."""
        if self.stay and not self.mine:
            return self.hold_rod()
        if self.stay:
            return self.back_to_mine()
        self.on_deck = self.checked = False
        ok = self.to_spot() if self.spot else super(Night, self).home()
        self.on_deck = ok
        if ok or self.interrupted():
            self.lost_ways = 0 if ok else self.lost_ways
            self.new_game = self.new_game and not ok
            return ok
        self.lost_ways += 1
        most = 1 if self.soft or self.spot else 2       # they have already tried several times
        note("   didn't get %s (%d of %d)%s" % ("to " + self.spot["name"] if self.spot else "from Merlin to the deck",
                                                self.lost_ways, most, ": " + self.why if self.why else ""))
        if self.spot and self.lost_ways >= most:
            name, self.lost_ways = self.spot["name"], 0
            if self.routed:                         # that quest can't be done anywhere else
                self.stranded = True
                return False
            note("   couldn't get to %s, fishing at the harbour instead" % name)
            problem({"rod": "Route", "quest": name}, "couldn't get there, fished at the harbour instead")
            self.spot = None
            return self.home()
        if self.lost_ways >= most and not self.new_game:
            note("   opening the game anew, that puts it back at the start")
            self.give_up(">> Rejoin needed.")
            return False
        if self.lost_ways >= most:
            self.release_all()
            self.keys.stop.set()
            note("Error: can't find the way to the deck. Stand at the water, turn on Fish where I stand, then Start")
        return ok

    # --- fishing where you stand
    def settle(self):
        """Before every round: does it know where it is, and is the game still the same?"""
        if self.stay and not self.placed and not self.interrupted():
            self.know_place()
        if not self.interrupted():
            self.new_server()

    def know_place(self):
        """You put it here with "Fish where I stand". Is the way back known? It is after you recorded a walk that
        ends here, and next to the harbour deck. Only then does it go to Merlin and come back."""
        self.placed, self.mine, self.looks, self.swung = True, None, None, 0
        if os.path.exists(STAND):                   # an older place mustn't count any more
            os.remove(STAND)
        at = self.where()
        self.hold_rod()
        if not at:
            self.looks = self.sure_heading()
            if not self.interrupted():
                note("   can't read the GPS here, so I stay put: no Merlin")
            return
        x, y, z, self.looks = at
        near = [s for s in read_json(SETUPS, {}).get("spots", []) if s.get("name") and "x" in s
                and math.hypot(s["x"] - x, s["z"] - z) < 15 and abs(s["y"] - y) < 12]
        if near:
            self.mine = dict(min(near, key=lambda s: math.hypot(s["x"] - x, s["z"] - z)))
        elif math.hypot(x - ft.RAILING[0], z - ft.RAILING[1]) < ft.WALKABLE and 125 < y < 200:
            self.mine = {"name": "your place near the harbour", "way": "walk"}
        else:
            note("   you stand at %d, %d, %d. I don't know a way back here, so no trips to Merlin. "
                 "Record the walk once on the Routes page" % (x, y, z))
            return
        back = math.radians(self.looks)             # a step further from the edge than you stood
        self.mine.update(x=round(x - 1.5 * math.sin(back), 1), y=y, z=round(z + 1.5 * math.cos(back), 1), facing=self.looks)
        try:
            with open(STAND, "w") as f:
                json.dump(self.mine, f)
        except OSError:
            pass
        note("way back known: %s" % self.mine["name"])

    def back_to_mine(self):
        """To the place where you put it, past Merlin if the boosts are due. If it can't get there, it fishes at
        the harbour: standing still all night helps nobody."""
        self.spot, self.on_deck, self.checked, ok = self.mine, False, False, False
        try:
            ok = self.to_spot()
        finally:
            self.spot = None
        if ok or self.interrupted():
            self.swung, self.viewed = 0, None
            return ok
        name, why = self.mine["name"], ": " + self.why if self.why else ""
        note("   couldn't get back to %s%s. Fishing at the harbour instead" % (name, why))
        problem({"rod": "Fish where I stand", "quest": name}, "couldn't get back there, fished at the harbour instead")
        self.stay, self.mine, self.lost_ways = False, None, 0
        return self.home()

    def new_server(self):
        """The game can move you to another server in the middle of a run. You stand in the same place afterwards,
        but both lists are open again and the camera is back to normal. True if that happened."""
        if not self.find(r"^\W*pe[o0]p[il1]e\W*$", BOARD) or self.interrupted():
            self.boards = 0
            return False
        self.boards += 1
        if self.boards > 3:                         # it can't close it, so that says nothing
            return False
        note("   the lists are open again, maybe another server: setting everything up anew")
        self.clear_view(self.folds)
        self.viewed, self.checked = None, False
        self.dry, self.charge_from = 0, 0.0         # a refill it got in the way of wasn't a failure
        if self.stay:
            if self.mine:
                self.spot, self.on_deck = self.mine, False
                try:
                    ok = self.at_spot()
                finally:
                    self.spot = None
                if not ok and not self.interrupted():
                    self.home()
            elif self.looks is not None:
                self.turn_around(self.looks)
            self.swung = 0
        return True

    def turn_around(self, want, by=None):
        """Look in that direction, and the character too: it only turns when it steps. One step back and one
        ahead, so that it ends up where it was, and never closer to the water.
        by: how far that is from where it looks now, in case the compass can't be read."""
        if self.nav_on and not self.interrupted():
            self.tap("\\")                          # the arrow keys would move Roblox's highlight instead
            self.nav_on = self.nav_confirmed = False
        ok = want is not None and self.turn_to(want % 360)
        if not ok and by and self.looking is None and not self.interrupted():
            self.press("right" if by > 0 else "left", abs(by) / float(self.turn_rate))
            ok = True
        if ok and not self.interrupted():
            self.press("s", 0.06)
            time.sleep(0.25)
            self.press("w", 0.05)
            time.sleep(0.25)
        return ok

    def look_for_water(self):
        """Nothing has bitten for three casts in a row: maybe they end up on land. Look around for the water,
        a bit further left and right each time, until something bites. On the harbour deck that isn't needed."""
        if not self.stay and (not self.spot or self.give):
            return
        base, was = self.looks if self.stay else self.spot["facing"], self.swung if self.stay else 0
        n = self.dry_casts - 3                      # at a spot it has just looked ahead again, see rejoined()
        if n < 0 or self.interrupted() or self.keys.stop.is_set():
            return
        if n < len(SWINGS):
            self.swung = SWINGS[n]
            note("   nothing bites, maybe the casts end up on land: turning %d degrees %s" % (
                abs(self.swung), "right" if self.swung > 0 else "left"))
        elif n == len(SWINGS):
            self.swung = 0
            note("   nothing bites in any direction, looking ahead again")
        else:
            return
        if not self.turn_around(None if base is None else base + self.swung, self.swung - was):
            self.swung = was

    def ended(self, how, stats=None, line=""):
        super(Night, self).ended(how, stats, line)
        if how == "no bite":
            self.dry_casts += 1
        elif how in ("caught", "lost", "missed reel"):
            self.dry_casts = 0
            if self.swung:                          # there is the water: keep looking there
                if self.stay and self.looks is not None:
                    self.looks = (self.looks + self.swung) % 360
                    if self.mine:
                        self.mine = dict(self.mine, facing=self.looks)
                elif self.spot and not self.stay:
                    self.spot = dict(self.spot, facing=(self.spot["facing"] + self.swung) % 360)
                note("   something bit, so the water is there. Staying in that direction")
                self.swung = 0

    def wait_loaded(self, limit):
        """Wait until the game has loaded, and click away its start screen."""
        began = time.time()
        end = began + limit
        while time.time() < end:
            if self.interrupted() == "stop":
                return False
            time.sleep(3)
            if self.interrupted() or not self.refresh_window():
                continue
            if self.find(r"any key", (0.25, 0.4, 0.5, 0.3)):
                self._click((0.5, 0.35))
                time.sleep(8)
            elif self.find(r"quest\s*book|equipment", (0.15, 0.82, 0.7, 0.18)) and not self.dropped():
                time.sleep(3)
                return True
            elif time.time() - began > 45:          # it can hang on a black screen
                skip = self.find(r"to+\s*long\W|to\s*skip", (0, 0.8, 0.4, 0.15))
                if skip:
                    note("   the loading screen hangs, skipping it")
                    self._click(skip[1:])
                    time.sleep(3)
        return False

    def dropped(self):
        return self.find(r"disconnected|error code|reconnect", (0.25, 0.25, 0.5, 0.5))

    def give_up(self, last_words):
        """End the run with a line the app understands."""
        self.release_all()
        self.keys.stop.set()
        note(last_words)

    # --- small things
    def type_in(self, spot, text, clear=24, box=None):
        """Click the right end of a search box, empty it and type. False if stopped.
        With `box`, reads the text back and types it again if letters got lost."""
        for hold in (0.06, 0.09, 0.14):
            if not self._type_in(spot, text, clear if hold < 0.09 else 40, hold):
                return False
            if not box or not text or self.interrupted():
                return True
            got = plain(self.text(box))
            if re.fullmatch(plain(text) + "[li1]?", got):   # the cursor can look like an l
                return True
            if self.debug:
                print("   typed %r, reads %r" % (text, got), flush=True)
        return False

    def _type_in(self, spot, text, clear, hold):
        self._click(spot)
        time.sleep(0.3)
        self._click(spot)                           # letters typed without the cursor move the character
        time.sleep(0.2)
        for _ in range(3):                          # the click can land before the last letters
            self.tap(124, 0.05)                     # right arrow
        for key in ["delete"] * clear + ["space" if ch == " " else ch for ch in text.lower()]:
            if self.interrupted():
                return False
            if key in fm.MAC_KEYCODES:
                self.tap(key, hold)
        time.sleep(0.8)
        return True

    def text(self, area, zoom=2):
        return " ".join(w[0] for w in self.read(area, zoom))

    def scroll(self, spot, lines):
        if not self.gate():
            return
        x, y, w, h = self.win
        self.mouse.position = (x + w * spot[0], y + h * spot[1])
        time.sleep(0.05)
        for _ in range(abs(lines)):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateScrollWheelEvent(
                None, Quartz.kCGScrollEventUnitLine, 1, 1 if lines > 0 else -1))
            time.sleep(0.05)
        time.sleep(0.5)

    def rejoined(self):
        """If the game says Disconnected, press Reconnect (it goes back to the same private
        server), wait until it has loaded and go back to the fishing spot. True if it did."""
        if self.interrupted() or not self.dropped():
            if self.fishing and not self.nav_on and not self.interrupted():
                self.checked = False
                if not self.aim():                  # no bite: maybe it got moved off the deck
                    self.home()
            return False
        note("   the game disconnected, reconnecting")
        self.on_deck = self.checked = False
        self.release_all()
        missing = 0
        for attempt in range(20):                   # the internet may be away for a while
            words = " ".join(w[0] for w in self.read((0.25, 0.25, 0.5, 0.5)))
            if re.search(r"different device|another device|\b273\b", words, re.I):
                self.give_up("Error: you joined Fisch on another device, so I stopped here")
                return False                        # never throw you out of the game over there
            button = self.find(r"^\W*reconnect\W*$", (0.25, 0.25, 0.5, 0.5))
            if button:
                self._click(button[1:])
            else:
                missing += self.dropped() is not None
                if missing >= 2:                    # a message without that button: only joining anew helps
                    self.give_up(">> Rejoin needed.")
                    return False
            end = time.time() + (90 if button else 15)
            skipped = 0
            while time.time() < end:
                if self.interrupted() == "stop":
                    return False
                time.sleep(3)
                if self.interrupted():
                    continue
                if self.find(r"any key", (0.25, 0.4, 0.5, 0.3)):
                    self._click((0.5, 0.35))
                    time.sleep(8)
                elif self.find(r"quest\s*book|equipment", (0.15, 0.82, 0.7, 0.18)) and not self.dropped():
                    time.sleep(3)
                    if self.stay and not self.mine:
                        self.give_up("Error: back in the game, but not at your spot. Stand at the water, then Start")
                        return False
                    self.daily_reward()
                    ok = self.home() or self.home()
                    note("   back in the game%s" % ("" if ok else ", but not at the fishing spot"))
                    return True
                elif time.time() > end - 60 and self.dropped():
                    break                           # still no connection: press it again
                elif time.time() > end - 45 and skipped < 2:
                    skip = self.find(r"too\s*long|to\s*skip", LOADING)
                    if skip:                        # the loading screen hangs: press its skip line
                        self._click(skip[1:])
                        skipped += 1
            if self.find(r"too\s*long|to\s*skip", LOADING):
                self.give_up(">> Rejoin needed.")   # still black: only leaving and joining anew helps
                return False
            time.sleep(min(60, 5 * attempt))
        note("   couldn't reconnect")
        return False

    def ready(self):
        """Right window size, nothing in the way. Called before every menu."""
        told = False
        while self.interrupted() in ("background", "pause"):    # you're using the Mac: wait
            if not told:
                note("   waiting until Roblox is in front again")
                told = True
            time.sleep(1.0)
        if fm.roblox_in_front():
            fm.standard_window()
        self.refresh_window()
        self.rejoined()
        self.tap("enter")                           # leaves a search box that still has the cursor
        time.sleep(0.2)
        if self.inventory_open():
            self._click(fm.CLOSE_BTN)
            time.sleep(0.6)
        self.dismiss()
        return self.hold_rod()

    def put_away(self):
        """Leave any menu and hold the rod."""
        self.tap("enter")
        time.sleep(0.2)
        if self.inventory_open():
            self._click(fm.CLOSE_BTN)
            time.sleep(0.6)
        return self.hold_rod()

    def dismiss(self):
        """Close a notice such as "You have reached the maximum number of Treasure Maps"."""
        for _ in range(3):                          # the list of changes after an update can miss a click
            hit = self.find(r"^\W*dismiss\W*$", (0.7, 0.3, 0.3, 0.5))
            if not hit or self.interrupted():
                return
            self._click(hit[1:])
            x, y, w, h = self.win
            self.mouse.position = (x + w * 0.5, y + h * 0.45)     # the pointer would cover the word
            time.sleep(0.8)

    def clear_view(self, quests_too=True):
        """Close the leaderboard and fold in the list of tracked quests. Both are open after joining."""
        def aside():                                # the pointer would cover what is read
            x, y, w, h = self.win
            self.mouse.position = (x + w * 0.5, y + h * 0.45)
            time.sleep(0.8)
        for go in range(2):
            board = self.find(r"^\W*pe[o0]p[il1]e\W*$", BOARD) if not self.interrupted() else None
            if not board:
                break
            if go:
                self.tap(48)                        # Tab: Roblox's own key for it
            else:
                self._click((board[1] - 0.016, board[2] - 0.022))
            aside()
        def listed():
            return sum(bool(re.search(r"\d\s*/\s*\d+\W*$|^\W*(catch|obtain)\b", w[0], re.I)) for w in self.read(TRACKER, 2))
        if quests_too and not self.interrupted() and listed() >= 3:
            self._click(FOLD)
            aside()
            if not self.interrupted() and listed() >= 3:
                note("   the quest list doesn't fold in")

    def daily_reward(self):
        """The first time you join each day, a window with a free reward covers the game. Claim it."""
        for _ in range(3):
            words = self.read((0.27, 0.2, 0.47, 0.55), 2)
            if self.interrupted() or not any(re.search(r"daily\s*reward", t, re.I) for t, _, _ in words):
                return
            free = [(x, y) for t, x, y in words if re.fullmatch(r"\W*claim\W*[jl1i]?\W*", t, re.I)]
            if not free:
                return
            note("   claiming the daily reward")
            at = min(free, key=lambda p: (p[1] > 0.6, p))       # day 14 has a grey button of its own
            self.point_at(at)
            time.sleep(0.3)
            if self.gate():
                self.hold(True)
                time.sleep(0.2)
                self.hold(False)
            time.sleep(2.0)

    def open_bag(self):
        self.ready()
        for _ in range(3):
            if self.find(r"unlocked|^baits", (0.17, 0.2, 0.66, 0.1)):
                return True
            self.tap("2", 0.05)
            time.sleep(1.5)
        return self.find(r"unlocked|^baits", (0.17, 0.2, 0.66, 0.1)) is not None

    def open_book(self):
        if self.find(r"quest book", (0.05, 0.05, 0.3, 0.12)):
            return True
        self.ready()
        for _ in range(3):
            if self.find(r"quest book", (0.05, 0.05, 0.3, 0.12)):
                return True
            self.tap("3", 0.05)
            time.sleep(1.5)
        return self.find(r"quest book", (0.05, 0.05, 0.3, 0.12)) is not None

    # --- the steps
    def show_rod(self, q):
        """Equipment Bag open with this rod's card first. Returns the card's text."""
        if not self.open_bag():
            return None
        back = self.find(r"\bback\b", (0.55, 0.24, 0.15, 0.08))
        if back:                                    # a mastery list is still open
            self._click(back[1:])
            time.sleep(1.0)
        if not self.type_in(ROD_SEARCH, q.get("find", q["rod"]), box=(0.48, 0.205, 0.215, 0.05)):
            return None
        card = self.text(ROD_CARD)
        for _ in range(2):                          # the list can be set to small tiles, without Equip on them
            if "equip" in plain(card) or plain(q.get("find", q["rod"])) not in plain(card) or self.interrupted():
                break
            self._click(ROD_VIEW)
            time.sleep(1.0)
            card = self.text(ROD_CARD)
        if self.debug:
            print("   card %r" % card, flush=True)
        return card if plain(q.get("find", q["rod"])) in plain(card) else None

    def rods(self, quests):
        """Read the card of every rod in the queue in one go."""
        self.open_bag()
        for name in dict.fromkeys(q.get("find", q["rod"]) for q in quests):
            if self.interrupted() == "stop":
                break
            self.type_in(ROD_SEARCH, name, box=(0.48, 0.205, 0.215, 0.05))
            note("%-14s %s" % (name, self.text(ROD_CARD)[:170]))
        self.put_away()

    # --- enchanting
    def see_favourites(self, show):
        """Turn the inventory's Favourites view (starred things) on or off. Returns whether it was on, or None if it can't tell."""
        def on():
            x, y, w, h = self.win
            shot, _ = self.scr.grab(x + w * 0.848, y + h * 0.479, w * 0.012, h * 0.012)
            rgb, n = shot.rgb, shot.size.width * shot.size.height
            r, g, b = (sum(rgb[i::3]) / float(n) for i in range(3))
            return True if g > max(r, b) + 35 else False if max(r, g, b) - min(r, g, b) < 25 and g > 110 else None
        was = on()
        if was is not None and was != show:
            self._click((0.861, 0.485))
            time.sleep(0.8)
            if on() != show:
                return None
        return was

    def open_items(self):
        """Open the inventory and make sure the Enchant Rod button is there."""
        for _ in range(3):
            if self.inventory_open() and self.find(r"ench\w{2,5}\s*rod", (0.3, 0.33, 0.2, 0.12)):
                return True
            if self.inventory_open() and self.enchant_button():
                return True                         # it was only hidden by a label
            self.tap("g", 0.05)
            time.sleep(1.5)
        return False

    def open_list(self):
        """Open the inventory only to search in it. Not open_items(): that one also wants to read the Enchant Rod
        button, and right after a talk with the Angler his last words are lying over it."""
        for _ in range(3):
            if self.inventory_open():
                return True
            if self.interrupted():
                return False
            self.tap("g", 0.05)
            for _ in range(8):
                time.sleep(0.25)
                if self.inventory_open():
                    time.sleep(0.5)
                    return True
        return False

    def enchant_button(self):
        """Where the inventory's Enchant Rod button is, or None. The price label of the box under the pointer
        stays after a click and can lie right over the button, so the pointer goes off the grid first."""
        self.point_at((0.9, 0.75))
        for _ in range(3):                          # a letter can be misread, and the label takes a moment to go
            time.sleep(0.4)
            button = self.find(r"^\W*(?:enchant|ench\w{2,5})\s*rod\W*$", (0.3, 0.33, 0.24, 0.12))
            if button or self.interrupted():
                break
        return button if button and 0.34 < button[1] < 0.43 else None       # Sell All is right next to it

    def pick_relic(self, kind="enchant relic"):
        """Take a plain relic of this kind, starred or not. The inventory stays open."""
        price = RELICS.get(kind)
        if not price or not self.open_items():
            return False
        self.see_favourites(True)                   # most of the plain ones are starred
        self._search(kind.split()[0], 0.08)         # one word: fewer letters to lose
        time.sleep(0.6)
        self.scroll((0.5, 0.7), -60)                # the plain ones are light, so at the end
        time.sleep(0.8)
        boxes, tips = 0, []
        for turn in range(3):
            self.point_at((0.9, 0.75))              # off the grid: the price label hides other boxes
            time.sleep(0.5)
            words = self.read(RELIC_GRID, 2)
            boxes = max(boxes, sum(1 for w in words if re.search(r"\dkg", w[0], re.I)))
            for x, y in plain_relics(words, kind):
                if self.interrupted() or not self.gate():
                    return False
                self.point_at((x, y))
                time.sleep(0.5)                     # mutations can be dark on dark: the price tells
                for zoom in (2, 3):
                    tip = " ".join(t for t, _, _ in self.read((x - 0.07, y - 0.15, 0.14, 0.12), zoom))
                    right = re.search(r"pr[il1]ce\W*%s\b" % price, tip, re.I)
                    if right:
                        break
                tips.append(tip[-30:])
                if right:
                    self._click((x, y))
                    time.sleep(0.9)
                    return self.relic_held()
            self.scroll((0.5, 0.7), 4)              # maybe it was cut off at the edge
            time.sleep(0.6)
        note("   found no plain %s (%d boxes, labels %s)" % (kind.title(), boxes, tips[-3:]))
        return False

    # --- the hotbar
    def drag(self, a, b):
        """Drag something from one spot to another. If it is interrupted, it goes back."""
        if not self.gate():
            return False
        x, y, w, h = self.win
        def to(spot):
            self.mouse.position = (x + w * spot[0], y + h * spot[1])
            time.sleep(0.03)
            self.mouse.move(1, 0)
        to(a)
        time.sleep(0.3)
        self.hold(True)
        time.sleep(0.3)
        ok = self.holding
        for i in range(1, 9):
            ok = ok and not self.interrupted()
            to([p + (q - p) * i / 8.0 for p, q in zip(a, b)] if ok else a)
            time.sleep(0.04)
        time.sleep(0.4)
        self.hold(False)
        time.sleep(0.8)
        return ok

    @staticmethod
    def slot_spot(slot):
        return fm.ROD_SLOT[0] + (slot - 0.5) * fm.SLOT_STEP, 0.945

    def slot_texts(self):
        """{slot: words}, the whole hotbar in one look. Only words in the middle of a slot count: with
        a slot empty and the inventory closed, the game moves the others together, half a slot over."""
        out = dict.fromkeys(range(1, 10), "")
        for t, x, _ in self.read((0.187, 0.905, 9 * fm.SLOT_STEP, 0.09), 2):
            at = (x - fm.ROD_SLOT[0]) / fm.SLOT_STEP + 0.5
            slot = int(round(at))
            if slot in out and abs(at - slot) < 0.27:
                out[slot] += " " + t
        return out

    def misplaced(self, rod=None):
        """The hotbar slots that don't hold what the macro expects there. A slot counts only if it
        reads wrong several times, because fish and bright water behind it can spoil a look."""
        def bad(slot, name, text):
            return no_rod(text) if slot == 1 else not has_name(text, name)
        wrong, end = dict(HOTBAR), time.time() + 6
        if rod:
            wrong[1] = rod
        while wrong and not self.interrupted():
            texts = self.slot_texts()
            wrong = {s: name for s, name in wrong.items() if bad(s, name, texts[s])}
            if not wrong or sum(len(t) > 3 for t in texts.values()) >= 5 or time.time() > end:
                break
            time.sleep(0.5)                         # it is hidden while a fish is on the line
        for look in range(2):
            if wrong and look:
                time.sleep(0.5)
            wrong = {s: name for s, name in wrong.items() if not has_name(self.slot_text(s), name)}
        return wrong

    def set_hotbar(self, rod=None):
        """Put the macro's things back in their places in the hotbar. True if all are there.
        `rod` is looked for only if there is no rod in slot 1."""
        self.ready()
        self.daily_reward()
        if not self.misplaced(rod) or self.interrupted():
            return not self.interrupted()
        self.leave_seat()
        for _ in range(3):
            if self.inventory_open() or self.interrupted():
                break
            self.tap("g", 0.05)
            time.sleep(1.5)
        if not self.inventory_open():
            note("   the inventory didn't open, so the hotbar stays as it is")
            return False
        wrong = self.misplaced(rod)                 # the hotbar is always in sight now
        if wrong:
            note("   putting back in the hotbar: %s" % ", ".join("%s (%d)" % (wrong[s], s) for s in sorted(wrong)))
            self.see_favourites(True)               # starred things are hidden otherwise
        for _ in range(3):
            for slot, name in sorted(wrong.items()):
                if self.interrupted():
                    break
                texts = self.slot_texts()
                if has_name(texts[slot], name):
                    continue
                at = next((s for s in texts if s != slot and has_name(texts[s], name)), None)
                if at:                              # the two change places
                    self.drag(self.slot_spot(at), self.slot_spot(slot))
                elif self.find_tile(name):
                    self.drag(fm.FIRST_ITEM, self.slot_spot(slot))
                elif slot == 1:                     # another rod is on: the quest's rod is put on later
                    rod = None
            if not wrong or self.interrupted():
                break
            wrong = self.misplaced(rod)
        self.slots, self.known_slots = {}, {}
        self.put_away()
        note("   the hotbar is ready" if not wrong else
             "   couldn't put in the hotbar: %s" % ", ".join("%s (%d)" % (wrong[s], s) for s in sorted(wrong)))
        return not wrong

    def find_tile(self, name):
        """Search the open inventory for an item. True if the first box is it."""
        for hold in (0.05, 0.11):
            self._search(name, hold)
            if has_name(" ".join(w[0] for w in self.read((0.185, 0.485, 0.082, 0.115), 2)), name):
                return True
        return False

    def point_at(self, spot):
        if self.gate():
            x, y, w, h = self.win
            self.mouse.position = (x + w * spot[0], y + h * spot[1])
            time.sleep(0.05)
            self.mouse.move(1, 0)

    def relic_held(self):
        return self.find(r"keep\w{1,4}\s*al[tl]|bring to the", (0.3, 0.815, 0.4, 0.06)) is not None

    def items(self):
        """How many items the inventory lists for this search."""
        m = re.search(r"([\d,.]+)\s*items?\b", self.text((0.175, 0.435, 0.21, 0.04)), re.I)
        return int(re.sub(r"\D", "", m.group(1))) if m else None

    def use_relic(self, name, again=3):
        """Enchant the rod with the relic in hand. True once the relic is gone."""
        had, was = self.items(), self.text(SLOT_1)
        button = self.enchant_button()
        if not button:
            return False
        self._click(button[1:])
        go = None
        for _ in range(8):
            time.sleep(0.4)
            go = self.find(r"^\W*confirm\W*$", (0.5, 0.63, 0.15, 0.09))
            if go or self.interrupted():
                break
        if not go or not re.search(r"your rod|must be hold", self.text((0.2, 0.55, 0.6, 0.14), 1), re.I):
            return False
        self._click(go[1:])
        for turn in range(10):
            time.sleep(0.4)
            if self.interrupted():
                return False
            okay = self.find(r"^\W*okay\W*$", BOX)
            if okay:                                # "The Altar is still recharging..."
                self._click(okay[1:])
                time.sleep(3.0)
                if again:
                    return self.use_relic(name, again - 1)
                break
            go = self.find(r"enchant fishing rod", (0.33, 0.6, 0.19, 0.08))
            if go:                                  # the first time it asks once more, and names the rod
                said = plain(self.text((0.32, 0.38, 0.36, 0.08)))      # long names take two lines
                if "abouttoenchant" not in said or not all(plain(w) in said for w in name.split()):
                    note("   it would enchant something else: %s" % said[:80])
                    self.press_cancel()
                    return False
                self._click(go[1:])
                time.sleep(0.8)
                continue
            now = self.items()
            if had and now == had - 1 or (enchant_on(self.text(SLOT_1), name) not in (None, enchant_on(was, name))):
                time.sleep(1.0)                     # the name on the hotbar follows a moment later
                return True
        self.press_cancel()
        self.put_away()                             # the first time it can take until the bag is closed
        for _ in range(6):
            time.sleep(1.0)
            if enchant_on(self.text(SLOT_1), name) not in (None, enchant_on(was, name)):
                return True
        return False

    def power(self):
        """The rod's Power Level, read twice alike. None if it has none, or it can't be read."""
        seen = []
        for i in range(7):
            area, zoom = POWER_LOOKS[i % len(POWER_LOOKS)]
            self.bar_said = " ".join(t for t, _, _ in self.read(area, zoom))
            now = power_in(self.bar_said)
            if now is not None:
                if now in seen:
                    return now
                seen.append(now)
            if self.interrupted() or i >= 3 and not seen and "wer" not in self.bar_said.lower():
                break                               # no such bar
            time.sleep(0.3)
        return None

    def charge(self):
        """Use the relic in hand for the rod's Power Level. True if the game says it went up, False if it
        should be tried again (the altar needs a few seconds each time), None if something is not as expected."""
        button = self.enchant_button()
        if not button:
            if not self.interrupted():
                self.charge_why = "can't find the Enchant Rod button"
                note("   " + self.charge_why)
            return None
        if not sovereign_on(self.text(SLOT_1)) and not sovereign_on(self.text(SLOT_1, 3)):
            self.charge_why = "can't read the rod's enchant"
            note("   can't read the rod's enchant, so no relic is used")
            return None                             # on any other rod the relic would change the enchant
        self._click(button[1:])
        go = None
        for _ in range(8):
            time.sleep(0.4)
            go = self.find(r"^\W*confirm\W*$", BOX)
            if go or self.interrupted():
                break
        for _ in range(12):                         # the last relic's message has to be gone first
            if not go or self.interrupted():
                self.charge_why = "the game didn't ask to confirm"
                return None
            if not self.refilled():
                break
            time.sleep(0.5)
        self._click(go[1:])
        said, quiet = [], 0
        for look in range(12):
            time.sleep(0.4)
            if self.interrupted():
                return None
            if self.refilled():                     # first of all: it fades, and an old Mac reads slowly
                return True
            said.append(self.says)
            words = self.read(BOX)                  # one look for all the game's questions
            hit = lambda pattern: next((w for w in words if re.search(pattern, w[0], re.I)), None)
            okay, more = hit(r"^\W*okay\W*$"), hit(r"enchant fishing rod")
            if okay:                                # "The Altar is still recharging...", or no relic in hand
                self.charge_why = "the game said: " + " ".join(w[0] for w in words if not re.search(r"okay", w[0], re.I))[:70]
                self._click(okay[1:])
                time.sleep(2.0)
                return False
            if more:                                # the first time it asks once more
                self._click(more[1:])
                quiet = 0
            elif hit(r"^\W*confirm\W*$"):          # the click got lost
                if look in (3, 7):
                    self._click(go[1:])
                quiet = 0
            else:
                quiet += 1
                if quiet >= 4:                      # no question and no complaint: it was used. The bar decides later
                    if not self.told:
                        self.told = True
                        note("   didn't see the refill message, going by the power bar (saw %s)" % [t[:60] for t in said[-4:]])
                    return True
        return None

    told = False
    says = charge_why = ""

    def refilled(self):
        """True while the game says "Successfully refilled the Power Level for ... by 5%!"."""
        self.says = self.text(SAYS)
        return re.search(r"succ?es+f\w*\W*re\w{2,6}d|re\w{2,6}d\W*the\W*p\w{3,4}\b|p[o0]w\w{1,3}\W*l[eo]v", self.says, re.I) is not None

    bare, bare_until = 0, 0.0                       # rounds in a row without a Power Level; not looking before then

    def recharge(self):
        """Fill up the rod's Power Level with plain Enchant Relics, if it has one and it is low."""
        if not self.enchanting or self.interrupted() or time.time() < max(self.bare_until, self.charge_from):
            return
        self.hold_rod()
        power, name = None, None
        for look in range(4):                       # right after a catch things are still fading in
            if power is None:
                power = self.power()
            if power is not None and power > POWER_LOW:
                return
            name = name or sovereign_on(self.text(SLOT_1)) or sovereign_on(self.text(SLOT_1, 3))
            if (power is not None and name) or self.interrupted() or (look and power is None and not name):
                break                               # after two looks: no such enchant on this rod
            time.sleep(0.7)
        if power is None and not name and not self.interrupted():
            self.bare += 1
            if self.bare >= 3:                      # three rounds in a row: this rod has no such enchant. Reading that
                self.bare, self.bare_until = 2, time.time() + 1800      # takes an old Mac ten seconds every time
        else:
            self.bare = 0
        if power is None or not name:
            if power is not None or name:
                note("   can't tell if it needs filling up (power %s, enchant %s, bar %r)" % (power, name, self.bar_said[-40:]))
            return
        note("   %s is at %d%% power, filling it up" % (name, power))
        start, used, none, self.charge_why = power, 0, False, ""         # none: no relics left
        for turn in range(20):                      # as long as it goes up: the message can be missed
            left, missed = (100 - power) // POWER_EACH, 0
            if left <= 0:
                break
            if not self.open_items():
                self.charge_why = "the inventory didn't open"
                break
            was_on = self.see_favourites(True)
            while left > 0 and missed < 5 and not self.interrupted():
                if not self.relic_held() and not self.pick_relic():
                    self.put_away()                 # look once more with the bag newly opened
                    if self.interrupted() or not self.open_items() or not self.pick_relic():
                        none = True
                        break
                done = self.charge()
                if done:
                    left, used, missed = left - 1, used + 1, 0
                    time.sleep(3.0)                 # the altar has to recharge
                elif done is None:
                    self.press_cancel()
                    missed = 5
                else:
                    missed += 1
            if was_on is False:
                self.see_favourites(False)
            self.put_away()
            if self.interrupted():
                return
            now = self.power()
            if now is None or now <= power:
                break
            power = now
            used = max(used, (power - start) // POWER_EACH)
            if none:
                break
        note("   power now %d%% (%d relics)" % (power, used))
        if power > start:
            self.dry, self.charge_from = 0, 0.0
            return
        # Something was in the way, or there are no relics left. Never give up for good: without power the
        # enchant does nothing. But a try takes two minutes, so wait longer each time.
        rest = CHARGE_AGAIN[min(self.dry, len(CHARGE_AGAIN) - 1)]
        self.dry, self.charge_from = self.dry + 1, time.time() + rest * 60
        self.viewed = None                          # whatever it was, it may have moved the camera too
        note("   the refill didn't work (%s), trying again in %d minutes" % (
            "no plain Enchant Relic found" if none else self.charge_why or "the power bar didn't go up", rest))

    def press_cancel(self):
        hit = self.find(r"^\W*cancel\W*$", (0.35, 0.6, 0.32, 0.12))
        if hit:
            self._click(hit[1:])
            time.sleep(0.8)

    def enchant(self, q, card):
        """Use relics until the rod has one of the quest's enchants. Returns what is on it.
        Plain Enchant Relics first. Exalted ones only if those don't do it and the quest wants one of theirs."""
        name, want = rod_name(card), {plain(e) for e in q["enchant"]}
        common, exalted = {plain(e) for e in COMMON}, {plain(e) for e in EXALTED}
        noise = None                                # letters on the hotbar that aren't an enchant
        mine = {}                                   # what this macro put on each rod: it may replace that
        try:
            with open(ENCHANTS_PATH) as f:
                mine = {k: v for k, v in dict(json.load(f)).get("mine", {}).items() if isinstance(v, str)}
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        for _ in range(8):                          # the hotbar shows the last rod for a moment
            for zoom in (2, 3):
                slot = self.text(SLOT_1, zoom)
                have = enchant_on(slot, name)
                if have is not None:
                    break
            if have is not None or self.interrupted():
                break
            time.sleep(0.7)
        if have and have not in KNOWN and card_enchant(card) == "":
            note("   no enchant on the rod's card, so %r on the hotbar is something else" % have)
            have, noise = "", have
        if have is None:
            note("   can't read this rod's enchant on the hotbar (%r, rod %s), so no enchanting" % (slot[-40:], name))
        if have is None or have in want or not want & (common | exalted):
            return have
        spare = {plain(e) for e in q.get("replace", ())}        # good ones you said may go
        if have and have not in common | spare and have != mine.get(name):
            note("   keeping %s on it, too good to replace" % have)
            return have
        if not self.open_items():
            note("   the inventory didn't open, so no enchanting")
            self.put_away()
            return have
        kinds = (["enchant relic"] if want & common else []) + (["exalted relic"] if want & exalted else [])
        was_on, used, holding = self.see_favourites(True), 0, None
        while kinds and used < q.get("relics", MOST_RELICS) and have is not None and have not in want and self.interrupted() != "stop":
            if kinds[0] == "enchant relic" and len(kinds) > 1 and used >= PLAIN_FIRST:
                kinds.pop(0)
            if (holding != kinds[0] or not self.relic_held()) and not self.pick_relic(kinds[0]):
                if self.interrupted() != "stop":
                    kinds.pop(0)                    # none left of these
                continue
            holding = kinds[0]
            if not self.use_relic(name):
                note("   the enchant window didn't come up as expected, leaving it")
                self.press_cancel()
                break
            before, have = have, enchant_on(self.text(SLOT_1), name)
            if have and have == noise:
                have = ""
            if have == "" and before == "":
                note("   the relic did nothing")
                break
            used += 1
            if have:
                mine[name] = have
                with open(ENCHANTS_PATH, "w") as f:
                    json.dump({"mine": mine}, f)
            note("   enchanted: %s (%s %d)" % (have or "not readable", kinds[0], used))
        if was_on is False:
            self.see_favourites(False)
        self.put_away()
        return have

    def equip(self, q):
        """Put on the rod and bait. Returns the rod card's text (it names the enchant)."""
        self.bare, self.bare_until = 0, 0.0
        card = self.show_rod(q)
        if card is None:
            note("   can't find the rod %s in the bag" % q["rod"])
            return None
        for turn in range(4):                       # the card says [Equipped] once it is on
            if self.find(r"equipped", ROD_CARD) or self.interrupted():
                break
            self._click((self.find(EQUIP, ROD_CARD) or (0,) + ROD_EQUIP)[1:])
            time.sleep(1.2)
        else:
            note("   couldn't put on the %s" % q["rod"])
            self.put_away()
            return None
        bait = q.get("bait")
        if bait and self.type_in(BAIT_SEARCH, bait):
            if plain(bait) in plain(self.text(BAIT_CARD)):
                go = self.find(EQUIP, BAIT_CARD)
                if go:
                    self._click(go[1:])
                    time.sleep(1.0)
            else:
                note("   no %s bait, keeping the current one" % bait)
        self.put_away()
        if no_rod(self.slot_texts()[1]) and not self.interrupted():
            self.set_hotbar(q.get("find", q["rod"]))
        return card

    def tracked(self, q, seconds=5):
        """(have, need) from the tracked quests at the top left, without opening anything.
        None if this quest isn't shown there."""
        end = time.time() + seconds
        while not self.interrupted():
            lines = [w[0] for w in sorted(self.read(TRACKER, 2), key=lambda w: w[2])]
            self.all_quests(lines)
            for i, line in enumerate(lines):
                if plain(q["quest"])[:12] in without_rod(q, line) and rod_key(q) in plain(line):
                    got = count_in(" ".join(lines[i + 1:i + 3]))
                    if got:
                        return got
            if time.time() >= end:
                break
            time.sleep(0.4)
        return None

    def all_quests(self, lines):
        """The game's own count of your finished mastery quests, if that quest is tracked too:
        "Complete two thirds of all other mastery quests! (93/98)". Told once two looks agree."""
        for i, line in enumerate(lines):
            if "masteryquests" in plain(line):
                got = count_in(" ".join(lines[i:i + 2]))
                have = got[0] if got and got[0] <= 98 else None     # the 98 itself is often misread: "(93/93)"
                if have is not None and have == self.mastery_seen and have != self.mastery:
                    self.mastery = have
                    note("   mastery quests: %d done" % have)
                self.mastery_seen = have
                return

    def progress(self, q, track=False, stay=False):
        """(have, need) from the Quest Book, "done" if the quest is no longer listed, or None."""
        got, name, row, looked = None, plain(q["quest"])[:14], None, 0
        if self.open_book():
            for term in (q.get("book", q["quest"]), q.get("find", q["rod"])):
                if not self.type_in(BOOK_SEARCH, term, box=(0.085, 0.165, 0.25, 0.055)):
                    continue
                looked += 1
                for _ in range(3):                  # the list can take a moment to filter
                    rows = self.read(BOOK_LIST, 2)
                    row = pick_row(rows, q)
                    if row or self.interrupted():
                        break
                    time.sleep(0.6)
                if self.debug:
                    print("   rows %s" % [w[0] for w in rows][:12], flush=True)
                if row:
                    break
        if row:
            self._click(row[1:])
            time.sleep(1.0)
            for _ in range(3):
                page = self.text(BOOK_PAGE)
                if name[:10] in without_rod(q, page) and rod_key(q) in plain(page):
                    got = count_in(page)
                    if not got and re.search(r"claim\s*your\s*reward", page, re.I):
                        got = "done"                # one catch can count for several: 25067 of 25000
                    if got:
                        break
                time.sleep(0.7)
            if self.debug and not got:
                print("   page %r" % page[:160], flush=True)
            if track:
                button = self.find(r"^\W*track\W*$", (0.6, 0.72, 0.36, 0.18))
                if button:
                    self._click(button[1:])
                    time.sleep(0.6)
        elif looked == 2 and not self.interrupted() and self.find(r"quest book", (0.05, 0.05, 0.3, 0.12)):
            got = "done"                            # finished quests leave the book
        if not stay:
            self.type_in(BOOK_SEARCH, "")
            self.put_away()
        return got

    def claim(self, q):
        """Press every [Claim] in the rod's mastery list. Returns how many were pressed."""
        if self.show_rod(q) is None:
            return 0
        self._click(CROWN)
        time.sleep(1.5)
        pressed = 0
        for turn in range(6):
            hit = self.find(CLAIM, MASTERY_LIST)
            if hit:
                self._click((min(hit[1], 0.405), hit[2]))
                pressed += 1
                time.sleep(2.0)
                continue
            if turn >= 4 or self.interrupted():
                break
            self.scroll((0.5, 0.5), -3)
        self.scroll((0.5, 0.5), 20)
        hit = self.find(CLAIM, MASTERY_LIST)   # the Completion Reward is at the top
        if hit:
            self._click((min(hit[1], 0.405), hit[2]))
            pressed += 1
            time.sleep(2.0)
        back = self.find(r"\bback\b", (0.55, 0.24, 0.15, 0.08))
        if back:
            self._click(back[1:])
            time.sleep(0.8)
        self.put_away()
        return pressed

    def to_water(self):
        """Go to the fishing spot, unless it is already on the deck."""
        self.ready()
        if self.stay:
            return self.hold_rod()
        self.set_zoom()
        if self.soft and not self.on_deck and not self.spot and self.elsewhere():
            note("   not at the deck, going there with the Mystic Mirror")
            return self.home()
        self.on_deck = self.checked = self.at_spot() if self.spot else self.to_railing()
        return self.on_deck or self.home()

    def elsewhere(self):
        return self.on_foot(self.elsewhere_)

    def elsewhere_(self):
        """Is it plainly not on the deck? Reading the numbers takes long on an older Mac, and at the
        railing it only believes numbers that fit there. So first a look without any expectations."""
        if not (self.hold_slot("gps") or self.take("gps")):
            return False
        was = None
        for _ in range(4):
            if self.interrupted() == "stop":
                return False
            pos = self.soft_gps(None, -3000, 4000)
            if pos and was and math.dist(pos[:3], was[:3]) < 8:
                return math.hypot(abs(pos[0]) + ft.RAILING[0], abs(pos[2]) + ft.RAILING[1]) > 80 \
                    or abs(pos[1] - 131) > 40        # without the signs: a minus is easily missed
            was = pos or was
            if not pos:
                self.press("right", 0.12)
                time.sleep(0.3)
        return False

    # --- saved spots
    def at_spot(self):
        ok = self.on_foot(self.at_spot_)
        self.stood = time.time() if ok else self.stood      # unreadable numbers don't mean it moved
        return ok

    def at_spot_(self):
        """Already there? Then take the last steps. Reads the GPS without guessing where it is."""
        s = self.spot
        low, high = s["y"] - 15, s["y"] + 15
        if not (self.hold_slot("gps") or self.take("gps")):
            return False
        quick, was = s.get("quick"), None
        for i in range(24 if quick else 4):         # beside the Angler: a few more looks beat the long way round
            pos = self.near_gps((s["x"], s["y"], s["z"]) if self.on_deck or quick else None, low, high)
            if pos and quick and not self.on_deck and not (was and math.dist(pos[:3], was[:3]) < 3):
                was, pos = pos, None                # it may be anywhere: two looks have to agree
                time.sleep(0.15)
                continue
            if pos or self.interrupted():
                break
            if quick and i % 3 < 2:                 # one bad moment, like something flying past: just look again
                time.sleep(0.15)
                continue
            self.press("right", 0.12 if i < 12 else 0.3)
            time.sleep(0.3)
        if not pos or math.hypot(pos[0] - s["x"], pos[2] - s["z"]) > 38:
            return False
        if quick and math.hypot(pos[0] - s["x"], pos[2] - s["z"]) <= 2.5 and self.turn_to(s["facing"]):
            self.here = pos                         # it stands there already: no steps, no second reading
            self.press("w", 0.05)
            return self.hold_rod()
        if s.get("quick") and math.hypot(pos[0] - s["x"], pos[2] - s["z"]) > 9:
            self.heights, self.sea = (s["y"] - 64, s["y"] + 90), ft.SWIM_BELOW
            try:                                    # from the harbour deck it takes a jump
                self.walk([(s["x"], s["z"])], limit=60, dry=True)
            finally:
                del self.heights, self.sea
            if not self.walked:
                return False
            self.on_deck, pos = True, (s["x"], s["y"], s["z"])
        self.here = pos
        return self.stand_at(s["x"], s["y"], s["z"], s["facing"], low, high)

    def to_spot(self):
        """Go to the saved spot: from Merlin or by boat or whistle, then walk the rest."""
        s = self.spot
        due = self.buffs_due()
        if not due and self.at_spot():
            return self.hold_rod()
        steps = ft.way_to(s)
        if due and steps[0] not in ("deck", "mirror"):
            steps = ["mirror" if steps[0].startswith("item:") else "deck"] + steps      # past Merlin first
        for again in range(3 if s.get("trail") else 2):
            if again:
                note("   trying the way to %s again, from the start" % s["name"])
                self.press("space", 1.5)            # the mirror doesn't work under water
                if steps[0] not in ("deck", "mirror", "cove") and not steps[0].startswith("item:"):
                    steps = ["deck"] + steps
            else:
                note("   going to %s: %s" % (s["name"], ", then ".join(steps)))
            ok = self.go(steps, back=False) and self.last_stretch()
            if self.interrupted() == "stop":
                return False
            self.remember_trip(ok)
            if ok:
                return self.hold_rod()
        return False

    def landed_near(self, first, far=450):
        """Is it anywhere near the start of the walk? The boat can stop short, and a teleport can fail."""
        was = None
        if not (self.hold_slot("gps") or self.take("gps")):
            return True
        for _ in range(5):
            if self.interrupted() == "stop":
                return False
            pos = self.near_gps(None, -3000, 4000)
            if pos and was and math.dist(pos[:3], was[:3]) < 15:        # two looks have to agree
                off = math.hypot(pos[0] - first[0], pos[2] - first[2])
                if off > far:
                    self.why = "it ended up %d studs from where the walk begins" % off
                    note("   %s" % self.why)
                return off <= far
            was = pos or was
            if not pos:
                self.press("right", 0.12)
                time.sleep(0.3)
        return True                                 # can't tell: the walk reads the GPS again anyway

    def last_stretch(self):
        """On foot from where the boat, whistle or mirror left you to the saved spot: along the walk
        you recorded, or straight there."""
        s, trail = self.spot, self.spot.get("trail") or []
        ys = [p[1] for p in trail] + [s["y"]]
        first = trail[0] if trail else (s["x"], s["y"], s["z"])
        self.leave_seat()
        self.set_zoom()
        if not self.on_foot(self.landed_near, first):
            return False
        self.heights, self.sea = (min(110, min(ys) - 60), max(265, max(ys) + 90)), \
            min(ft.SWIM_BELOW, first[1] - 3) if min(ys) > 60 else min(ys) - 3       # not at sea level at all
        try:
            if s.get("quick"):                      # from the harbour deck to the Angler, without a swim
                self.walk([(first[0], first[2])], limit=60, dry=True)
            else:
                self.walk([(first[0], first[2])])
            if not self.walked:
                return False
            if trail and not self.follow(trail, self.trip()["hops"]):
                return False
        finally:
            del self.heights, self.sea
        self.on_deck = True                         # so the last steps know about where it is
        return self.at_spot()

    def trip(self):
        """How the trips to this spot went so far."""
        got = read_json(TRIPS, {}).get(self.spot["name"])
        got = got if isinstance(got, dict) else {}
        return {"ok": int(got.get("ok", 0)), "bad": int(got.get("bad", 0)), "hops": list(got.get("hops", [])),
                "last": [bool(v) for v in got.get("last", [])]}

    def remember_trip(self, ok):
        """Count it. Where it slipped off the recorded way, it jumps next time."""
        t = self.trip()
        t["ok" if ok else "bad"] += 1
        t["last"] = t["last"][-4:] + [bool(ok)]
        name = self.spot["name"]
        if t["last"].count(False) >= 3 and name not in self.warned:
            self.warned = tuple(self.warned) + (name,)
            note("   the way to %s keeps failing. Record that walk again" % name)
            problem({"rod": "Route", "quest": name}, "the way there keeps failing, record that walk again")
        if not ok and self.slip is not None and self.spot.get("trail") and self.slip not in t["hops"]:
            t["hops"].append(self.slip)
        self.slip = None
        try:
            everything = read_json(TRIPS, {})
            everything[self.spot["name"]] = t
            with open(TRIPS + ".new", "w") as f:
                json.dump(everything, f, indent=1)
            os.replace(TRIPS + ".new", TRIPS)
        except OSError:
            pass

    def where(self, near=None):
        """(x, y, z, facing) of where you stand, read until two looks agree. None if it can't.
        near: about where that is, if known; it can be read more often then."""
        if not (self.hold_slot("gps") or self.take("gps")):
            return None
        was = None
        for turn in range(14):
            pos = (self.soft_gps(near, near[1] - 40, near[1] + 40) if near else self.soft_gps(None, -3000, 4000)) \
                if self.soft else self.gps()
            if pos and was and max(abs(a - b) for a, b in zip(pos, was)) < 2:
                look = self.heading()
                if look is not None:
                    return tuple(round(v, 1) for v in pos) + (round(look),)
            was = pos or was
            if self.interrupted() == "stop":
                break
            time.sleep(0.3)
        return None

    # --- when a step of the line-up is over
    def begin(self, until, saved=None):
        saved = saved or {}
        self.until, self.began = until, time.time()
        self.landed, self.finished = int(saved.get("landed", 0)), int(saved.get("finished", 0))
        self.earned, self.spent = int(saved.get("earned", 0)), float(saved.get("spent", 0))
        self.lost_ways = self.unsold = 0

    def minutes(self):
        return (self.spent + time.time() - self.began) / 60.0

    def enough(self):
        """Is this step of the line-up over?"""
        u = self.until or {}
        have = {"fish": self.landed, "minutes": self.minutes(), "quests": self.finished, "money": self.earned}
        return bool(u.get("n")) and u.get("what") in have and have[u["what"]] >= u["n"]

    def at_most(self, batch):
        """No more fish in this round than the step still needs."""
        u = self.until or {}
        return max(1, min(batch, u["n"] - self.landed)) if u.get("what") == "fish" and u.get("n") else batch

    def tally(self):
        h = self.minutes() / 60.0
        note("   tally: %s fish, %d min" % (format(self.landed, ","), self.minutes()) + (
            ", %s C$ earned (%s an hour)" % (format(self.earned, ","), format(int(self.earned / max(h, 0.02)), ","))
            if self.earned else ""))

    # --- selling, only in money mode
    def cash(self):
        """Your C$, once two looks agree. None if it can't be read."""
        was = None
        for turn in range(6):
            m = re.search(r"(\d{1,3}(?:[,.]\d{3})+|\d{1,9})\s*[C\u0421cG]", self.text(CASH, 3 if turn % 2 else 2))
            now = int(re.sub(r"\D", "", m.group(1))) if m else None
            if now is not None and now == was:
                return now
            was = now
        return None

    def count(self, filter_):
        """How many items the inventory shows for a search or filter. None if it can't tell."""
        for hold in (0.08, 0.12):                   # at 0.06 letters got lost: "favoritd:no longtai"
            any_, _ = fm.Macro._search(self, filter_, hold)
            if self.interrupted():
                return None
            typed = self.text((0.45, 0.425, 0.32, 0.055))
            sign = ">" not in filter_ or re.search(r"[:;.]\s*(>\s*=|\u2265)", typed)     # without it, it means "exactly"
            if plain(filter_) == plain(typed) and sign:
                n = self.items()
                return 0 if not any_ and not n else n
        return None

    def star_first(self):
        """Star the first item (a right click)."""
        if not self.gate():
            return
        x, y, w, h = self.win
        at = Quartz.CGPointMake(x + w * fm.FIRST_ITEM[0], y + h * fm.FIRST_ITEM[1])
        self.mouse.position = (at.x, at.y)
        time.sleep(0.05)
        self.mouse.move(1, 0)
        time.sleep(0.1)
        for kind in (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(
                None, kind, at, Quartz.kCGMouseButtonRight))
            time.sleep(0.08)
        time.sleep(0.5)

    def protect(self):
        """Star everything you want to keep, because the game never sells starred things. Returns why
        it isn't safe to sell, or None. Every filter first has to prove that it works: one that
        finds nothing because it is broken would let a rare fish be sold."""
        loose = "favorited:no"
        if self.count(NOTHING) != 0 or not self.count(loose):
            return "the inventory's filters don't answer as expected"
        if not self.count(loose + " price:>=1"):
            return "the price filter doesn't work"
        rules = [("price:>=%d" % max(1, int(self.keep_over)), False)] if self.keep_over else []
        rules += [("rarity:" + w, True) if w in RARITIES else (w, False) for w in self.keep]
        if any(rare for _, rare in rules) and not any(
                self.count("rarity:" + w) for w in ("common", "uncommon", "unusual", "rare", "legendary", "trash")):
            return "the rarity filter doesn't work"
        if "relic" in self.keep:
            rules.append(("relic", False))          # by name too: these are for enchanting
        stars = 0
        for rule, _ in rules:
            all_, starred, open_ = self.count(rule), self.count("favorited:yes " + rule), self.count(loose + " " + rule)
            if None in (all_, starred, open_) or all_ != starred + open_:
                return "the count for %s doesn't add up" % rule
            while open_:
                if stars >= MOST_STARS or self.interrupted():
                    return "more than %d things to keep aren't starred yet, star those yourself once" % MOST_STARS
                self.star_first()
                stars += 1
                now = self.count(loose + " " + rule)
                if now is None or now >= open_:
                    return "starring %s didn't work" % rule
                open_ = now
        if stars:
            note("   starred %d to keep" % stars)
        return None

    def sell(self):
        """Sell all fish that aren't starred. Never touches anything that asks for Robux."""
        self.ready()
        before = self.cash()
        if before is None:
            return self.no_sale("can't read your C$")
        if not self.open_items():
            return self.no_sale("the inventory didn't open")
        was_on = self.see_favourites(True)
        why = "the starred things can't be shown" if was_on is None else self.protect()
        if why:
            return self.no_sale(why)
        self.count("")                              # the button may only sell what is listed
        go = self.find(r"^\W*sell\s*all\W*$", (0.38, 0.33, 0.16, 0.12))
        if not go or self.interrupted():
            return self.no_sale("no Sell All button")
        self._click(go[1:])
        asked = False
        for _ in range(12):
            time.sleep(0.5)
            words = self.read((0.2, 0.2, 0.6, 0.65))
            said = " ".join(w[0] for w in words)
            if re.search(r"robux|gamepass|game\s*pass|purchase|\bbuy\b", said, re.I):
                self.unsold = 99                    # never buys it, and doesn't ask again
                self.press_cancel()
                return self.no_sale("the button wants the Sell Anywhere gamepass")
            yes = next((w for w in words if re.search(r"^\W*(confirm|yes|sell)\W*$", w[0], re.I)), None)
            if yes and not asked and re.search(r"sell|sure", said, re.I) and not self.interrupted():
                self._click(yes[1:])
                asked = True
                continue
            now = self.cash()
            if now is not None and now > before:
                self.put_away()
                self.unsold = 0
                self.earned += now - before
                note("   sold: %s C$" % format(now - before, ","))
                return True
        self.press_cancel()
        return self.no_sale("your C$ didn't go up")

    def no_sale(self, why):
        self.put_away()
        self.unsold += 1
        note("   not sold: %s%s" % (why, ". Fishing on without selling" if self.unsold >= 3 else ""))
        return False

    # --- money mode and just fishing
    tuning, tuned = None, 0
    BUFFS = (0.0, 0.5, 0.29, 0.5)                   # the icons at the bottom left

    def before_cast(self):
        """Lullaby buffs: read how long each one lasts, and switch the rod's mode with Q if it's time.
        And a word with Ollie, if he brought a boot."""
        n, self.boot = self.boot, 0
        if n:
            line = BOOTS[n % len(BOOTS)]
            self.say_in_chat(line % n if "%d" in line else line)
            self.hold_rod()
        t = self.tuning
        if t is None:
            return
        times, now = buff_times(self.read(self.BUFFS, 2)), time.time()
        hits, bad, _ = self.beat_last or (0, 0, 0)
        self.beat_last = None
        grew = t.seen(now, times, max(0, hits - bad))
        if grew:
            note("   buffs: %s" % ", ".join("%s +%d s with %d beats" % (t.NAMES[i], g, hits - bad) for i, g in grew.items()))
        n, was = t.presses(now), t.at
        if now - self.tuned > 60 or n:
            self.tuned = now
            note("   buffs: %s" % (", ".join("%s %d:%02d" % ((k,) + divmod(int(t.left(k, now)), 60))
                                              for k in t.NAMES if t.left(k, now)) or "none yet"))
        if n and not self.interrupted():
            self.periods[was] = self.beat_period
            for _ in range(n):
                self.tap("q", 0.05)
                time.sleep(0.8)
            t.turn(n)
            self.beat_period = self.periods.get(t.at)
            note("   Lullaby: on to %s" % t.NAMES[t.at])
            self.hold_rod()

    def free(self, money, setup, buffs=False):
        """See fish_freely(). With buffs: the Lullaby, going round its six modes."""
        self.tuning, self.periods = Tuning() if buffs else None, {}
        try:
            return self.fish_freely(money, dict(setup, rod="Lullaby") if buffs else setup)
        finally:
            self.tuning = None

    # --- the Angler: at Sunstone, or in The Depths
    ANGLER, WATER = "Angler", "Angler water"        # in The Depths: two spots from the Routes page
    AT_SUNSTONE = (-885, 135, -1115)                # he stands on the sand next to the harbour deck
    BESIDE_HIM = ((-6, 0), (-3, 5), (-3, -5), (0, 6))       # where to stand, next to him, one after the other
    COVE = (1376, -614, 2464)                       # the Inn Keeper in Crystal Cove: the home point
    COOLDOWN = 120
    MOST_TRIES = 150                                # catches for one fish, then look what the Angler says

    def by_item(self, way):
        """Teleport with something from the inventory, like the Magical Snow Globe of the winter event."""
        search, name, press = ft.ITEMS[way]
        took = False
        if self.open_list():
            self.see_favourites(True)               # starred things are hidden otherwise
            for hold in (0.05, 0.11):
                self._search(search, hold)
                for at in (fm.FIRST_ITEM, fm.SECOND_ITEM):
                    if has_name(self.text((at[0] - 0.039, at[1] - 0.058, 0.078, 0.115)), name) and not self.interrupted():
                        self._click(at)
                        time.sleep(0.6)
                        took = True
                        break
                if took or self.interrupted():
                    break
        if self.inventory_open():
            self._click(fm.CLOSE_BTN)
            time.sleep(0.6)
        if not took or self.inventory_open() or self.interrupted():
            if not self.interrupted():
                note("   can't find a %s in the inventory" % name.title())
            self.hold_rod()
            return False
        ok = True
        self._click(fm.OPEN_WATER)
        if press:
            area = (0.2, 0.2, 0.6, 0.6)             # the same words can stand in your quest list
            hit = self.wait_for(press, 6, area)
            if not hit and not self.interrupted():  # the click can come too early
                self._click(fm.OPEN_WATER)
                hit = self.wait_for(press, 6, area)
            ok = bool(hit) and not self.interrupted()
            if ok:
                self._click(hit[1:])
        if ok:
            time.sleep(9)                           # the picture goes black, then the place has to load
        else:
            note("   the %s didn't offer that place" % name.title())
        return self.hold_rod() and ok

    def cove(self):
        """To The Depths: the whistle works from Crystal Cove, and a Conception Conch leads there."""
        if self.whistle("Vertigo", "The Depths"):
            return True
        if self.interrupted() == "stop" or not self.use_item("conception conch"):
            return False
        for push in range(3):                       # the portal opens at your feet
            time.sleep(4)
            if self.interrupted() == "stop":
                return False
            if self.whistle("Vertigo", "The Depths"):
                return True
            self.press("w", 0.25)
        note("   the conch didn't lead to Crystal Cove. Is the home point set there?")
        return False

    talk_from = 0.9                                 # how far away the camera was when it last understood him

    def angler_talk(self, holding, fish=None):
        """Talk to the Angler. ("want", fish), ("wait", seconds), ("done",), ("missing", fish) or None.
        fish: the one in the hand, if it holds one."""
        names = read_json(FISH, {}).get("fish", [])

        def hears(wait, *but):
            end, was, odd = time.time() + wait, None, None
            while time.time() < end and self.interrupted() != "stop":
                words = [t for t, _, _ in self.read(ft.ANGLER_TALK)]
                now = ft.angler_says(words)
                if holding and fish and "have" not in but and any(re.search(r"\byeah\W|n[o0]t\s?[yv]et", w, re.I) for w in words):
                    return ("have", fish)           # his question, whatever covers the name: if it's another one he says so
                if now and now[0] in ("job", "done") and now[0] not in but:
                    return now                      # nothing to misread in these
                sure = True
                if now and now[0] in ("want", "have", "where"):     # far away the letters are tiny and misread
                    said = now[1].split()           # more may have got in front of the name
                    row = next((r for r in (fish_named(" ".join(said[i:]), names) for i in range(len(said))) if r), None)
                    now, sure = (now[0], row[0] if row else now[1]), bool(row)
                if now and now[0] not in but and now == was:        # two looks have to agree
                    if sure:
                        return now
                    odd = now                       # a name nobody knows: maybe the next looks are better
                was = now
                time.sleep(0.15)
            return odd

        def answer(pattern, wait=4):
            """Click an answer. His words may cover it, or it is off the screen: then from another distance."""
            for out in (None, 0.75, 1.05, 0.65):
                if self.interrupted() == "stop":
                    return False
                if out:
                    self.set_zoom(out)
                if self.say_to(pattern, wait, 0.4):
                    return True
            return False
        for out in sorted((0.9, 1.05, 0.75, 0.65), key=lambda o: o != self.talk_from):
            # too close and his words run off the screen, too far and they are tiny
            if self.zoomed != out:                  # it may still be there from the last time
                self.set_zoom(out)
            # The other way a wall keeps the camera close. From here the compass can be read best, too.
            self.face(self.angler_spots[self.ANGLER]["facing"])
            time.sleep(0.3)                         # "Talk" has to be there again first
            self.press("e", 0.2)
            said = hears(5)
            if said:
                self.talk_from = out
            if said or self.interrupted() == "stop":
                break
        if said and said[0] == "job":
            if not answer(r"the\s?job\s?\W*$"):       # his words often cover "What's"
                return None
            said = hears(8, "job")
        if not said:
            return None
        if said[0] == "want":
            return said[:2]
        if said[0] == "have":
            if not holding:
                self.say_to(r"n[o0]t\s?[yv]et", 6)
                return ("want", said[1])
            if not answer(r"yeah\W|here it is|\bit is\s?!"):
                return None
            now = hears(8, "have", "job")
            if now and now[0] == "where":
                self.say_to(r"never\s?mind", 6)
                return ("missing", now[1] if fish_named(now[1], names) else said[1])
            return ("done",) if now and now[0] in ("done", "wait") else None
        return said

    def look_up(self, rule):
        """count(), and what the first boxes say: {0: "Big Sunfish 41.4kg", ...}. Only types what is different from
        the last search and reads all of it in one look; if that doesn't fit together, the slow way."""
        fm.Macro._search(self, rule, 0.08, True)
        if self.interrupted():
            return None, {}
        n, typed, names = listed(self.read(LISTED, 2))
        if n is not None and re.fullmatch(re.escape(plain(rule)) + "[li1]?", plain(typed)) \
                and (":" not in rule or re.search(r"\w[:;.]\s?\w", typed)):        # the cursor can look like an l
            return n, names
        return self.count(rule), {}

    def hand_out(self, fish, skip=0):
        """Take one of these fish into the hand: one without a star if there is any, else a starred one. The
        first `skip` are left out: those he didn't take. False if there is none, None if it couldn't look."""
        got = None
        for rule in ("favorited:no " + fish.lower(), fish.lower()) if self.open_list() else ():
            n, names = self.look_up(rule)
            got = None if n is None else False
            for i in range(min(n or 0, 6)):         # "Sunfish" also lists fish with a longer name
                x = i * (fm.SECOND_ITEM[0] - fm.FIRST_ITEM[0])
                if not has_name(names.get(i, ""), fish) and not has_name(
                        " ".join(w[0] for w in self.read((0.185 + x, 0.485, 0.082, 0.115), 2)), fish):
                    continue
                if skip:
                    skip -= 1
                    continue
                self._click((fm.FIRST_ITEM[0] + x, fm.FIRST_ITEM[1]))
                time.sleep(0.6)
                got = True
                break
            if got or self.interrupted() == "stop":
                break
        if not got:
            self.put_away()
            return got
        for _ in range(2):                          # not put_away(): that would take the rod out again
            if self.inventory_open():
                self._click(fm.CLOSE_BTN)
                time.sleep(0.8)
        return True if not self.inventory_open() and self.interrupted() != "stop" else None

    # --- the Angler in between, while it farms Ollie's items
    give = None
    stood = 0                                       # when it last checked that it stands next to him

    def give_begin(self, usual=""):
        """Get ready to hand the Angler fish between two rounds of farming items, if that is switched on.
        usual: the bait for the items."""
        self.give = None
        try:
            every = float(read_json(ft.SETTINGS_PATH, {}).get("angler_every", 2))
        except (TypeError, ValueError, AttributeError):
            every = 2.0
        if not self.cfg.get("_items") or every <= 0:
            return
        if self.stay or self.spot:
            note("   no Angler quests on the side: he is next to the harbour deck, and you fish somewhere else")
            return
        self.next_to_him()
        self.spot = self.angler_spots[self.WATER]   # the water is right behind him: no walking for a quest
        self.give = {"every": every * 60, "next": time.time(), "want": None, "ready": False, "look": 0,
                     "place": 0, "skip": 0, "bad": 0, "given": 0, "fish": read_json(FISH, {}).get("fish", []),
                     "usual": usual, "bait": usual, "none": set(), "pace": 21.0}

    def give_batch(self, most):
        """Fewer fish in this round if the Angler is next."""
        g = self.give
        if not g or g["want"] and not g["ready"]:
            return most
        return max(2, min(most, int(math.ceil((g["next"] - time.time()) / g["pace"]))))

    def give_bait(self):
        """While the Angler's fish is still missing, the bait it likes best, else the usual one."""
        g = self.give
        row = fish_named(g["want"], g["fish"]) if g["want"] and not g["ready"] else None
        likes = [b.strip() for b in (row[3] if row else "").split(",")]
        for bait in likes + [g["usual"]]:
            if not bait or bait in g["none"]:
                continue
            if plain(bait) == plain(g["bait"]) or self.interrupted() == "stop":
                return
            there = self.put_bait(bait)
            if there is None:
                return                              # the bag didn't open: again at the next visit
            if there:
                note("   %s bait now%s" % (bait, ", for the %s" % row[0] if bait in likes else " again"))
                g["bait"], self.bites = bait, []    # bites take longer or shorter with it
                return
            g["none"].add(bait)

    def give_off(self, why):
        note("   %s. Farming items goes on without him, on the harbour deck" % why)
        self.give.update(want=None)
        self.give_bait()
        problem({"rod": "Angler", "quest": "Angler quests"}, why)
        self.give = self.spot = self.at_angler = None
        self.on_deck = self.checked = False

    def give_visit(self):
        """If it is time and there is something to do: hand the Angler his fish and ask for the next one. It
        fishes right beside him. False if it isn't at the water afterwards."""
        g, now = self.give, time.time()
        if not g:
            return True
        if not self.spot:                           # home() gave up on this place
            self.give_off("couldn't get to the water next to the Angler")
            return self.interrupted() != "stop" and self.home()
        if now < (g["look"] if g["want"] and not g["ready"] else g["next"]):
            return True
        note("   over to the Angler")
        off, heard, blind, silent, new = "", False, False, 0, False
        self.at_angler = self.WATER if self.on_deck and self.checked and self.stood else None
        if g["place"]:                              # the place where it fishes is right beside him: always that one first
            g["place"] = 0
            self.beside(0)
        g["next"] = now + max(self.COOLDOWN, g["every"])
        there, holding, again = self.stand_by(self.ANGLER), False, False
        for _ in range(9):
            if not there or self.interrupted() == "stop":
                break
            if not again:                           # else it is still in the hand
                if holding:
                    self.hold_rod()                 # a second click on the fish would put it away
                holding = self.hand_out(g["want"], g["skip"]) if g["want"] else False
            if holding is None:
                blind = True
                break
            if g["want"] and not holding:
                g.update(ready=False, skip=0, look=time.time() + 600)
                if new:
                    row = fish_named(g["want"], g["fish"])
                    if row and row[2] == "The Depths":
                        off = "the Angler still wants a %s from The Depths: give him one first" % g["want"]
                    else:
                        note("   none in the inventory, fishing on until there is one")
                    break
            said = self.angler_talk(holding, g["want"])
            heard, again = heard or bool(said), False
            if said and said[0] == "done":
                g.update(want=None, ready=False, skip=0, given=g["given"] + 1,
                         next=time.time() + max(self.COOLDOWN, g["every"]))
                note("   the Angler took it: %d quests handed in" % g["given"])
                break
            if said and said[0] == "wait":
                g.update(want=None, ready=False, next=time.time() + said[1] + 2)
                break
            if said and said[0] == "gone":
                off = "the Angler's fish went extinct, and he has no other job"
                break
            if said and said[0] == "want":
                row = fish_named(said[1], g["fish"])
                name = row[0] if row else said[1]
                if name == g["want"]:               # as before, and there is none to give
                    break
                note("   the Angler wants: %s" % name)
                g.update(want=name, ready=True, skip=0)
                new = True
                continue
            row = fish_named(said[1], g["fish"]) if said else None
            if row and row[0] != g["want"]:         # he says himself which one he is waiting for
                note("   the Angler wants: %s, not %s" % (row[0], g["want"]))
                g.update(want=row[0], ready=True, skip=0)
                new = True
                continue
            silent += 1                             # nothing heard, or it was the wrong fish
            if said:                                # his name for it fits several fish: the next one, maybe next time
                g["skip"] += 1
            if silent > (2 if said else 3):
                break
            if not said and silent == 1:
                again = True                        # simply once more
            elif not said:
                self.hold_rod()
                holding = self.astray = False
                if silent == 2:                     # line up anew
                    there = self.at_spot() or not self.astray
                else:
                    g["place"] += 1                 # maybe too far away, or something is between them
                    self.beside(g["place"])
                    there = self.stand_by(self.ANGLER)
        g["bad"] = 0 if heard and not blind else g["bad"] + 1
        if blind and g["want"]:
            g.update(ready=False, look=time.time() + 60)
        if g["bad"] > 2:
            off = off or ("couldn't search the inventory, three times" if blind else
                          "couldn't get to the Angler or read what he says, three times")
        self.put_away()
        if off:
            self.give_off(off)
            return self.interrupted() != "stop" and self.home()
        self.give_bait()
        if self.stand_by(self.WATER):
            return True
        self.on_deck = self.checked = False
        return self.interrupted() != "stop" and self.home()

    def goes_to_him(self, step):
        """Will this step fish next to the Angler? Then no walk to the railing first: it may stand there already."""
        try:
            every = float(read_json(ft.SETTINGS_PATH, {}).get("angler_every", 2))
        except (TypeError, ValueError, AttributeError):
            every = 2.0
        return step["do"] == "items" and every > 0 and not self.stay and not self.spot and os.environ.get("FISCH_MODE") != "admin"

    def next_to_him(self):
        """At Sunstone: talk to him and fish from the same place, he stands at the water's edge."""
        self.at_angler = None
        self.beside(0)
        self.angler_spots[self.WATER] = dict(self.angler_spots[self.ANGLER], name="the water next to the Angler")

    def beside(self, n):
        """At Sunstone: stand in the n-th place next to the Angler, looking at him."""
        dx, dz = self.BESIDE_HIM[n % len(self.BESIDE_HIM)]
        x, y, z = self.AT_SUNSTONE
        if self.at_angler == self.ANGLER:
            self.at_angler = None                   # it still stands in the place before
        self.angler_spots = dict(self.angler_spots)
        self.angler_spots[self.ANGLER] = {"name": "the Angler", "x": x + dx, "y": y, "z": z + dz, "trail": [],
                                          "quick": True, "facing": round(ft.bearing(-dx, -dz)) % 360}

    def stand_by(self, spot):
        """To the Angler or to the water near him: the few steps between them, or first the whole way."""
        water = self.angler_spots[self.WATER]
        trail, was, self.at_angler = water.get("trail") or [], self.at_angler, None
        if not water.get("cove"):                   # Sunstone: at most a few steps apart
            old = self.angler_spots[was] if was else None
            s = self.spot = self.angler_spots[spot]
            if not (old and (old["x"], old["z"]) == (s["x"], s["z"]) and not self.buffs_due()):
                self.on_deck = self.checked = False
                if not self.to_spot():              # past Merlin when his buffs run out
                    return False
            self.on_deck = self.checked = True
            self.at_angler = spot
            return True
        self.on_deck = self.checked = False
        if not was:
            self.spot = self.angler_spots[self.ANGLER]
            if not self.to_spot():
                return False
            was = self.ANGLER
        s = self.spot = self.angler_spots[spot]
        if was != spot:
            way = trail if spot == self.WATER else self.way_up()
            if way is None:                         # too steep to walk back: the whole way again
                self.spot = s
                if not self.to_spot():
                    return False
                self.at_angler = spot
                return True
            ys = [p[1] for p in way] + [s["y"], water["y"]]
            self.heights, self.sea = (min(ys) - 60, max(ys) + 90), min(ys) - 30
            try:
                if way:
                    ok = self.follow(way)
                else:
                    self.walk([(s["x"], s["z"])], limit=240)
                    ok = self.walked
            finally:
                del self.heights, self.sea
            if not ok:
                return False
        self.on_deck = True                         # so the last steps know about where it is
        self.on_deck = self.checked = bool(self.at_spot())
        self.at_angler = spot if self.on_deck else None
        return self.on_deck

    def way_up(self):
        """From the water back to the Angler: along the end of the walk to him if that passes by here, else the
        walk to the water backwards. None if that would lead up a drop."""
        to, down, w = [self.angler_spots[n].get("trail") or [] for n in (self.ANGLER, self.WATER)] + [self.angler_spots[self.WATER]]
        near = [i for i, p in enumerate(to) if math.hypot(p[0] - w["x"], p[2] - w["z"]) < 25 and abs(p[1] - w["y"]) < 5]
        if near:
            return [[w["x"], w["y"], w["z"], 0]] + to[near[-1]:]
        for a, b in zip(down, down[1:]):
            if a[1] - b[1] > max(6, math.hypot(a[0] - b[0], a[2] - b[2])):
                return None
        return [list(p[:3]) + [0] for p in down[::-1]]

    def angler(self, setup):
        """One quest of the Angler after the other: ask him, fish until it has the fish, hand it in."""
        rod = setup.get("rod") or "The rod you hold"
        note("== %s: Angler quests" % rod)
        spots = {s.get("name"): s for s in read_json(SETUPS, {}).get("spots", [])}
        depths = bool(read_json(ft.SETTINGS_PATH, {}).get("angler_depths"))
        missing = [n for n in (self.ANGLER, self.WATER) if depths and n not in spots]
        if missing or self.stay:
            note("Error: %s" % ("switch off Fish where I stand for Angler quests" if self.stay else
                                "record the spot%s %s on the Routes page first" % ("s" * (len(missing) > 1), " and ".join(missing))))
            return "skipped"
        if depths:
            self.angler_spots = {n: dict(spots[n], cove=True, trail=ft.no_loops(spots[n].get("trail") or []))
                                 for n in (self.ANGLER, self.WATER)}
        else:
            self.next_to_him()
        self.at_angler, fish = None, read_json(FISH, {}).get("fish", [])
        q = {"rod": rod, "quest": "Angler quests", "bait": setup.get("bait") or ""}
        if setup.get("rod"):
            q["find"] = max((w.strip() for w in re.findall(r"[a-z0-9' ]+", rod.lower())), key=len, default="")
            if self.equip(q) is None:
                return "stopped" if self.interrupted() == "stop" else "skipped"
        self.routed, self.learned, self.bites = True, None, []
        self.wait = float(self.cfg["after_catch_wait_seconds"])
        self.surge_tries, self.charge_from, self.dry = 0, 0.0, 0
        want, bait, bad, given, tried, ready, place, skip = None, None, 0, 0, 0, False, 0, 0
        try:
            while not self.enough():
                if self.interrupted() == "stop" or self.halted:
                    return "stopped"
                if bad >= (4 if depths else 7):     # at Sunstone a new try costs little
                    note("   the Angler quests don't work right now, leaving them")
                    return "skipped"
                if not ready and not self.stand_by(self.ANGLER):
                    bad += 1
                    continue
                holding, ready = ready or bool(want) and bool(self.hand_out(want, skip)), False
                said = self.angler_talk(holding, want)
                self.hold_rod()
                rest = 0
                if said and said[0] == "done":
                    given, want, tried, bad, rest = given + 1, None, 0, 0, self.COOLDOWN
                    note("   the Angler took it: %d quests handed in" % given)
                elif said and said[0] == "want":
                    row = fish_named(said[1], fish)
                    name = row[0] if row else said[1]
                    if name != want:
                        note("   the Angler wants: %s" % name)
                        want, tried, skip = name, 0, 0
                        if not holding and self.hand_out(name):
                            note("   there is one in the inventory already")
                            ready = True            # it is in the hand now: straight back to him
                            continue
                    if not depths and row and row[2] == "The Depths":
                        note("   he still wants a %s, and that only bites in The Depths" % want)
                        problem(q, "the Angler still wants a %s from The Depths: catch one there and give it to him first" % want)
                        return "skipped"
                    q["sky"] = {"night": "night", "day": "day"}.get(row[5].lower(), "") if row else ""
                    q["bait"] = setup.get("bait") or (row[3].split(",")[0].strip() if row else "")
                    if q["bait"] and q["bait"] != bait:
                        self.put_bait(q["bait"])
                        bait = q["bait"]
                    if tried >= 4 * self.MOST_TRIES:
                        note("   no %s in %d catches" % (want, tried))
                        problem(q, "couldn't catch the Angler's %s" % want)
                        return "skipped"
                elif said and said[0] == "wait":
                    rest = said[1]
                elif said and said[0] == "gone":
                    note("   his fish went extinct, he has no other job")
                    return "skipped"
                else:                               # nothing heard, or the fish wasn't in the hand
                    bad += 1
                    if said:
                        skip = (skip + 1) % 4       # that wasn't the right one
                    elif not depths and bad % 2 == 0:       # maybe too far away, or something is between them
                        place += 1
                        self.beside(place)
                    if not want:
                        continue
                if not self.stand_by(self.WATER):
                    bad += 1
                    continue
                self.recharge()
                until, caught = time.time() + rest, 0
                self.cfg["_lines"], self.cfg["_want"] = True, want
                try:
                    while self.interrupted() != "stop" and not self.halted and not self.stranded:
                        got, lost = self.fish(q, 3 if rest else 20)
                        caught, tried = caught + got, tried + got
                        if want and got < 20 and got + lost > 0 and self.got_wanted:
                            note("   got the %s after %d catches" % (want, tried))
                            break
                        if got + lost == 0:
                            bad += 1
                            break
                        if (rest and time.time() >= until) or (want and caught >= self.MOST_TRIES) or self.enough():
                            break
                finally:
                    self.cfg["_lines"], self.cfg["_want"] = False, None
                self.tally()
                if self.stranded:
                    self.at_angler, self.stranded, bad = None, False, bad + 1
            return "enough"
        finally:
            self.spot, self.routed = None, False
            self.on_deck = self.checked = False
    def note_item(self, line):
        """Keep count of what Ollie Otter brought, in otter_items.json."""
        name = otter_item(line)
        if not name:
            return False
        got = read_json(OTTER, {})
        got[name] = got.get(name, 0) + 1
        write_json(OTTER, got)
        note("   Ollie found: %s (%d so far)" % (name, got[name]))
        if re.fullmatch(r"b[o0]{2}ts?", plain(name)) and read_json(ft.SETTINGS_PATH, {}).get("yell", False):
            self.boot = got[name]                   # before the next cast it tells him what it thinks of that
        return True

    boot = 0

    def chat_empty(self):
        """Is the chat open, with nobody typing in it?"""
        return bool(re.search(r"chat\s?click|click\s?here|or\s?press", self.text(CHAT_LINE), re.I))

    def say_in_chat(self, line):
        """Say something in the game's chat, and close the chat again. Letters typed anywhere else would walk the
        character away, so it only types once the cursor is surely in the box. True if it was sent."""
        def until(what, seconds=2.5):
            end = time.time() + seconds
            while time.time() < end and not self.interrupted():
                if what():
                    return True
                time.sleep(0.2)
            return False

        def typing():                               # still open, but "To chat click here" is gone
            return len(re.findall(r"here|friends|events|catches", self.text(CHAT_TABS), re.I)) >= 2 and not self.chat_empty()
        sent = False
        if not self.chat_empty():
            self._click(CHAT_ICON)
        if until(self.chat_empty):
            self._click(CHAT_BOX)
            time.sleep(0.4)
            if until(typing) and typing():          # two looks have to agree
                for ch in line:
                    if self.interrupted():
                        break
                    key = {"!": 18, "?": 44}.get(ch) or (fm.MAC_KEYCODES[ch.lower()] if ch.isupper() else None)
                    if key is not None:
                        self.tap_shifted(key, 0.02)
                    else:
                        self.tap("space" if ch == " " else ch, 0.03)
                time.sleep(0.4)
                got = plain(self.text(CHAT_LINE))   # a long line only shows its end
                sent = len(got) > 5 and not self.interrupted() and \
                    max(difflib.SequenceMatcher(None, got, plain(line)[-n:]).ratio() for n in (len(got), len(line))) > 0.6
                if not sent:
                    for _ in range(len(line) + 5 if typing() else 0):
                        self.tap("delete", 0.03)
                    self._click(CHAT_ICON)          # leaves the box, nothing is sent
                else:
                    self.tap("enter", 0.05)
                time.sleep(0.6)
        for _ in range(2):                          # closed it can't lie over the Angler's words
            if self.interrupted() or not self.chat_empty():
                break
            self._click(CHAT_ICON)
            time.sleep(0.8)
        note("   told Ollie: %s" % line if sent else "   couldn't get a word to Ollie through the chat")
        return sent

    angler_spots, at_angler = {}, None

    def put_bait(self, bait):
        """Another bait, with the same rod. True once it is on, False if there is none, None if the bag
        didn't open."""
        there = None
        if self.open_bag() and self.type_in(BAIT_SEARCH, bait):
            there = plain(bait) in plain(self.text(BAIT_CARD))
            go = self.find(EQUIP, BAIT_CARD) if there else None
            if go:
                self._click(go[1:])
                time.sleep(1.0)
            elif not there:
                note("   no %s bait to put on, keeping what is on" % bait)
        self.put_away()
        return there

    def fish_freely(self, money, setup):
        """Fish without a quest, at a saved spot or on the deck. Returns "enough", "skipped" or "stopped"."""
        mine = fm.rod_profile(setup.get("rod") or "")       # what the setup leaves open, the rod's page says
        q = {"rod": setup.get("rod") or "The rod you hold", "quest": "Lullaby buffs" if self.tuning else "Making money" if money else
             "Ollie's items" if self.cfg.get("_items") else "Just fishing"}
        q.update({k: setup.get(k) or mine[k] for k in ("bait", "enchant", "sky")})
        note("== %s: %s" % (q["rod"], q["quest"]))
        if setup.get("rod"):
            words = re.findall(r"[a-z0-9' ]+", setup["rod"].lower())
            q["find"] = max((w.strip() for w in words), key=len, default="")
            card = self.equip(q)
            if card is None:
                return "stopped" if self.interrupted() == "stop" else "skipped"
            if q["enchant"] and self.enchanting and not any(plain(e) in plain(card) for e in q["enchant"]):
                self.enchant(q, card)
        self.give_begin(q["bait"] or "")
        try:
            return self.fish_on(money, q)
        finally:
            if self.give:                           # that place was only for the Angler
                self.give = self.spot = self.at_angler = None
                self.on_deck = self.checked = False

    def fish_on(self, money, q):
        if self.interrupted() == "stop" or not self.to_water():
            return "stopped" if self.interrupted() == "stop" else "skipped"
        self.learned, self.bites, self.wait = None, [], float(self.cfg["after_catch_wait_seconds"])
        self.surge_tries, self.charge_from, self.dry = 0, 0.0, 0
        since, idle = 0, 0
        self.counted_for = None                     # count the casts and the slips anew
        while not self.enough():
            self.settle()
            if self.buffs_due():
                self.check_buffs()                  # maybe you bought them yourself
            if self.buffs_due():
                note("   topping up the boosts at Merlin")
                self.home()
            if not self.give_visit() and self.interrupted() != "stop":
                note("   not back at the water yet, trying again")
            g = self.give
            batch = self.at_most(self.give_batch(20))
            self.cfg["_want"] = g["want"] if g and not g["ready"] else None      # stop the round when it bites
            self.cfg["_lines"] = money or bool(self.cfg["_want"])       # what each catch was, for casts.jsonl
            self.got_wanted = False
            self.recharge()
            if self.interrupted() == "stop":
                return "stopped"
            began = time.time()
            caught, lost = self.fish(q, batch)
            self.cfg["_lines"], self.cfg["_want"] = False, None
            if g and caught + lost > 1:             # how long one takes with this rod and bait
                g["pace"] = (g["pace"] + min(60.0, max(6.0, (time.time() - began) / (caught + lost)))) / 2
            since += caught
            note("   " + self.tell_casts())
            if self.keys.stop.is_set() or self.halted:
                return "stopped"
            if g and self.got_wanted:
                g["ready"], self.got_wanted = True, False
                g["next"] = 0                       # he has been waiting for it
                note("   got a %s for the Angler" % g["want"])
            elif caught + lost < batch and caught < batch:    # it gave up: no bites
                note("   it stopped early (%d caught, %d lost)" % (caught, lost))
                idle = 1 if caught >= 5 else idle + 1      # it did fish in between: start counting again
                if idle > 2:
                    return "skipped"
                if idle > 1 and self.give:
                    self.give_off("hardly anything bites next to the Angler")
                self.gate()
                self.release_all()
                self.home()
                continue
            idle = 0
            if money and self.selling and self.unsold < 3 and (since >= self.sell_every or self.enough()):
                self.sell()
                since = 0
            self.tally()
            self.keep_place()
        return "enough"

    def keep_place(self):
        """Note how far the line-up is."""
        if self.step_no is None:
            return
        try:
            with open(PLAN_AT, "w") as f:
                json.dump({"at": self.step_no, "landed": self.landed, "finished": self.finished,
                           "earned": self.earned, "spent": time.time() - self.began + self.spent}, f)
        except OSError:
            pass
    step_no = None

    def aim(self):
        """Back to the spot at the railing if something moved it. True if it stands there.
        On an ordinary screen the GPS is often unreadable there. Then it counts as standing
        there if that is where it went last: walking all the way from Merlin again would be
        no surer. If the place is wrong nothing bites, and that does send it back."""
        if self.stay:
            return True
        if self.spot:
            if self.checked and self.on_deck and (
                    self.blurry or self.spot.get("quick") and time.time() - self.stood < 600):
                self.face(self.spot["facing"])      # it stops for the Angler all the time, and nothing moves it
                return self.hold_rod()
            sure = self.on_deck
            ok = self.at_spot()
            self.on_deck = self.checked = ok or (self.soft and sure and not self.astray)
            return self.on_deck and self.hold_rod()
        if self.soft and self.on_deck:
            if self.checked and self.blurry:        # nothing moves it while it fishes
                self.face(ft.HOME_FACING)
                return self.hold_rod()
            self.here = (ft.RAILING[0], 131, ft.RAILING[1])     # look for numbers near there
        ok = self.to_railing()
        if ok:
            self.on_deck = self.checked = True
        elif self.soft and self.on_deck and not self.astray:
            note("   can't read the last steps to the railing, fishing from here")
            self.checked = ok = True
        else:
            self.on_deck = self.checked = False
        return ok

    def buffs_due(self):
        return (not self.stay or self.mine is not None) and super(Night, self).buffs_due()

    viewed = None                                   # the view it set last
    tilted = True                                   # the slope may still be the one for fishing

    def before_reel_view(self):
        """The camera for fishing, once after every arrival at the water. Also where you placed it yourself:
        this only turns the camera, and "Leave it as it is" in the settings switches it off."""
        if self.interrupted() or not (self.stay or getattr(self, "on_deck", False)):
            return
        want = self.chosen_view()
        if want and self.viewed != want:
            self.tilted = False                     # one tilt is enough, see set_zoom()
            try:
                self.fishing_view(want)
            except Exception as e:
                note("The camera view couldn't be set (%s). Fishing with it as it is." % e)
            self.viewed, self.tilted = want, True

    def cast(self):
        self.before_reel_view()                     # when nothing bit it looked where it stands, and that moved the camera
        return super(Night, self).cast()

    def set_zoom(self, *how):
        """Also back to the usual slope: against the sky the compass can't be read, and Merlin's
        words can end up off the screen."""
        self.viewed = None
        super(Night, self).set_zoom(*how)
        if self.tilted and (not self.stay or self.mine) and self.chosen_view():
            self.tilted = False
            try:
                self.tilt(self.WALKING)
            except Exception as e:
                note("The camera couldn't be tilted (%s)" % e)

    def fish(self, q, catches):
        c = self.cfg
        c["goal"], c["rod_name"], c["keep_sky"], c["speak"] = catches, q["rod"], q.get("sky", ""), False
        c["keep_surge"] = q.get("surge", "")
        c["_reel"] = fm.rod_profile(q["rod"])["reel"]
        self.totem_tries = 0
        if not q.get("place") and not self.aim():
            self.home()
        self.fishing = not q.get("place")
        self.before_reel_view()
        # On the deck a fresh start from Merlin cures it when nothing bites, so don't wait long.
        # Elsewhere it may have to look around for the water first, see look_for_water().
        c["give_up_after_no_bites"] = 13 if self.stay or not self.fishing else 9 if self.spot and not self.give else 6
        self.run(countdown=0)
        self.fishing = False
        self.landed += self.caught
        return self.caught, self.lost

    def quest(self, q):
        """Work on one quest, at the spot you saved for it if there is one. Returns "done", "skipped" or "stopped"."""
        s = None if self.stay else self.routes.get((q["rod"], q["quest"]))
        if not s:
            return self.work_on(q)
        was, self.spot, self.routed, self.stranded = self.spot, s, True, False
        self.on_deck = self.checked = False
        try:
            return self.work_on({k: v for k, v in q.items() if k not in ("place", "stand")})
        finally:
            self.spot, self.routed, self.moved = was, False, True
            self.on_deck = self.checked = False

    def work_on(self, q):
        note("== %s: %s" % (q["rod"], q["quest"]))
        q = dict(q, bait=q.get("bait") or fm.rod_profile(q["rod"])["bait"])
        if self.stay and (q.get("place") or q.get("stand")) and (q["rod"], q["quest"]) != self.placed_for:
            note("   it needs another place, and you want to stay here, skipping it")
            return "skipped"
        if q.get("stand") and not self.stay:
            note("   I can't get to %s by myself. Stand there, switch on Fish where I stand and move it to the top"
                 % q["stand"])
            return "skipped"
        now = self.tracked(q, 2) or self.progress(q, track=True)
        if self.interrupted() == "stop":
            return "stopped"
        if now == "done":
            n = self.claim(q)
            note("   not in the Quest Book. Rewards claimed: %d" % n)
            if n:
                remember_done(q)
            return "done" if n else "gone"
        if now is None:
            now = self.progress(q, track=True)
            if not isinstance(now, tuple):
                note("   can't read this quest, skipping it")
                return "skipped"
        card = self.equip(q)
        if card is None:
            return "skipped"
        note("   at %d/%d. Rod: %s" % (now[0], now[1], re.sub(r"\s+", " ", card)[:60]))
        if q.get("enchant") and not any(plain(e) in plain(card) for e in q["enchant"]):
            if self.enchanting:
                self.enchant(q, card)
                if self.interrupted() == "stop":
                    return "stopped"
            else:
                note("   better enchant for this: %s" % " or ".join(q["enchant"]))
        if self.stay and (q.get("place") or q.get("stand")):
            note("   fishing for it where you stand")        # it is first in the list: you went there for it
        elif q.get("place") and not self.go(q["place"]):
            note("   couldn't get to %s, skipping it" % (q["place"],))
            return "skipped"
        elif self.routed and not self.to_water():
            note("   couldn't get to %s, skipping it" % self.spot["name"])
            return "stopped" if self.interrupted() == "stop" else "skipped"
        self.learned, self.bites, self.wait = None, [], float(self.cfg["after_catch_wait_seconds"])
        self.surge_tries, self.charge_from, self.dry = 0, 0.0, 0
        first, total, idle, gained = now[0], 0, 0, 0
        rounds, again = [], False                   # how the last rounds went, and if it has learned the bar anew
        while True:
            if self.enough():
                return "enough"
            self.settle()
            if self.buffs_due() and not q.get("place"):
                self.check_buffs()                  # maybe you bought them yourself
            if self.buffs_due() and not q.get("place"):
                note("   topping up the boosts at Merlin")
                self.home()
            left = now[1] - now[0]
            rate = (now[0] - first) / float(total) if total else 0
            batch = 10 if not total else int(min(40, max(10, left / rate if rate else 25)))
            if left <= 2:
                batch = min(batch, 15)              # nearly done: don't fish on for long after it is
            batch = self.at_most(batch)
            self.recharge()
            if self.interrupted() == "stop":
                return "stopped"
            caught, lost = self.fish(q, batch)
            if self.stranded and self.routed:
                note("   couldn't get back to %s, skipping it" % self.spot["name"])
                return "skipped"
            if lost > caught and not self.keys.stop.is_set():
                seen = same_goal(self.tracked(q), now)      # does the quest's own count agree?
                more = min(lost, (seen[0] - now[0] if seen else 0) - caught)
                if more > 0:
                    note("   the quest counted %d of the lost ones" % more)
                    caught, lost = caught + more, lost - more
            total += caught
            self.keep_place()
            if self.keys.stop.is_set() or self.halted:
                return "stopped"
            if caught + lost < batch and caught < batch:      # it gave up: no bites
                note("   it stopped early (%d caught, %d lost)" % (caught, lost))
                if caught:
                    idle = 0                        # only counts if nothing at all bites
                if idle >= 2:
                    return "skipped"
                idle += 1
                self.gate()
                self.release_all()
                if not q.get("place"):
                    self.home()
                continue
            if total <= 10 and lost > caught:
                note("   loses too many fish (%d caught, %d lost), skipping it for now" % (caught, lost))
                return "skipped"
            rounds.append((caught, lost))
            while sum(map(sum, rounds[1:])) >= 25:
                rounds.pop(0)                       # only the last 25 fish or so
            landed, of = sum(r[0] for r in rounds), sum(map(sum, rounds))
            losing = of >= 25 and landed < 0.6 * of
            if losing:
                rounds = []
                if not again:
                    note("   it got only %d of its last %d fish, learning the bar anew" % (landed, of))
                    again, self.learned = True, None
                    losing = False
            before = now
            got = same_goal(self.tracked(q), now)   # a finished quest is looked up in the book
            if not got or got[0] >= got[1]:
                got = self.progress(q) or self.progress(q) or got
            if got == "done" or (isinstance(got, tuple) and got[0] >= got[1]):
                n = self.claim(q) or self.claim(q)
                if not n:
                    problem(q, "finished, but no reward was claimed")
                if not n and isinstance(got, str) and left > caught:
                    note("   the Quest Book didn't show it this time, carrying on")
                    continue
                remember_done(q)
                note("   FINISHED after %d catches. Rewards claimed: %d" % (total, n))
                return "done"
            if isinstance(got, tuple):
                now = got
            note("   %d/%d after %d catches (lost %d this round)" % (now[0], now[1], total, lost))
            if losing and not self.last_chance:
                note("   loses too many fish (it got %d of the last %d), skipping it for now" % (landed, of))
                return "skipped"
            if now[0] != before[0]:
                gained = total
            if total - gained >= (q.get("patience") or (300 if gained else 60)):    # relics are rare
                note("   no progress in %d catches, skipping it for now" % (total - gained))
                return "skipped"

    def go(self, place, back=True):
        """["drive:grand reef", "whistle:Atlantis:Poseidon"] and so on, one after the other.
        `back`: return to the deck if a step fails."""
        self.on_deck = self.checked = False
        for step in place:
            kind, _, rest = step.partition(":")
            if kind == "drive":
                x, z = ft.PLACES[rest] if rest in ft.PLACES else [float(v) for v in rest.split(",")]
                pos = self.goto(x, z) if self.board() else None
                ok = bool(pos) and self.arrived
                sign = rest if rest in ft.PLACES else ft.nearest_place(x, z)
                if not ok and self.interrupted() != "stop" and sign and sign not in ft.NO_SIGN and self.seated():
                    ok = self.sail(sign)
            elif kind == "whistle":
                self.leave_seat()
                ok = self.whistle(*rest.split(":", 1))
            elif kind == "deck":
                ok = ft.Traveler.home(self)
            elif kind == "item":
                self.leave_seat()
                ok = self.by_item(rest)
            elif kind == "cove":
                self.leave_seat()
                ok = self.cove()
            elif kind == "mirror":                  # the walk begins right where the Mystic Mirror lands
                ok = self.mystic()
                if ok and self.buffs_due():
                    self.check_buffs()
                    if self.buffs_due():
                        note("   boosts bought: %s" % (", ".join(self.merlin()) or "none"))
            else:
                ok = self.home()
            if not ok:
                note("   this step didn't work: %s" % step)
                if back:
                    self.home()
                return False
        return self.hold_rod()


def done_quests():
    """[[rod, quest], ...] finished by this program. Delete the file to go through all again."""
    try:
        with open(DONE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def remember_done(q):
    done = done_quests()
    if [q["rod"], q["quest"]] not in done:
        with open(DONE, "w") as f:
            json.dump(done + [[q["rod"], q["quest"]]], f, indent=1)


def load_queue(only=None):
    with open(QUEUE_PATH) as f:
        quests = json.load(f)
    return [q for q in quests if not q.get("off")
            and (not only or only.lower() in (q["rod"] + " " + q["quest"]).lower())]


def run_all(n, quests):
    """All quests in order. One that fails is written down and left for a second try at the end."""
    results, bad = {}, 0
    n.placed_for = (quests[0]["rod"], quests[0]["quest"]) if quests else None
    for again in (False, True):
        failed, n.last_chance = [], again
        for q in quests:
            if n.interrupted() == "stop":
                return results
            try:
                for _ in range(3):                  # a pause in a menu can make a step fail
                    n.disturbed = False
                    r = n.quest(q)
                    why = note.last
                    if r != "skipped" or not n.disturbed or n.interrupted() == "stop":
                        break
                    note("   it was paused or in the background meanwhile, trying this quest again")
            except Exception as e:                  # a bug in one quest mustn't end the night
                traceback.print_exc()
                r, why = "skipped", "Error: %r" % (e,)
                note("   " + why)
            if r == "stopped":
                results.setdefault(r, []).append(q["quest"])
                return results
            if r == "enough":
                return results
            if r == "skipped":
                bad += 1
                failed.append(q)
                problem(q, why + (" (second try)" if again else ""))
            else:
                bad = 0
                results.setdefault(r, []).append(q["quest"])
                if r == "gone":
                    problem(q, "not in the Quest Book, may be finished already")
            try:
                n.release_all()
                if r == "skipped":
                    n.rejoined()                    # in case the game had disconnected
                if r == "done":
                    n.finished += 1
                    n.keep_place()
                if n.enough():
                    return results
                if q.get("place") or bad >= 2 or n.moved:
                    n.moved = False
                    n.home()
            except Exception as e:
                note("   Error: %r" % (e,))
        quests = failed
        if quests and not again:
            note(">> Trying the skipped ones once more: " + ", ".join(q["quest"] for q in quests))
    if quests:
        results["skipped"] = [q["quest"] for q in quests]
    return results


def read_json(path, otherwise):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return otherwise


def write_json(path, data):
    """Through a second file, so a crash can't leave half a file."""
    try:
        with open(path + ".new", "w") as f:
            json.dump(data, f, indent=1)
        os.replace(path + ".new", path)
    except OSError as e:
        note("   couldn't write %s: %s" % (os.path.basename(path), e))


ADMIN_ROD = "Masterline Rod"


def load_plan(chosen):
    """[{"do": "quests" / "money" / "fish", "setup": {...}, "spot": {...}, "until": {...}}, ...] from
    the app's settings. A setup or spot that is gone counts as none."""
    saved = read_json(SETUPS, {})
    setups = {s.get("name"): s for s in saved.get("setups", [])}
    spots = {s.get("name"): s for s in saved.get("spots", [])}
    mode = chosen.get("mode", "quests")
    if os.environ.get("FISCH_MODE") == "admin":     # Saturday's admin hour: see the app
        return [{"do": "fish", "setup": {"name": ADMIN_ROD, "rod": ADMIN_ROD}, "spot": None,
                 "until": {"what": "minutes", "n": max(0.01, ft.admin_left())}}]
    steps = read_json(PLAN, []) if mode == "lineup" else [{"do": mode, "setup": chosen.get("setup", "")}]
    out = []
    for step in steps:
        if step.get("do") not in ("quests", "money", "fish", "items", "buffs", "angler"):
            continue
        mine = {} if step["do"] == "quests" else setups.get(step.get("setup"), {})
        out.append({"do": step["do"], "setup": mine, "spot": spots.get(mine.get("spot")), "until": step.get("until")})
    return out


def load_routes():
    """{(rod, quest): spot} for the spots you made for a quest."""
    return {tuple(s["quest"]): s for s in read_json(SETUPS, {}).get("spots", [])
            if s.get("name") and isinstance(s.get("quest"), list) and len(s["quest"]) == 2}


def record_walk(n):
    """The app's "Record the walk": notes where you go, until the app sends the signal to finish."""
    over = threading.Event()
    signal.signal(signal.SIGUSR1, lambda *_: over.set())
    at, end = None, time.time() + 60                # some positions can't be read: a step to the side helps
    while not at and time.time() < end and n.interrupted() != "stop":
        at = n.where()                              # takes the GPS out, and checks that it can be read
    if not at:
        print("NO GPS", flush=True)
        return
    print("TRACING", flush=True)
    start = at
    seen, leaps = n.watch_walk(over.is_set)
    last = tuple(seen[-1][1:4]) if seen else tuple(start[:3])
    at = n.where(last) if n.interrupted() != "stop" else None
    if not at and seen and n.interrupted() != "stop":       # then where you were last seen has to do
        look = n.heading()
        at = last + (round(look if look is not None else start[3]),)
    if not at:
        print("NO GPS", flush=True)
        return
    x, y, z, facing = at
    # where you began and ended is read twice, so it is right
    seen = [(0.0,) + tuple(start[:3])] + seen + [((seen[-1][0] if seen else 0.0) + 1, x, y, z)]
    trail = ft.thin(ft.last_walk(seen), leaps)
    if ft.trail_length(trail) < 8:                  # you hardly moved: a plain spot is all it takes
        trail = []
    print("ROUTE %s" % json.dumps({"x": x, "y": y, "z": z, "facing": facing, "trail": trail}), flush=True)


def test_trip(n, name):
    """From the harbour deck to a saved spot, and one fish there."""
    n.spot = next((s for s in read_json(SETUPS, {}).get("spots", []) if s.get("name") == name), None)
    note("== Test trip: %s" % name)
    if not n.spot:
        return note("Error: there is no spot called %s" % name)
    n.routed, was = True, n.buffs_due
    n.buffs_due = lambda: False                     # only the way
    n.ready()
    ft.Traveler.home(n)
    n.on_deck = n.checked = False
    began = time.time()
    ok = n.interrupted() != "stop" and n.to_spot()
    if n.interrupted() == "stop":
        return
    took = "%d min %02d s" % divmod(int(time.time() - began), 60)
    if not ok:
        return note("Error: the test trip didn't get to %s" % name)
    note("   the test trip arrived after %s, trying to catch a fish" % took)
    n.learned, n.bites, n.wait = None, [], float(n.cfg["after_catch_wait_seconds"])
    n.surge_tries, n.charge_from, n.dry = 0, 0.0, 0
    n.on_deck = n.checked = True
    caught, lost = n.fish({"rod": "The rod you hold", "quest": name}, 1)
    n.buffs_due = was
    if n.interrupted() != "stop" or caught:
        note("   test trip: arrived after %s and %s" % (took, "caught a fish" if caught else "lost the fish" if lost
                                                        else "nothing bit there"))


def try_rods(n, which):
    """The rod test: put on one rod, or each in turn, catch a few fish and write down how it went."""
    names = [(r, k) for r, k in fm.TEST_RODS if which == "*"] or [(which, 10)]
    done = read_json(ROD_TEST, {})
    done = done if isinstance(done, dict) else {}
    if which == "*":
        left = [(r, k) for r, k in names if r not in done]
        names = left or names                       # all of them done: from the top
    known = {q["rod"]: q["find"] for q in load_queue(None) if q.get("find")}
    n.began = time.time()
    n.cfg["_film"] = which != "*"                   # one rod on its own: record its reels as well
    for i, (rod, fish) in enumerate(names):
        if n.interrupted() == "stop" or n.halted:
            break
        words = re.findall(r"[a-z0-9' ]+", rod.lower())
        full = max((w.strip() for w in words), key=len, default="")
        q = {"rod": rod, "quest": "Rod test", "find": known.get(rod, full)}
        note("== %s: Rod test" % rod)
        if len(names) > 1:
            note("   rod %d of %d" % (i + 1, len(names)))
        card = n.equip(q)
        short = re.sub(r"^rod | rod$", "", full)
        if card is None and n.interrupted() != "stop" and short != q["find"]:
            card = n.equip(dict(q, find=short))
        if card is None:
            if n.interrupted() == "stop":
                break
            done[rod] = {"result": "not in the bag"}
            write_json(ROD_TEST, done)
            continue
        if n.buffs_due():
            n.check_buffs()
        if n.buffs_due():
            n.home()
        n.learned, n.bites, n.wait, n.went = None, [], float(n.cfg["after_catch_wait_seconds"]), []
        n.surge_tries, n.charge_from, n.dry = 0, 0.0, 0
        n.cfg["_most"] = fish
        n.fish(q, fish)
        n.cfg["_most"], went, n.went = 0, n.went, None
        got = [w for w in went if w[0] == "caught"]
        if not went:
            say, bites = "nothing bit", []
        else:
            say = "%d of %d caught, %.1f s a reel, fish %d%% of the time in the bar" % (
                len(got), len(went), sum(w[1] for w in went) / len(went), 100 * sum(w[2] for w in went) / len(went))
            if n.bites:
                say += ", bite after %.1f s" % (sum(n.bites) / len(n.bites))
        note("   rod test: %s: %s" % (rod, say))
        if n.interrupted() == "stop" and len(went) < fish:
            break                                   # half a test doesn't count
        done[rod] = {"result": say, "caught": len(got), "of": len(went), "time": time.strftime("%Y-%m-%d %H:%M")}
        write_json(ROD_TEST, done)
        n.release_all()
    note("   rod test over: %d rods tried so far" % len([1 for d in done.values() if d.get("of")]))


def say_step(step):
    u = step.get("until") or {}
    what = {"quests": "quests", "money": "making money", "fish": "just fishing", "items": "Ollie's items", "buffs": "Lullaby buffs", "angler": "Angler quests"}[step["do"]]
    unit = {"fish": "%s fish", "minutes": "%s minutes", "quests": "%s quests", "money": "%s C$"}.get(u.get("what"))
    return what + (" for " + unit % format(int(u["n"]), ",") if unit and u.get("n") else "")


def run_plan(n, plan, only=None, going_on=False):
    """The steps of the line-up, one after the other."""
    saved = read_json(PLAN_AT, {}) if going_on else {}
    first = int(saved.get("at", 0)) if saved else 0
    results = {}
    for i, step in enumerate(plan):
        if i < first:
            continue
        n.step_no, was = i, n.spot
        n.begin(step["until"], saved if i == first else None)
        if os.environ.get("FISCH_MODE") == "admin":
            n.step_no = None                        # the line-up it interrupts keeps its place
        n.keep_place()
        if len(plan) > 1:
            note("   line-up %d of %d: %s" % (i + 1, len(plan), say_step(step)))
        n.spot = None if n.stay else step["spot"]
        if n.enough():
            continue
        if step["do"] == "quests":
            finished = done_quests()
            quests = [q for q in load_queue(only) if [q["rod"], q["quest"]] not in finished]
            if (i > first or was) and n.spot != was and not n.to_water():
                note("   couldn't get to the fishing spot, trying from here")
            for k, v in run_all(n, quests).items():
                results.setdefault(k, []).extend(v)
        else:
            n.cfg["_items"] = step["do"] == "items"
            r = n.angler(step["setup"]) if step["do"] == "angler" else n.free(step["do"] == "money", step["setup"], step["do"] == "buffs")
            n.tally()
            name = say_step({"do": step["do"]})
            if r == "skipped":
                problem({"rod": step["setup"].get("name", "Your rod"), "quest": name}, note.last)
            results.setdefault("done" if r == "enough" else r, []).append(name)
        if n.interrupted() == "stop" or n.halted:
            break
        n.release_all()
    return results


def main(argv):
    what = argv[1] if len(argv) > 1 else ""
    if what in ("trip", "try") and len(argv) < 3:
        print(__doc__)
        return
    quests = load_queue(argv[2] if len(argv) > 2 else None) if what in ("list", "check", "rods", "run", "hotbar") else []
    if what != "check":
        finished = done_quests()
        quests = [q for q in quests if [q["rod"], q["quest"]] not in finished]
    if what == "list":
        for i, q in enumerate(quests, 1):
            print("%2d  %-24s %-28s sky %-7s bait %-15s enchant %s" % (
                i, q["rod"], q["quest"], q.get("sky") or "any", q.get("bait") or "as is",
                " / ".join(q.get("enchant", [])) or "as is"))
        return
    chosen = read_json(ft.SETTINGS_PATH, {})
    plan = load_plan(chosen if isinstance(chosen, dict) and len(argv) < 3 else {}) if what == "run" else []
    if what == "run" and all(s["do"] == "quests" for s in plan) and not quests:
        note("Error: %s" % ("no quests left to do" if plan else "the line-up is empty"))
        return
    if not quests and not plan and what not in ("here", "trace", "trip", "try"):
        print(__doc__)
        return
    missing = fm.missing_permissions()
    if missing:
        print("Missing permission: %s" % ", ".join(missing))
        return
    cfg = fm.load_config()
    cfg["speak"] = False
    cfg["return_after_idle"] = 180
    n = Night(cfg)
    n.halted = False
    if isinstance(chosen, dict):
        n.stay, n.enchanting = bool(chosen.get("stay")), bool(chosen.get("enchant", True))
        n.selling = bool(chosen.get("sell"))
        n.sell_every, n.keep_over = int(chosen.get("sell_every", 100)), int(chosen.get("keep_over", 100000))
        n.keep = tuple(w.strip().lower() for w in str(chosen.get("keep", "relic")).split(",") if w.strip())
    n.routes = load_routes()
    n.keys.reset = lambda: None                     # a stop or pause pressed in a menu must count
    signal.signal(signal.SIGUSR1, lambda *_: n.set_pause(True))
    signal.signal(signal.SIGUSR2, lambda *_: n.set_pause(False))
    print(">> Ready.", flush=True)
    fm.focus_roblox()
    again = bool(os.environ.get("FISCH_REJOINED"))  # the app has just opened the game anew
    if again:
        end = time.time() + 90
        while time.time() < end and n.interrupted() != "stop" and not (fm.standard_window() and n.refresh_window()):
            time.sleep(3)
            fm.focus_roblox()
        if not n.refresh_window() or not n.wait_loaded(300):
            if n.interrupted() != "stop":
                n.give_up(">> Rejoin needed.")
            return
        note("   back in the game")
        n.new_game = True
    if not fm.standard_window(place=True) or not n.refresh_window():
        print("Error: no Roblox window of the right size")
        return
    if what == "here":
        n.ready()
        at = n.where()
        n.release_all()
        n.hold_rod()
        print("SPOT %s" % json.dumps(at), flush=True)
        return
    if what == "trace":
        n.ready()
        record_walk(n)
        n.release_all()
        n.hold_rod()
        return
    awake = fm.keep_awake()
    results = {}
    first = plan[0] if plan else {"do": "quests", "setup": {}, "spot": None}
    if again and plan and os.environ.get("FISCH_MODE") != "admin":      # go on where the line-up was
        first = plan[min(int(read_json(PLAN_AT, {}).get("at", 0)), len(plan) - 1)]
    try:
        if what == "rods":
            n.rods(quests)
            quests = []
        if what == "trip":
            n.stay = False
            n.set_hotbar()
            n.clear_view()
            test_trip(n, argv[2])
            return
        if what == "try":
            n.stay = bool(isinstance(chosen, dict) and chosen.get("stay"))
            n.set_hotbar()
            n.clear_view()
            n.check_buffs()
            if not n.to_water() and n.interrupted() != "stop" and not n.halted:
                note("   couldn't get to the fishing spot, trying from here")
            if not n.halted:
                try_rods(n, argv[2])
            return
        if what in ("run", "hotbar"):
            n.set_hotbar(quests[0].get("find", quests[0]["rod"]) if first["do"] == "quests" and quests else None)
            # quests read their counts from that list, so it stays open for them
            n.folds = what == "run" and bool(plan) and all(s["do"] != "quests" for s in plan)
            n.clear_view(n.folds)
        n.spot = None if n.stay else first["spot"]
        if what == "run" and n.stay and again:      # the game was opened anew, so it stands at the start of the map
            n.mine, n.placed = read_json(STAND, None), True
            if not n.mine:
                n.give_up("Error: back in the game, but not at your spot. Stand at the water, then Start")
                return
            n.looks = n.mine["facing"]
            n.check_buffs()
            n.home()
        elif what == "run" and n.stay:
            n.settle()
            note("   staying where you stand" + (", with trips to Merlin" if n.mine else ": no walking, no Merlin"))
            if n.mine:
                n.check_buffs()
        elif what == "run":
            n.check_buffs()
        if what == "run" and first["do"] != "angler" and not n.goes_to_him(first) and not n.to_water():
            note("   couldn't get to the fishing spot, trying from here")
        if what == "check":
            for q in quests:
                if n.interrupted() == "stop":
                    break
                note("%s: %s -> %s" % (q["rod"], q["quest"], n.progress(q, stay=q is not quests[-1])))
        elif what == "run":
            results = run_plan(n, plan, argv[2] if len(argv) > 2 else None, again and os.environ.get("FISCH_MODE") != "admin")
    except KeyboardInterrupt:
        note("Stopped by Ctrl-C.")
    finally:
        n.release_all()
        if awake:
            awake.terminate()
    note(">> Night runner finished. " + "; ".join("%s: %s" % (k, ", ".join(v)) for k, v in results.items()))


if __name__ == "__main__":
    main(sys.argv)
