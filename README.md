# Fisch Macro for macOS

An auto-fishing macro for Roblox **Fisch** that runs locally. It was written for a 2017 MacBook Air.
It reads the screen and sends normal mouse and key presses. It never touches Roblox's files or memory.
Every prompt is printed **and spoken aloud**. You can turn the voice off from the menu.

It needs **no setup per rod**. It finds the Roblox window and the reel bar on its own, and it learns how each rod's bar moves while it reels.

Live tests in Fisch on macOS 15:
- **Masterline Rod** (light reel style): 8 reels played to the end. That older version couldn't tell a catch from a lost fish, so the number caught isn't known.
- **Heaven's Rod** (dark reel style): 50 caught and 2 lost in one run. The bait used matched the count, so fish are counted once each.
- **Mythical Rod:** 101 caught, 0 lost over two runs, with 99 Perfect Catches needed and earned for its quest. These were the first runs with the new controller, after fixing how the macro reads the bar and the fish.
- **Magnet Rod:** 32 caught and 3 lost over three runs, with shaking (older controller).
- **Flimsy Rod** (dark reel style): 13 reels logged as caught and 3 as lost, over three short runs with an older version that counted some fish more than once.
- **Shaking:** worked in the last run. Bites came in 4-6 seconds with shaking, and in 9-11 seconds without it.

> Using a macro may break Roblox's or Fisch's rules, and accounts can be banned for it. You use it at your own risk.

## One-time setup

1. **Python.** If macOS asks to install the Command Line Tools, click Install.
2. **Libraries.** `Start Fisch Macro.command` installs them by itself the first time.
3. **Permissions.** Open System Settings → Privacy & Security. Turn **Terminal** on in each of these lists:
   - **Screen Recording**, so the macro can see the reel bar
   - **Accessibility**, so the macro can click
   - **Input Monitoring**, so the macro can hear the F-keys. If Terminal isn't listed, click **+** and add it from Applications → Utilities.

   Quit Terminal fully (⌘Q) and reopen it.
   Without these permissions macOS gives **no error**. The macro just sees your wallpaper and its clicks are ignored. The macro checks for this when it starts and tells you which permission is missing.
4. On macOS 15 a pop-up may ask whether Terminal may *"bypass the system private window picker"*. That is the screen access the macro needs.
5. **F-keys.** On a MacBook you hold **fn** to use F6, F8 and F10. To use them without fn, turn on System Settings → Keyboard → *"Use F1, F2, etc. keys as standard function keys"*.

## Using it

For the quests, use the app (below). For simple fishing without quests, run `.venv/bin/python fisch_macro.py` for the menu:

1. **Start fishing**: runs until you stop it.
2. **Start fishing until a goal**: for masteries. Type how many catches you need, and it stops by itself once it has them.
3. **Test detection**: hook a fish by hand. A live line shows `F` (the fish) and `====` (your bar), and nothing is clicked.
4. **Voice** on or off.
5. **Shaking**: `auto` or `off`.

You can also start it directly, for example `python3 fisch_macro.py run --goal 100 --rod "Flimsy Rod"`.

**Appraising the same fish over and over** (needs the Appraise Anywhere gamepass): press G, click the fish so you're holding it, leave the inventory open, then run:
```bash
python3 fisch_macro.py appraise --goal 500
```
Each appraisal costs C$ and can change the fish's mutation and weight. It only presses Confirm when it can see the button. The button positions were measured on a small Roblox window, so try `--goal 1` first if your window is a different shape.

Before you start, stand at water with your rod equipped and click on Roblox.
The macro pauses on its own whenever Roblox isn't the app in front, and says so.

| Key | Does |
|---|---|
| **F8** | Pause / resume |
| **F10** | Stop. Speaks the totals, for example "Caught 40, lost 2" |
| Mouse to **top-left corner** | Emergency stop |

