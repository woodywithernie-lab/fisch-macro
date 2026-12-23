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

It never sells, buys or trades anything, and never uses a relic by itself.
Progress is written to night_log.txt.
"""
import json
import os
import re
import signal
import sys
import time
import traceback

import Quartz

import fisch_macro as fm
import fisch_travel as ft

HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE_PATH, LOG_PATH = os.path.join(HERE, "fisch_quests.json"), os.path.join(HERE, "night_log.txt")

# Places in the game window, as parts of its width and height.
ROD_SEARCH, ROD_EQUIP, CROWN, BACK = (0.679, 0.230), (0.260, 0.652), (0.324, 0.306), (0.640, 0.273)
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
RELICS = {"enchant relic": r"3[,.]?500", "exalted relic": r"12[,.]?000"}
ENCHANTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "enchants.json")
SLOT_1 = (0.19, 0.893, 0.0685, 0.1)
RELIC_GRID = (0.19, 0.49, 0.622, 0.385)


def rod_name(card):
    """The rod's own name: what stands in the first brackets on its card."""
    for name in re.findall(r"\[([^\[\]]{4,34})\]", card or ""):
        if plain(name) not in ("more", "equip", "equipped"):
            return name
    return None


def enchant_on(slot, name):
    """The enchant on the rod, from the hotbar ("Hasty Depthseeker Rod"): "" for none, None if unsure.
    A second, Cosmic one comes after it ("Blessed Glittered Seraphic Rod") and is left out."""
    words, own = plain(slot), plain(name or "")
    words = re.sub(r"^1", "", words)
    if len(own) > 9 and not words.endswith(own):    # the last letter can stick out of the slot
        own = own[:-1]
    if len(own) < 4 or not words.endswith(own):
        return None
    words = words[:-len(own)]
    for second in COSMIC:
        if words.endswith(plain(second)):
            return words[:-len(plain(second))]
    return words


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


PROBLEMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "problems.txt")
DONE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quests_done.json")
LOADING = (0.0, 0.82, 0.4, 0.14)                    # "Taking Too Long? Click Here To Skip!", bottom left
TRACKER = (0.0, 0.085, 0.36, 0.36)                  # the tracked quests, top left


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
    stay = False                                    # fish where you stand: never walk or teleport
    on_deck = False                                 # it went to the deck and nothing took it away since
    checked = False                                 # and it has lined itself up there
    lost_ways = 0                                   # trips in a row that didn't get to the deck
    disturbed = False                               # paused, or another app came in front

    def interrupted(self):
        r = super(Night, self).interrupted()
        if r in ("pause", "background"):
            self.disturbed = True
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
        if self.stay:
            return self.hold_rod()
        self.on_deck = self.checked = False
        ok = super(Night, self).home()
        self.on_deck = ok
        if ok or self.interrupted():
            self.lost_ways = 0 if ok else self.lost_ways
            return ok
        self.lost_ways += 1
        most = 1 if self.soft else 2
        note("   didn't get from Merlin to the deck (%d of %d)" % (self.lost_ways, most))
        if self.lost_ways >= most:
            self.release_all()
            self.keys.stop.set()
            note("Error: can't find the way to the deck. Stand at the water, turn on Fish where I stand, then Start")
        return ok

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
                    if self.stay:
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
        hit = self.find(r"^\W*dismiss\W*$", (0.7, 0.3, 0.3, 0.4))
        if hit:
            self._click(hit[1:])
            time.sleep(0.8)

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
            if self.inventory_open() and self.find(r"enchant rod", (0.3, 0.33, 0.2, 0.12)):
                return True
            self.tap("g", 0.05)
            time.sleep(1.5)
        return False

    def pick_relic(self, kind="enchant relic"):
        """Take a plain relic of this kind, starred or not. The inventory stays open."""
        price = RELICS.get(kind)
        if not price or not self.open_items():
            return False
        self.see_favourites(True)                   # most of the plain ones are starred
        self._search(kind, 0.06)
        time.sleep(0.6)
        self.scroll((0.5, 0.7), -60)                # the plain ones are light, so at the end
        time.sleep(0.8)
        for turn in range(3):
            self.point_at((0.9, 0.75))              # off the grid: the price label hides other boxes
            time.sleep(0.5)
            for x, y in plain_relics(self.read(RELIC_GRID, 2), kind):
                if self.interrupted() or not self.gate():
                    return False
                self.point_at((x, y))
                time.sleep(0.5)                     # mutations can be dark on dark: the price tells
                tip = " ".join(t for t, _, _ in self.read((x - 0.07, y - 0.15, 0.14, 0.12), 2))
                if re.search(r"price\W*%s\b" % price, tip, re.I):
                    self._click((x, y))
                    time.sleep(0.9)
                    return self.relic_held()
            self.scroll((0.5, 0.7), 4)              # maybe it was cut off at the edge
            time.sleep(0.6)
        note("   no plain %s left" % kind.title())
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
        return self.find(r"keepers?\s*altar", (0.3, 0.815, 0.4, 0.06)) is not None

    def items(self):
        """How many items the inventory lists for this search."""
        m = re.search(r"([\d,.]+)\s*items", self.text((0.175, 0.435, 0.21, 0.04)), re.I)
        return int(re.sub(r"\D", "", m.group(1))) if m else None

    def use_relic(self, name):
        """Enchant the rod with the relic in hand. True once the relic is gone."""
        had, was = self.items(), self.text(SLOT_1)
        area = (0.3, 0.33, 0.24, 0.12)
        button = self.find(r"^\W*enchant rod\W*$", area)
        if not button or not 0.34 < button[1] < 0.43:       # Sell All is right next to it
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
        mine = {}                                   # what this macro put on each rod: it may replace that
        try:
            with open(ENCHANTS_PATH) as f:
                mine = {k: v for k, v in dict(json.load(f)).get("mine", {}).items() if isinstance(v, str)}
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        for _ in range(8):                          # the hotbar shows the last rod for a moment
            have = enchant_on(self.text(SLOT_1), name)
            if have is not None or self.interrupted():
                break
            time.sleep(0.7)
        if have is None:
            note("   can't read this rod's enchant on the hotbar, so no enchanting")
        if have is None or have in want or not want & (common | exalted):
            return have
        if have and have not in common and have != mine.get(name):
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
            for i, line in enumerate(lines):
                if plain(q["quest"])[:12] in without_rod(q, line) and rod_key(q) in plain(line):
                    got = count_in(" ".join(lines[i + 1:i + 3]))
                    if got:
                        return got
            if time.time() >= end:
                break
            time.sleep(0.4)
        return None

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
        self.on_deck = self.checked = self.to_railing()
        return self.on_deck or self.home()

    def aim(self):
        """Back to the spot at the railing if something moved it. True if it stands there.
        On an ordinary screen the GPS is often unreadable there. Then it counts as standing
        there if that is where it went last: walking all the way from Merlin again would be
        no surer. If the place is wrong nothing bites, and that does send it back."""
        if self.stay:
            return True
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
        return not self.stay and super(Night, self).buffs_due()

    def fish(self, q, catches):
        c = self.cfg
        c["goal"], c["rod_name"], c["keep_sky"], c["speak"] = catches, q["rod"], q.get("sky", ""), False
        c["keep_surge"] = q.get("surge", "")
        self.totem_tries = 0
        if not q.get("place") and not self.aim():
            self.home()
        self.fishing = not q.get("place")
        self.run(countdown=0)
        self.fishing = False
        return self.caught, self.lost

    def quest(self, q):
        """Work on one quest. Returns "done", "skipped" or "stopped"."""
        note("== %s: %s" % (q["rod"], q["quest"]))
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
        if q.get("place"):
            if self.stay:
                note("   it needs another place, and you want to stay here, skipping it")
                return "skipped"
            if not self.go(q["place"]):
                note("   couldn't get to %s, skipping it" % (q["place"],))
                return "skipped"
        self.learned, self.bites, self.wait = None, [], float(self.cfg["after_catch_wait_seconds"])
        self.surge_tries = 0
        first, total, idle, gained = now[0], 0, 0, 0
        while True:
            if self.buffs_due() and not q.get("place"):
                self.check_buffs()                  # maybe you bought them yourself
            if self.buffs_due() and not q.get("place"):
                note("   topping up the boosts at Merlin")
                self.home()
            left = now[1] - now[0]
            rate = (now[0] - first) / float(total) if total else 0
            batch = 10 if not total else int(min(40, max(10, left / rate if rate else 25)))
            caught, lost = self.fish(q, batch)
            total += caught
            if self.keys.stop.is_set() or self.halted:
                return "stopped"
            if caught + lost < batch and caught < batch:      # it gave up: no bites
                note("   it stopped early (%d caught, %d lost)" % (caught, lost))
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
            before = now
            got = self.tracked(q)                   # a finished quest is looked up in the book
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
            if now[0] != before[0]:
                gained = total
            if total - gained >= (q.get("patience") or (300 if gained else 60)):    # relics are rare
                note("   no progress in %d catches, skipping it for now" % (total - gained))
                return "skipped"

    def go(self, place):
        """["drive:grand reef", "whistle:Atlantis:Poseidon"] and so on, one after the other."""
        self.on_deck = self.checked = False
        for step in place:
            kind, _, rest = step.partition(":")
            if kind == "drive":
                x, z = ft.PLACES[rest]
                pos = self.goto(x, z) if self.board() else None
                ok = bool(pos) and self.arrived
            elif kind == "whistle":
                ok = self.whistle(*rest.split(":", 1))
            else:
                ok = self.home()
            if not ok:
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
    for again in (False, True):
        failed = []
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
                if q.get("place") or bad >= 2:
                    n.home()
            except Exception as e:
                note("   Error: %r" % (e,))
        quests = failed
        if quests and not again:
            note(">> Trying the skipped ones once more: " + ", ".join(q["quest"] for q in quests))
    if quests:
        results["skipped"] = [q["quest"] for q in quests]
    return results


