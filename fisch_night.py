#!/usr/bin/env python3
"""
Goes through mastery quests by itself: puts on the rod and bait, tracks the quest, checks the
enchant, fishes, reads the real count from the Quest Book, claims the reward, next quest.

  python fisch_night.py list            show the queue and each quest's setup
  python fisch_night.py check           read every queued quest's count, without fishing
  python fisch_night.py rods            read every queued rod's card (stats and enchant)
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


def plain(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


PROBLEMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "problems.txt")
DONE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quests_done.json")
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


def pick_row(rows, q):
    """The Quest Book row of this quest. Long names wrap onto a second line, and the tracked
    quests behind the book shine through, so look for the rod's name and all the words."""
    words = [plain(w) for w in q["quest"].split() if plain(w)]
    for i, row in enumerate(rows):
        both = plain(" ".join(r[0] for r in rows[i:i + 2]))
        if plain(q["rod"])[:8] in plain(row[0]) and words[0] in plain(row[0]) and all(w in both for w in words):
            return row
    return None


class Night(ft.Traveler):
    debug = False
    fishing = False                                 # on the harbour deck, in the fishing loop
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
        ok = super(Night, self).home()
        if ok or self.interrupted():
            self.lost_ways = 0 if ok else self.lost_ways
            return ok
        self.lost_ways += 1
        note("   didn't get from Merlin to the deck (%d of 2)" % self.lost_ways)
        if self.lost_ways >= 2:
            self.release_all()
            self.keys.stop.set()
            note("Error: can't find the way from Merlin to the deck, so I stopped. See the Log.")
        return ok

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
        def dropped():
            return self.find(r"disconnected|error code|reconnect", (0.25, 0.25, 0.5, 0.5))
        if self.interrupted() or not dropped():
            if self.fishing and not self.nav_on and not self.interrupted():
                if not self.aim():                  # no bite: maybe it got moved off the deck
                    self.home()
            return False
        note("   the game disconnected, reconnecting")
        self.release_all()
        for attempt in range(20):                   # the internet may be away for a while
            button = self.find(r"^\W*reconnect\W*$", (0.25, 0.25, 0.5, 0.5))
            if button:
                self._click(button[1:])
            end = time.time() + 90
            while time.time() < end:
                if self.interrupted() == "stop":
                    return False
                time.sleep(3)
                if self.interrupted():
                    continue
                if self.find(r"any key", (0.25, 0.4, 0.5, 0.3)):
                    self._click((0.5, 0.35))
                    time.sleep(8)
                elif self.find(r"quest\s*book|equipment", (0.15, 0.82, 0.7, 0.18)) and not dropped():
                    time.sleep(3)
                    ok = self.home() or self.home()
                    note("   back in the game%s" % ("" if ok else ", but not at the fishing spot"))
                    return True
                elif time.time() > end - 60 and dropped():
                    break                           # still no connection: press it again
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

    def equip(self, q):
        """Put on the rod and bait. Returns the rod card's text (it names the enchant)."""
        card = self.show_rod(q)
        if card is None:
            note("   can't find the rod %s in the bag" % q["rod"])
            return None
        go = self.find(r"^\W*equip\W*$", ROD_CARD)
        if go:
            self._click(go[1:])
            time.sleep(1.2)
        bait = q.get("bait")
        if bait and self.type_in(BAIT_SEARCH, bait):
            if plain(bait) in plain(self.text(BAIT_CARD)):
                go = self.find(r"^\W*equip\W*$", BAIT_CARD)
                if go:
                    self._click(go[1:])
                    time.sleep(1.0)
            else:
                note("   no %s bait, keeping the current one" % bait)
        self.put_away()
        return card

    def tracked(self, q, seconds=5):
        """(have, need) from the tracked quests at the top left, without opening anything.
        None if this quest isn't shown there."""
        end = time.time() + seconds
        while not self.interrupted():
            lines = [w[0] for w in sorted(self.read(TRACKER, 2), key=lambda w: w[2])]
            for i, line in enumerate(lines):
                if plain(q["quest"])[:12] in plain(line) and plain(q["rod"])[:8] in plain(line):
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
                if name[:10] in plain(page) and plain(q["rod"])[:8] in plain(page):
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
        self.set_zoom()
        return self.to_railing() or self.home()

    def aim(self):
        """Back to the spot at the railing if something moved it. True if it stands there."""
        return self.to_railing()

    def fish(self, q, catches):
        c = self.cfg
        c["goal"], c["rod_name"], c["keep_sky"], c["speak"] = catches, q["rod"], q.get("sky", ""), False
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
            note("   better enchant for this: %s" % " or ".join(q["enchant"]))
        if q.get("place"):
            if not self.go(q["place"]):
                note("   couldn't get to %s, skipping it" % (q["place"],))
                return "skipped"
        self.learned, self.bites, self.wait = None, [], float(self.cfg["after_catch_wait_seconds"])
        first, total, idle, gained = now[0], 0, 0, 0
        while True:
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
            if total - gained >= (300 if gained else 60):
                note("   no progress in %d catches, skipping it for now" % (total - gained))
                return "skipped"

    def go(self, place):
        """["drive:grand reef", "whistle:Atlantis:Poseidon"] and so on, one after the other."""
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
    quests = load_queue(argv[2] if len(argv) > 2 else None) if what in ("list", "check", "rods", "run") else []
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
    n.keys.reset = lambda: None                     # a stop or pause pressed in a menu must count
    signal.signal(signal.SIGUSR1, lambda *_: n.set_pause(True))
    signal.signal(signal.SIGUSR2, lambda *_: n.set_pause(False))
    print(">> Ready.", flush=True)
    fm.focus_roblox()
    if not fm.standard_window() or not n.refresh_window():
        print("Error: no Roblox window of the right size")
        return
    awake = fm.keep_awake()
    results = {}
    try:
        if what == "rods":
            n.rods(quests)
            quests = []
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
