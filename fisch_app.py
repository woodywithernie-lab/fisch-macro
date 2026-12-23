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
import ctypes
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

import AppKit as A
import Foundation as F
import objc
import Quartz

import fisch_macro as fm
import fisch_update as fu

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "app_settings.json")
APP_LOG = os.path.join(HERE, "app_log.txt")
QUESTS = os.path.join(HERE, "fisch_quests.json")
LIMITED = {"Lemonade Serenade"}                     # rods whose quests don't count toward the 98
DONE = os.path.join(HERE, "quests_done.json")
SERVER = os.path.join(HERE, "private_server.txt")
LAST_RUN = os.path.join(HERE, "last_run.json")
LEFT = 6.0                                          # seconds between leaving the game and joining it again
BUFFS = os.path.join(HERE, "buffs.json")
RUN = [sys.executable, "-u", os.path.join(HERE, "fisch_night.py"), "run"]

ACTIONS = [("start", "Start"), ("pause", "Pause / resume"), ("stop", "Stop")]
DEFAULTS = {
    "hotkeys": {"start": [18, "option"], "pause": [19, "option"], "stop": [20, "option"]},
    "speak": True, "on_top": True, "boosts": True, "reopen": True, "stay": False, "enchant": True,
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


# --------------------------------------------------------------------------- what the runner says

class Status(object):
    """What the runner is doing, read from the lines it prints."""
    def __init__(self):
        self.rod = self.quest = ""
        self.have = self.need = 0
        self.caught = self.lost = 0
        self.sky = ""
        self.doing = ""                             # what it is busy with, or waits for
        self.before_wait = ""                       # what it goes back to after waiting
        self.paused = False
        self.ready = False                          # it listens to Pause from here on
        self.rejoin = False                         # it asks for the game to be opened anew

    def line(self, text):
        s = re.sub(r"^(\d{4}-\d\d-\d\d )?(\d\d:\d\d:\d\d )?\s*(>> )?", "", text.rstrip())
        m = re.match(r"== (.+?): (.+)", s)
        if m:
            self.rod, self.quest = m.groups()
            self.have = self.need = 0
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
                  "buffs": [], "enchants": [], "reconnects": 0, "reopened": 0, "problems": []}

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
        elif s.startswith("enchanted: "):
            d["enchants"].append("%s: %s" % (status.rod, s[11:].split(" (")[0]))
        elif s.startswith("the game disconnected"):
            d["reconnects"] += 1
        elif s.startswith(("Error", "couldn't")) or "skipping it" in s:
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
            "Disconnects: %d" % d["reconnects"], "Game opened again: %d" % d["reopened"], ""]
    return "\n".join(out + (["Needs a look:"] + ["   " + p for p in d["problems"]] if d["problems"] else ["No problems."]))


