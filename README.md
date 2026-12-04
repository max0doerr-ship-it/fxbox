# fxbox

Play Serato's own effects from an Akai LPD8, with one-button combos Serato can't do on its own: a build-up whose roll keeps getting shorter while an FX rises, an echo out that cuts the track on the beat, stem tricks, and PANIC. No audio interface needed: fxbox sends MIDI to Serato through **loopMIDI**, a free virtual MIDI cable, and Serato makes the sound.

(fxbox can still make its own sound too, with the demo beat or an audio interface: pick **fxbox (demo)** as the mode in the hub. See "Built-in sound" below.)

## First time setup (Windows)

1. Install Python from python.org. Tick **"Add python.exe to PATH"** in the installer.
2. Double-click `install.bat` (or run `pip install -r requirements.txt`). If you skip this, fxbox installs what's missing by itself the first time it starts (a popup tells you).
3. Double-click the **fxbox** icon on your desktop (or `fxbox hub.bat`).

If `python-rtmidi` fails to install, you can still use the on-screen pad. MIDI is only needed for the real LPD8.

## Start it: the hub

Double-click the **fxbox** icon on your desktop. The fxbox hub opens in its own window (http://127.0.0.1:8765/), with no console window left open. `fxbox hub.bat` does the same thing. The very first start after installing or restarting Windows can take up to half a minute.

The desktop icon is a shortcut called `fxbox` on your Desktop. It runs `pythonw.exe "...\fxbox\hub.py"` with the fxbox folder as its working folder and `fxbox.ico` as its icon. If you move the fxbox folder or reinstall Python, make the shortcut again.

The **status line** at the top of the hub tells you in plain words if anything needs fixing (LPD8 not found, Serato BPM not detected, audio device missing, audio error) and shows a green **All good** when everything is fine.

From the hub you:

- press **Start** / **Stop**
- pick the **mode**: **Serato's FX** (the LPD8 drives Serato, the default) or **fxbox (demo)** (fxbox's own sound)
- map fxbox in Serato once, step by step, in **Serato setup**
- see **tempo**, whether it's **following Serato** over Link, whether the **LPD8 is connected**, CPU and audio glitches
- watch every **MIDI message coming in**, from the LPD8 or the virtual one
- play the built-in **Test pad** (the virtual LPD8), and open the **changelog** and the **error log**
- press **Update** to get the newest version from GitHub

You can close the hub window. fxbox keeps running in the background while Serato is in focus. Double-click the fxbox icon again to bring the hub back, and use **Quit fxbox** in the hub to close it fully. Tick "Start the effects as soon as the hub opens" if you want it to start by itself.

If nothing opens, double-click **`fxbox hub (show errors).bat`** instead. It keeps a window open with any error text.

The **Test pad** in the hub (show or hide it with the Test pad button) and the phone page http://127.0.0.1:8765/pad are the virtual LPD8. Both send exactly the same MIDI notes and knob CCs as a real LPD8 MK2 (pads: notes 36–43, knobs: CC 70–77), through the same code, so whatever works on screen works on the hardware.

## Serato setup (once)

1. Install **loopMIDI** (free, by Tobias Erichsen), open it and click **+** to add a port. Leave it running (it can start with Windows). fxbox finds it by itself: the hub's Serato tile says READY.
2. In Serato: **Setup > MIDI**, make a **new preset** called fxbox. Serato forgets mappings that aren't saved in a preset.
3. Pick the FX in **FX unit 1** (used for deck 1) and **FX unit 2** (deck 2): slot 1 **Echo**, slot 2 **Reverb**, slot 3 a **riser** (a high-pass filter or noise).
4. Click **MIDI** at the top left of Serato, then press **Start mapping deck 1** in the hub's Serato setup card.
5. The hub shows one control at a time. Click it in Serato, then press **pad 1** on the LPD8 (Serato stays in front). The grey box turns blue. **Pad 2** = next, **pad 3** = back. 17 steps per deck, about 5 minutes.
6. Do the same for **deck 2**, click MIDI again in Serato to leave mapping mode, and save the preset.

What fxbox sends: deck 1 on MIDI channel 14, deck 2 on channel 15. Notes 0–2 switch FX slots 1–3, notes 10–14 are loop rolls 1/16 to 1 beat, note 20 censor, notes 30–33 the vocals, melody, bass and drums stems, CC 0–2 the FX depths and CC 7 the free knob K7.

FX slots and stems are on/off buttons in Serato: fxbox presses them once to switch on and once more to switch off. If you also switch one by hand on the GRV6 while fxbox holds it, they can get out of step. Press it once by hand to fix it.

## The layout

One fixed layout, so you can play it blind while Serato stays in focus.