**What it does for you:**
- **Finds the reel bar.** The first time a fish bites, it finds the reel bar and remembers where it is. If you resize the Roblox window, it finds the bar again.
- **Tells catches from lost fish.** It reads the progress bar under the reel. Every result goes into `catch_log.csv`, with the time, the rod, how long the reel took and how well it played.
- **Handles Dreambreaker.** Partway through a reel its bar starts doing the opposite of what you press, and black slashes cover it. The macro notices and steers the other way. In the first test the fish stayed inside the bar the whole time in 15 of 16 reels.
- **Shakes when needed.** In `auto`, if no bite comes after a few seconds, it turns on Roblox UI navigation (the `\` key) and presses Enter whenever the Shake button is selected. On rods that skip shaking, it stops trying after two casts. When you stop the macro, it turns navigation back off.
- **Warns you about missed bites.** After 2 casts in a row with no bite, it tells you to check your rod and that you're facing water.

## Weather, day/night and totems

Before each cast the macro reads the little icons above "Max Level". It knows day, night, fog, wind, rain, storm, aurora, Shiny Surge and Tropical Squall, and writes them next to each catch in `catch_log.csv`. Icons it doesn't know yet are saved in `sky_unknown.json` so they can be named later.

Add `--keep night`, `--keep day` or `--keep aurora` and it uses your Sundial and Aurora Totems to keep the sky that way:

```
python3 fisch_macro.py run --goal 100 --rod "Heaven's Rod" --keep aurora
```

For the quests that ask for Sparkling or Shiny fish it also uses the matching totem: a Sparkling Totem for the Night of the Luminous (+10% sparkling) or a Shiny Totem for the Shiny Surge (+3% shiny). Either one runs together with an aurora, but starting one ends the other. For fish that have to be both, it uses the Sparkling Totem. In `fisch_quests.json` this is `"surge": "sparkling"` or `"shiny"`.

None of the quests in the list uses Aurora Totems, because no quest asks for an aurora and the totems have become harder to get. If you want one kept going for a quest anyway, set its `"sky"` to `"aurora"` in `fisch_quests.json`.

It uses no other totems. If three in a row change nothing, it stops trying and just fishes. Using a Sundial for night has been tested in the game; the Aurora Totem step hasn't been yet.

## Long runs

- Your Mac and its screen stay awake while the macro runs. Closing the lid still puts it to sleep.
- It stops by itself after 12 casts in a row with no bite (`give_up_after_no_bites`).
- It takes the rod back out if it was put away. The rod has to be in hotbar slot 1.
- `--focus` brings Roblox to the front once at the start.

## The app: `Start Fisch Macro.command`

Double-click it. A small panel opens beside the game and shows the rod, the quest, the count, catches and the sky. Leave the Terminal window that opens with it alone; you can minimize it.

| Keys | Do |
|---|---|
| **Option + 1** | Start. Brings Roblox to the front, goes to the water and carries on where it left off |
| **Option + 2** | Pause, and press it again to go on |
| **Option + 3** | Stop |

**Join Fisch** on the panel opens Roblox in your private server. Do this once on each Mac: copy the server link, open **Quests and settings**, then **Settings**, and click **Paste the link**. The link is kept in `private_server.txt`, which only your account can read. Once you are standing in the game, press Start. If Roblox is already open, it closes it first and then joins, because joining the same server straight from the game can end in a black screen.

They work in every app, and the game doesn't get them. On the panel, the big round button starts, pauses and goes on, and the small red one stops. **Quests and settings** opens a bigger window:

- **Quests:** untick a quest to leave it out, or move it up or down. Changes count from the next Start.
- **Last run:** quests finished, fish caught, rewards, buffs bought, new enchants, and anything that went wrong.
- **Log:** what the macro has been doing.
- **Settings:** other hotkeys, the voice, whether the panel stays on top, whether it opens Fisch again when the game closes during a run, and whether it may enchant rods.

Two switches on the panel:

- **Merlin buffs:** buys Merlin's Luck and Lure when they run out. At every Start it looks which ones are still on, and shows when it goes there next.
- **Fish where I stand:** stand at the water yourself, turn this on and press Start. It never walks, teleports or goes to Merlin. Use it when it can't find the way. It is also for quests that need a certain place: go there, move that quest to the top of the list, turn this on and press Start.

The macro reads the screen, so the panel moves aside if it covers the game. While another app is in front, the macro waits by itself and sends no keys or clicks. It goes on when you click Roblox, or by itself once nobody has touched the keyboard or mouse for 3 minutes.

Hotbar the runner uses: 1 rod, 2 Equipment Bag, 3 Quest Book, 4 GPS, 5 Aurora Totem, 7 Sundial Totem, 8 Mystic Mirror. Every Start checks these slots and puts anything that is missing or in the wrong place back by itself. Slots 6 and 9 are yours: it never moves anything into them on purpose, though something that sat in one of the macro's slots can end up there.

`fisch_hotkeys.py` is the older version without a window.

### More than quests

The buttons at the top of the small panel choose what Start does: **Quests**, **Money**, **Fish**, **Items**, **Buffs**, **Angler** or **Line-up**.
Everything here is new in version 13. It was tested with pretend data, not yet in the real game.

- **Items:** for the companion Ollie Otter. In about 3 of 10 reels he puts an item on the reel, with a small orange meter that fills while your bar is over it. In this mode the macro covers the fish and the item together. If the fish would be caught before the item is full, it leaves the fish for a moment, lets the progress run back and stays on the item. A rod with a bar about half as wide as the reel and no slashes or bursts works best. What he brought is counted in `otter_items.json`.
- **Setups:** a rod, bait and spot saved together. Money and Fish use the setup you picked with *Use for Money and Fish*.
- **Routes:** spots on other islands, and how to walk there. Take the boat or whistle to the island, type a name, press
  *Record the walk* and walk to the water with the GPS in your hand. Press Stop when you are there. Later the macro gets
  to the start by itself (on foot, by boat, or with the Traveler's Whistle if you pick a place from its list), walks the
  way you walked, jumps where you jumped, and checks that it arrived. If it goes wrong it starts over from Merlin, three
  tries in all. If it still can't get there, it fishes at the harbour instead. *Save where I stand* keeps only the spot,
  for open places. *Test the trip* goes there once and catches a fish. A route can belong to a quest that has to be done
  in one place. Tested with pretend islands, not yet in the real game.
- **Rods:** how each rod's reel works, and the enchant, bait and weather you like for it. Most rods need nothing here. Requiem has its own mode: it gains 5% with every press and release on the fish, but quick ones snap the reel. The macro starts with taps 400 ms apart (you can change that), speeds up slowly while it catches everything, and goes 50 ms slower after a snap. Each reel is written to `tap_log.csv`. Duskwire's and Requiem's reels are also recorded look by look in `reels.jsonl` (where the fish and the bar were, every press and release, the result), with a few small pictures of the reel in `reel_pictures`. **Stats → Pack recorded reels** puts the newest 400 into one file with plain tables, to study them or have someone look at them. Nothing is sent anywhere.
  *Landed* shows how many of its last 100 fish a rod got.
- **Money:** fishes nonstop. It sells only after you switch that on. Before every sale it stars what you want to keep,
  because the game never sells starred things. If it can't make sure of that, it doesn't sell. Everything else in the bag
  is sold, also older fish. It needs the Sell Anywhere gamepass and never spends Robux.
- **Line-up:** "stop after this, then go on with that". For example quests for 500 fish, then money for 2 hours.
- **Fish:** 1,694 fish with the bait, weather, time and season they like. The list comes from
  [Fischipedia](https://fischipedia.org/wiki/Fish) and stays under its license, CC BY-NC-SA 4.0.
- **Stats:** each of the last days (fish, quests, sales, problems), then for each rod how many fish it caught, how many
  were perfect and how many it catches in an hour.

If a rod gets fewer than 60% of its last 25 fish or so, the macro first learns its bar anew. If that doesn't help, it goes
on with the next quest and tries this one again at the end. If the way to a spot fails three times out of five, it asks you
to record that walk again.

### Updates

The app looks for a new version on its GitHub page when it opens. When there is one, the button on the panel says **Update available**: click it, then **Update now**. The new version is tried out first and the app restarts by itself. Settings, the server link, finished quests, and your quest order and ticks stay. The version before is kept in `.before_update`.

To publish one: `.venv/bin/python prepare_release.py "What changed"` fills the folder `github_page`, and those files go on the page.

### On another Mac

1. Copy the folder over and open Terminal.
2. Type `bash` and a space, drag **Start Fisch Macro.command** into the Terminal window and press Return. The first time it sets itself up. (macOS may refuse a double-click on a file that came from another Mac.)
3. Turn **Terminal** on under System Settings, Privacy & Security, in **Screen Recording**, **Accessibility** and **Input Monitoring**. Then quit Terminal and do step 2 again.

## Quests by themselves (`fisch_night.py`)

Goes through the mastery quests listed in `fisch_quests.json`: checks the count in the Quest Book, tracks the quest, puts on the rod, calls the right weather, fishes, claims the reward and starts the next one. If the game disconnects, it presses Reconnect (which goes back to your private server) and returns to the fishing spot. A quest that makes no progress or loses too many fish is skipped; the relic quests get far more catches before that, because relics are rare.

```bash
.venv/bin/python fisch_night.py run
```

- `list` shows the queue with each quest's setup, `check` reads every count, `rods` reads every rod's stats and enchant.
- `run "Tempest"` does only the quests with that word in the rod or quest name.
- Results are kept in `night_log.txt`. It never sells or trades. The only things it uses up are bait, totems, Merlin's buffs, and relics (see below).
- It waits while another app is in front, so you can use the Mac and click back on Roblox later.

### Enchanting

Needs the Enchant Anywhere gamepass; switch it off in **Settings** if you don't want it. When a quest goes better with another enchant, the macro uses relics until the rod has one of the wanted ones, however many that takes (it gives up after 100 on one rod, or 200 for the relic quests, which need Scavenger).

- It takes plain Enchant Relics, **starred ones too**. Mutated, shiny and big ones are left alone.
- **Sovereign enchants** (such as Swift Might) lose power while you fish. When the bar above the hotbar is at 50% or lower, the macro fills it up with plain Enchant Relics between two rounds of fishing. Each one adds 5%, and the enchant stays on the rod.
- Exalted Relics only come after 40 plain ones, or when those run out, and only if the quest wants an Exalted enchant. It never uses Cosmic Relics.
- It keeps Exalted, Sovereign and event enchants you put on a rod, and checks the rod's name when the game shows it.

Finished quests are kept in `quests_done.json`, so a restart skips them. Progress comes from the tracked quests at the top left of the game.

If a quest fails, the run writes it to `problems.txt`, goes on with the next one, and tries the failed ones once more at the end.

The Tryhard Rod has a small red reeling bar that can only be read at night, so its quest has `"sky": "night"` (it uses Sundial Totems).

## Getting around (`fisch_travel.py`)

- `home`: Mystic Mirror to Merlin, then down to the harbour deck on Sunstone Island, facing the water, rod in hand. When the last refill was over 6.5 hours ago, it first buys Merlin's Luck and Lure boosts up to 8 hours (5,000 C$ per half hour each). It buys nothing else.
- `merlin`: go to Merlin and refill both boosts now.
- `walk X Z X Z ...`: walks, jumps and swims along those points.
- `moosewood`: Magic Mirror.
- `whistle "Tab" "Place"`: Traveler's Whistle. Free, but only to places your current region allows.
- `goto "grand reef"` or `goto X Z`: spawns your boat and drives there around the islands. Rocks it bumps into are remembered in `travel_bumps.json`.

## Tuning (`fisch_config.json`)

Change these only if something is off:

| Setting | If… |
|---|---|
| `cast_hold_seconds` | casts are too short or too long |
| `bar_min_bright` | Test never shows `====` (lower it to about 230) |
| `controller` | set it to `"simple"` if the learning controller plays badly on a rod |
| `bite_timeout_seconds` | it recasts too early or too late |
| `catch_progress` | catches are logged as lost, or the other way round |
| `voice_rate`, `announce_each_catch` | speech is too fast or too chatty |
| `hotkey_pause`, `hotkey_stop` | you want other keys |
