#!/usr/bin/env python3
"""
Updates Fisch Macro from its GitHub page. The app's Updates tab uses this.

A new version is downloaded into a separate folder and started there as a check. Only then
does it replace the old files, which are kept in .before_update. Settings, the server link,
finished quests and logs are never touched. In the quest list your order and ticks stay.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
START = "Start Fisch Macro.command"
FILES = ["fisch_app.py", "fisch_macro.py", "fisch_night.py", "fisch_sky.py", "fisch_travel.py", "fisch_update.py",
         "fisch_quests.json", "sky_icons.json", "README.md", START, "version.json"]
ONLY_IF_MISSING = ["fisch_config.json"]             # each Mac learns its own
EXTRAS = ["fisch_fish.json"]                        # came later: an older updater leaves these out
PAGE = "https://codeload.github.com/%s/zip/refs/heads/main"
CURL = ["/usr/bin/curl", "-fsSL", "--proto", "=https", "--max-time", "60", "--max-filesize", "20000000"]


class Problem(Exception):
    """Something the user should read. Nothing was changed."""


def info(folder=HERE):
    """{"version": 3, "repo": "name/fisch-macro", "notes": "..."}"""
    try:
        with open(os.path.join(folder, "version.json")) as f:
            got = json.load(f)
        return got if isinstance(got.get("version"), int) else {"version": 0, "repo": "", "notes": ""}
    except (OSError, ValueError, AttributeError):
        return {"version": 0, "repo": "", "notes": ""}


def fetch(repo):
    """The page's files as {name: bytes}. Everything comes in one download, so it always fits together."""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo or ""):
        raise Problem("Updates aren't connected to a GitHub page yet.")
    got = subprocess.run(CURL + [PAGE % repo], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if got.returncode == 22 or b"error: 404" in got.stderr:       # the number depends on curl's version
        raise Problem("The GitHub page wasn't found.")
    if got.returncode:
        raise Problem("Couldn't reach GitHub. Check the internet and try again.")
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(got.stdout)) as z:
            for item in z.infolist():
                folder, _, name = item.filename.partition("/")      # GitHub puts all in one folder
                if name in FILES + ONLY_IF_MISSING + EXTRAS:        # nothing else is ever written
                    files[name] = z.read(item)
    except zipfile.BadZipFile:
        raise Problem("The download was damaged. Try again.")
    try:
        new = json.loads(files["version.json"].decode("utf-8"))
        if not isinstance(new["version"], int):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise Problem("That GitHub page has no version of Fisch Macro on it.")
    return new, files


def fill_in(here=HERE):
    """Get the extra files this version belongs with, if an older updater left them out.
    Returns the names it added. Nothing that is already there is touched."""
    lacking = [n for n in EXTRAS if not os.path.exists(os.path.join(here, n))]
    if not lacking:
        return []
    mine = info(here)
    new, files = fetch(mine["repo"])
    if new["version"] != mine["version"]:           # the update itself will bring them
        return []
    for name in [n for n in lacking if n in files]:
        json.loads(files[name].decode("utf-8"))     # only whole files
        with open(os.path.join(here, name + ".new"), "wb") as f:
            f.write(files[name])
        os.replace(os.path.join(here, name + ".new"), os.path.join(here, name))
    return [n for n in lacking if n in files]


def merge_quests(mine, new):
    """New settings for each quest, in your order and with your ticks. Quests that are new come last."""
    key = lambda q: (q["rod"], q["quest"])
    fresh = {key(q): q for q in new}
    out = []
    for q in mine:
        q2 = dict(fresh.pop(key(q), q))
        q2.pop("off", None)
        if q.get("off"):
            q2["off"] = True
        out.append(q2)
    return out + [q for q in new if key(q) in fresh]


def install(files, here=HERE):
    """Check the new files in a folder of their own, then swap them in."""
    missing = [n for n in FILES if n not in files]
    if missing:
        raise Problem("The new version is incomplete (%s), so I left yours alone." % ", ".join(missing))
    stage = tempfile.mkdtemp(prefix=".new_version_", dir=here)
    backup = os.path.join(here, ".before_update")
    try:
        names = FILES + [n for n in EXTRAS if n in files]
        names += [n for n in ONLY_IF_MISSING if n in files and not os.path.exists(os.path.join(here, n))]
        for name in names:
            with open(os.path.join(stage, name), "wb") as f:
                f.write(files[name])
        os.chmod(os.path.join(stage, START), 0o755)
        try:
            with open(os.path.join(stage, "fisch_quests.json")) as f:
                new = json.load(f)
            mine_path = os.path.join(here, "fisch_quests.json")
            if os.path.exists(mine_path):
                with open(mine_path) as f:
                    new = merge_quests(json.load(f), new)
            with open(os.path.join(stage, "fisch_quests.json"), "w") as f:
                json.dump(new, f, indent=1)
        except (ValueError, KeyError, TypeError):
            raise Problem("A quest list couldn't be read, so I left your version alone.")
        test = subprocess.run([sys.executable, "-B", "-c", "import fisch_app, fisch_night, fisch_update"], cwd=stage,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        if test.returncode:
            raise Problem("The new version doesn't start on this Mac, so I kept yours. " +
                          test.stdout.decode("utf-8", "replace").strip().splitlines()[-1][:160])
        shutil.rmtree(backup, ignore_errors=True)
        os.mkdir(backup)
        for name in names:
            if os.path.exists(os.path.join(here, name)):
                shutil.copy2(os.path.join(here, name), backup)
        try:
            for name in names:                      # each file is swapped in one step
                os.replace(os.path.join(stage, name), os.path.join(here, name))
        except OSError as e:
            for name in os.listdir(backup):
                shutil.copy2(os.path.join(backup, name), here)
            raise Problem("Couldn't write the new files, so I put yours back (%s)." % e.strerror)
    except subprocess.TimeoutExpired:
        raise Problem("The new version took too long to start, so I kept yours.")
    finally:
        shutil.rmtree(stage, ignore_errors=True)