def main(argv):
    what = argv[1] if len(argv) > 1 else ""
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
    if not quests:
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
    try:
        with open(ft.SETTINGS_PATH) as f:
            chosen = json.load(f)
        n.stay, n.enchanting = bool(chosen.get("stay")), bool(chosen.get("enchant", True))
    except (OSError, ValueError, AttributeError):
        pass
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
    if not fm.standard_window() or not n.refresh_window():
        print("Error: no Roblox window of the right size")
        return
    awake = fm.keep_awake()
    results = {}
    try:
        if what == "rods":
            n.rods(quests)
            quests = []
        if what in ("run", "hotbar"):
            n.set_hotbar(quests[0].get("find", quests[0]["rod"]))
        if what == "run" and n.stay:
            note("   staying where you stand: no walking, no Merlin")
        elif what == "run":
            n.check_buffs()
        if what == "run" and not n.to_water():
            note("   couldn't get to the fishing spot, trying from here")
        if what == "check":
            for q in quests:
                if n.interrupted() == "stop":
                    break
                note("%s: %s -> %s" % (q["rod"], q["quest"], n.progress(q, stay=q is not quests[-1])))
        elif what == "run":
            results = run_all(n, quests)
    except KeyboardInterrupt:
        note("Stopped by Ctrl-C.")
    finally:
        n.release_all()
        if awake:
            awake.terminate()
    note(">> Night runner finished. " + "; ".join("%s: %s" % (k, ", ".join(v)) for k, v in results.items()))


if __name__ == "__main__":
    main(sys.argv)