class Runner(object):
    """Starts, pauses and stops the quest runner, without ever making the window wait."""
    def __init__(self, command=None):
        self.command = command or RUN
        self.child, self.lines, self.stopping = None, collections.deque(), 0.0
        self.paused = False

    def running(self):
        return self.child is not None and self.child.poll() is None

    def start(self, rejoined=False):
        if self.running():
            return False
        env = dict(os.environ)
        env.pop("FISCH_REJOINED", None)
        if rejoined:                                # it first waits until the game has loaded
            env["FISCH_REJOINED"] = "1"
        for sig in (signal.SIGUSR1, signal.SIGUSR2):
            signal.signal(sig, signal.SIG_IGN)      # passed on: a pause too early mustn't end it
        # its own process group: a Ctrl-C in the terminal must reach it only once
        self.child = subprocess.Popen(self.command, cwd=HERE, env=env, start_new_session=True,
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
    look, tint = "pill", CARD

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
            how = {A.NSFontAttributeName: A.NSFont.systemFontOfSize_weight_(12.5, A.NSFontWeightMedium),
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

PW, PH = 206, 510                                   # fits beside the game on a 1440 x 900 screen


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
        self.status.sky = self.status.doing = ""
        self.new = self.looking = self.outcome = None   # a newer version, the search for it, what came of it
        self.looked, self.installing = 0.0, False
        self.repo = fu.info()["repo"]
        self.quests, self.recording, self.leaving = [], None, False
        self.checked = self.was_running = 0
        self.record, self.last_run = None, read_json(LAST_RUN, None)
        self.joining = None
        self.recover, self.reopened, self.gone, self.why_ended = None, collections.deque(maxlen=4), 0, ""
        self.message = ""
        self.voice = None
        self.build_panel()
        self.build_window()
        self.load_quests()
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
        self.p_state = label("Stopped", 12, 484, w, 20, 14, True)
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
            A.NSMakeRect(0, 0, 640, 470), style, A.NSBackingStoreBuffered, False)
        n.setTitle_("Fisch Macro: quests and settings")
        n.setAppearance_(A.NSAppearance.appearanceNamed_(A.NSAppearanceNameDarkAqua))
        n.setReleasedWhenClosed_(False)
        n.setDelegate_(self)
        n.setBackgroundColor_(NIGHT)
        n.setTitlebarAppearsTransparent_(True)
        tabs = self.tabs = A.NSTabView.alloc().initWithFrame_(A.NSMakeRect(8, 6, 624, 458))
        n.contentView().addSubview_(tabs)
        for name, view in (("Quests", self.quest_tab()), ("Last run", self.run_tab()), ("Log", self.log_tab()), ("Settings", self.settings_tab()),
                           ("Updates", self.update_tab())):
            item = A.NSTabViewItem.alloc().initWithIdentifier_(name)
            item.setLabel_(name)
            item.setView_(view)
            tabs.addTabViewItem_(item)

    @objc.python_method
    def page(self):
        return A.NSView.alloc().initWithFrame_(A.NSMakeRect(0, 0, 604, 412))

    @objc.python_method
    def quest_tab(self):
        v = self.page()
        box = A.NSScrollView.alloc().initWithFrame_(A.NSMakeRect(8, 62, 588, 342))
        t = self.table = A.NSTableView.alloc().initWithFrame_(box.bounds())
        for name, title, width in (("on", "Do it", 44), ("rod", "Rod", 180), ("quest", "Quest", 230), ("state", "", 90)):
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
        box = A.NSScrollView.alloc().initWithFrame_(A.NSMakeRect(8, 8, 588, 396))
        t = A.NSTextView.alloc().initWithFrame_(A.NSMakeRect(0, 0, 570, 396))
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
            y = 352 - 32 * i
            v.addSubview_(label(text, 16, y + 4, 130, 18, 13))
            b = button("", 150, y, 150, 26, self, "record:")
            b.setTag_(i)
            b.setAccessibilityLabel_("Change the hotkey for " + text)
            self.key_buttons[name] = b
            v.addSubview_(b)
        v.addSubview_(button("Use the original keys", 146, 254, 180, 26, self, "resetKeys:"))
        self.key_note = label("Click a button, then press the new keys. They work in every app.",
                              16, 218, 570, 32, 12, tint=A.NSColor.secondaryLabelColor(), wrap=True)
        v.addSubview_(self.key_note)
        v.addSubview_(label("Options", 16, 196, 300, 20, 14, True))
        for y, key, does, text in ((174, "speak", "speak:", "Say out loud when it starts, pauses or stops"),
                             (152, "on_top", "onTop:", "Keep the small panel above other windows"),
                             (130, "boosts", "boosts:", "Recharge Merlin's Luck and Lure buffs when they run out"),
                             (108, "reopen", "reopen:", "Open Fisch again if it closes during a run"),
                             (86, "enchant", "enchant:", "Enchant rods that need it with plain Enchant Relics, "
                                                         "then Exalted ones")):
            b = A.NSButton.checkboxWithTitle_target_action_(text, self, does)
            b.setFrame_(A.NSMakeRect(16, y, 560, 20))
            b.setState_(1 if self.cfg[key] else 0)
            if key == "boosts":
                self.c_buffs = b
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
        r = self.runner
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
            self.status.doing = "Going to the water"
            self.place_panel()
            r.start()
            self.say("Macro started")
        elif what == "pause":
            if not r.running():
                return self.say("Not running")
            if not r.stopping and self.status.ready:
                r.pause(not r.paused)
                self.status.paused = r.paused
                self.say("Paused" if r.paused else "Going on")
        elif r.running():
            r.stop()
        else:
            self.say("Not running")
        self.refresh()

    def tick_(self, _):
        r, new = self.runner, 0
        r.tick()
        while r.lines:
            text = r.lines.popleft()
            before = self.status.paused
            self.status.line(text)
            if self.status.paused != before:        # F8 was pressed: the macro did it by itself
                r.paused = self.status.paused
            if self.record and self.record.line(text, self.status):
                self.keep_run()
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
        self.was_running = now
        if self.joining:
            self.join_step()
        if self.recover:
            self.recovering()
        if self.repo and not now and not self.recover and time.time() - self.looked > 6 * 3600 and not self.new:
            self.look()
        self.show_update()
        if self.leaving and not now:
            A.NSApp.terminate_(None)
        if time.time() - self.checked > 2:
            self.checked = time.time()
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
            if self.cfg["reopen"] and not self.cfg["stay"]:     # it couldn't walk back to your spot
                self.reopen("Fisch closed", 20)
            else:
                self.gone, self.why_ended = 0, "Error: Fisch closed"
                self.runner.stop()

    @objc.python_method
    def reopen(self, why, wait):
        """Stop the runner, join the private server again, and go on with the same quest."""
        self.gone, self.status.rejoin = 0, False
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
        set_text(self.p_next, "No recharging" if not self.cfg["boosts"] else "Not while it stays put" if self.cfg["stay"] else "Next in " + hours(due) if due >= 60 else
                 "Due now" if self.runner.running() else "Checked at Start")

    @objc.python_method
    def refresh(self):
        r, s = self.runner, self.status
        if self.recover:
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
        set_text(self.p_rod, s.rod or "No quest yet")
        set_text(self.p_quest, s.quest)
        set_text(self.p_count, "%d of %d" % (s.have, s.need) if s.need else "Count not read yet")
        share = s.have / float(s.need) if s.need else 0.0
        if self.p_bar.doubleValue() != share:
            self.p_bar.setDoubleValue_(share)
        set_text(self.p_fish, "Caught %d   Lost %d" % (s.caught, s.lost))
        set_text(self.p_sky, "Sky: " + s.sky if s.sky else "")
        k = self.cfg["hotkeys"]
        if not r.running():
            what, look, tint, key, on = "Start", "play", MINT, "start", not self.recover
        elif r.paused:
            what, look, tint, key, on = "Resume", "play", MINT, "pause", not r.stopping
        else:
            what, look, tint, key, on = "Pause", "pause", AMBER, "pause", s.ready and not r.stopping
        self.b_main.wear(look, tint)
        set_text(self.p_main, "%s  \u00b7  %s" % (what, key_text(k[key])))
        set_text(self.p_stop, key_text(k["stop"]))
        for b, text, on in ((self.b_main, what, on), (self.b_join, "Join Fisch", not r.running() and not self.recover),
                            (self.b_stop, "Stop", bool(self.recover) or r.running() and not r.stopping)):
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
        counted = [q for q in self.finished if q[0] not in LIMITED]
        total, goal = self.cfg["mastery_before"] + len(counted), self.cfg["mastery_goal"]
        set_text(self.p_total, "Mastery quests: %d of %d" % (total, goal))
        self.p_total_bar.setDoubleValue_(min(1.0, total / float(goal)))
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

    def more_(self, _):
        if self.new:
            self.tabs.selectTabViewItemWithIdentifier_("Updates")
        self.load_quests()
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

    def enchant_(self, sender):
        self.cfg["enchant"] = bool(sender.state())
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
