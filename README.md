# fxbox

Your own beat-synced DJ effects box. Echo, reverb, rolls, bass kill, build-ups, echo out, backspin, vinyl stop and crush that follow Serato's BPM, played from an Akai LPD8 or the on-screen pad.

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
- pick the **sound source**: the demo beat, or your audio interface (for your real mix)
- pick the **output** and buffer size (changes apply straight away and are remembered)
- see **tempo**, whether it's **following Serato** over Link, whether the **LPD8 is connected**, CPU and audio glitches
- watch every **MIDI message coming in**, from the LPD8 or the virtual one
- play the built-in **Test pad** (the virtual LPD8), and open the **changelog** and the **error log**
- press **Update** to get the newest version from GitHub

You can close the hub window. fxbox keeps running in the background while Serato is in focus. Double-click the fxbox icon again to bring the hub back, and use **Quit fxbox** in the hub to close it fully. Tick "Start the effects as soon as the hub opens" if you want it to start by itself.

If nothing opens, double-click **`fxbox hub (show errors).bat`** instead. It keeps a window open with any error text.

The **Test pad** in the hub (show or hide it with the Test pad button) and the phone page http://127.0.0.1:8765/pad are the virtual LPD8. Both send exactly the same MIDI notes and knob CCs as a real LPD8 MK2 (pads: notes 36–43, knobs: CC 70–77), through the same code, so whatever works on screen works on the hardware.

## The layout

One fixed layout, so you can play it blind while Serato stays in focus. The LPD8 works no matter which window is in front. You don't need the on-screen pad open.

**Pads (hold):**

| Top row | Pad 5 ECHO OUT | Pad 6 BUILD | Pad 7 BACKSPIN | Pad 8 VINYL STOP |
|---|---|---|---|---|
| **Bottom row** | **Pad 1 ECHO** | **Pad 2 REVERB** | **Pad 3 ROLL** | **Pad 4 BASS KILL** |

- **ECHO / REVERB:** tails keep ringing after you let go.
- **ROLL:** repeats a slice that starts on the beat, so it always loops in time.
- **BUILD:** a roll that keeps getting shorter (1 beat down to 1/16), with a rising filter, reverb and riser. Let go and it all stops dead for the drop.
- **ECHO OUT, BACKSPIN, VINYL STOP:** wait for the next beat, then fire. The track stays off until you let go and comes straight back when you do.
- **PANIC: pads 4 + 8 together.** Stops every effect at once (tails included). FILTER and CRUSH switch off until you turn them again.

The **Cheat sheet** button in the hub shows all of this on one page you can print.

**Knobs:**

| Knob | Sets |
|---|---|
| 1 FILTER | left low-pass, middle off, right high-pass |
| 2 ECHO TIME | 1/4, 1/2, 3/4 or 1 beat |
| 3 FEEDBACK | how long echoes repeat |
| 4 FX LEVEL | how loud the effects are |
| 5 ROLL LEN | 1/16 to 1 beat |
| 6 VERB SIZE | room size |
| 7 BUILD LEN | 2, 4, 8 or 16 bars (starts at 8) |
| 8 CRUSH | all the way left is off, turn up for lo-fi crunch |

## Staying in time with Serato

1. **Serato Link (best).** With the GRV6 plugged in, go to Serato's **Setup > DJ Preferences**, turn on **Sync** (Simple or Smart) and **Snap to Beatgrid**. Click **Link** at the top left of Serato's main screen, then press **LINK** on the deck that's playing. The hub shows SYNC: LINK, and fxbox corrects for your sound card's delay.
2. **No Link:** when the sound source is your audio interface, fxbox listens to the music and finds the BPM and beat itself (SYNC: LISTENING).
3. **By hand:** TAP or type the BPM in the hub's Tempo tile. AUTO goes back to 1 or 2.

If the effects still feel a touch early or late, use **Sync nudge** in Audio setup.

## On your real mix (later)

Serato only sends audio to the GRV6, so you need a small USB audio interface (for example a Behringer UMC22). Cable the GRV6 master out into the interface input, and the interface output to your speakers. Then:

```
python fxbox.py --list                 # pick the "Windows WASAPI" numbers
python fxbox.py --in 12 --out 14 --virtual
```

If it crackles, add `--block 512`.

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