**Pads (hold):**

| Top row | Pad 5 ECHO OUT | Pad 6 BUILD | Pad 7 REVERSE | Pad 8 STEMS |
|---|---|---|---|---|
| **Bottom row** | **Pad 1 ECHO** | **Pad 2 REVERB** | **Pad 3 ROLL** | **Pad 4 BASS KILL** |

- **ECHO / REVERB:** Serato's echo (FX slot 1) or reverb (slot 2) while held.
- **ROLL:** loop roll while held, length on K5.
- **BASS KILL:** the bass stem out while held.
- **ECHO OUT:** echo on straight away. On the next beat the track cuts out (all stems off) and only the echo rings. Let go to bring it back.
- **BUILD:** a loop roll that keeps getting shorter (1 beat down to 1/16) over 2–16 bars while FX slot 3 rises. Let go for the drop.
- **REVERSE:** Serato's censor. Plays backwards while held, and the track carries on underneath.
- **STEMS:** strips the track while held. K4 picks drums only, drums + bass, no vocals or acapella.
- **PANIC: pads 4 + 8 together.** Everything fxbox switched on in Serato goes off at once.

Two pads can share one thing (ECHO and ECHO OUT both use the echo, BASS KILL and STEMS both use stems). Letting go of one doesn't switch off the other.

**Knobs:**

| Knob | Sets |
|---|---|
| 1 ECHO AMT | echo depth in Serato |
| 2 VERB AMT | reverb depth in Serato |
| 3 BUILD FX | how far FX slot 3 rises during BUILD |
| 4 STEMS PAD | what pad 8 keeps: drums, drums + bass, no vocals, acapella |
| 5 ROLL LEN | 1/16 to 1 beat |
| 6 BUILD LEN | 2, 4, 8 or 16 bars (starts at 8) |
| 7 FREE | map it to anything you like in Serato |
| 8 DECK | left: deck 1, right: deck 2 |

The **Cheat sheet** button in the hub shows all of this on one page you can print.

## Staying in time with Serato

Rolls are timed by Serato itself. BUILD's length and ECHO OUT's cut need the BPM and beat:

1. **Serato Link (best).** With the GRV6 plugged in, go to Serato's **Setup > DJ Preferences**, turn on **Sync** (Simple or Smart) and **Snap to Beatgrid**. Click **Link** at the top left of Serato's main screen, then press **LINK** on the deck that's playing. The hub shows SYNC: LINK.
2. **By hand:** TAP on the beat or type the BPM in the hub's Tempo tile. AUTO goes back to Link.

If ECHO OUT feels a touch early or late, use **Sync nudge** in Serato setup.

## Built-in sound (fxbox makes the sound)

Pick **fxbox (demo)** as the mode in the hub. The pads switch to fxbox's own effects (ECHO, REVERB, ROLL, BASS KILL, ECHO OUT, BUILD, BACKSPIN, VINYL STOP, with FILTER, ECHO TIME, FEEDBACK, FX LEVEL, ROLL LEN, VERB SIZE, BUILD LEN and CRUSH on the knobs). It plays the demo beat, or processes a USB audio interface's input if you ever add one. Without Link it finds the beat by listening.

## Real LPD8 (MK2)

fxbox is set up for the LPD8 MK2 on its default program 1, with the pads in **NOTE** mode (not CC or PROG CHANGE). Plug it in and run fxbox. It finds anything named "LPD8", and it works whichever window is in front.

If pads or knobs don't respond, run `python fxbox.py --monitor`, press them, and put the numbers you see into the `PADS` and `KNOBS` lists at the top of `fxbox.py`. The real pad and the on-screen pad work at the same time. An original LPD8 (MK1) works too: its knob numbers (CC 1–8) are also accepted.

Pad lights: the MK2's stock firmware doesn't let a computer light its pads, so fxbox can't show effects on the pads. The pads still light up when you hit them. You can pick each pad's colours in Akai's free LPD8 MK2 editor.

## Testing without a sound card

`python fxbox.py --render test.wav` plays every effect in turn on the demo beat and saves it as a WAV.

## Self-test

`python tests.py` checks every effect, PANIC, true bypass, the limiter, pad timing and the beat finder, with no sound card needed. Update runs it on the new version before switching to it.

## Updates

fxbox is kept in a private GitHub repository. Press **Stop**, then **Update** in the hub to get the newest version: it pulls the changes, runs the self-test (and stays on your current version if it fails), installs new Python packages only if `requirements.txt` changed, and restarts the hub. When the hub starts, it checks once and shows "Update available" in the status line. Nothing updates unless you press the button, and your `settings.json` is never touched.

See `CHANGELOG.txt` for what changed in each version.
