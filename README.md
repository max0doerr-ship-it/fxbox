# fxbox

Play Serato's own effects and stems from an Akai LPD8, with one-button combos Serato can't do on its own: a build-up whose roll keeps getting shorter while an FX rises, an echo out that cuts the track on the beat, stem pads for both decks, and PANIC. No audio interface needed: fxbox sends MIDI to Serato through its own virtual **fxbox** MIDI port, and Serato makes the sound.

(The hub always drives Serato. `python fxbox.py` still runs the old stand-alone demo engine with its own sound, for testing.)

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

- see that fxbox is **LIVE** (top right). To stop it, **hold** that button for a second; a click alone does nothing, so you can't stop it by accident. If it's ever stopped, hitting any LPD8 pad starts it again by itself
- pick the **mode**: **Serato's FX** (the LPD8 drives Serato, the default) or **fxbox (demo)** (fxbox's own sound)
- set up Serato with one ready-made preset (**Install** in Setup)
- see **tempo**, whether it's **following Serato** over Link, whether the **LPD8 is connected**, CPU and audio glitches
- watch every **MIDI message coming in**, from the LPD8 or the virtual one
- play the built-in **Test pad** (the virtual LPD8), and open the **changelog** and the **error log**
- press **Update** to get the newest version from GitHub

You can close the hub window. fxbox keeps running in the background while Serato is in focus. Double-click the fxbox icon again to bring the hub back, and use **Quit fxbox** in the hub to close it fully. Tick "Start the effects as soon as the hub opens" if you want it to start by itself.

If nothing opens, double-click **`fxbox hub (show errors).bat`** instead. It keeps a window open with any error text.

The **Test pad** in the hub (show or hide it with the Test pad button) and the phone page http://127.0.0.1:8765/pad are the virtual LPD8. Both send exactly the same MIDI notes and knob CCs as a real LPD8 MK2 (pads: notes 36–43, knobs: CC 70–77), through the same code, so whatever works on screen works on the hardware.

## Serato setup (once)

1. In the hub's Serato setup card, press **Install MIDI cable** (once). It installs loopMIDI's driver with winget, and Windows asks once for permission. From then on fxbox makes its own **fxbox** MIDI port every time it runs: you never open loopMIDI. (A loopMIDI port you made yourself, or Windows 11's built-in MIDI loopback, also work.)
2. Press **Install** next to **Serato preset** in the hub's Setup card. fxbox writes a ready-made Serato MIDI preset (Music\_Serato_\MIDI\Xml\fxbox.xml; an old one is kept as fxbox.xml.bak).
3. Open Serato with fxbox already running (Serato only looks for MIDI ports when it starts). In **Setup > MIDI**: turn on **fxbox**, tick **Enable output lighting**, pick the **fxbox** preset and press **Load**.
4. Pick the FX in **FX unit 1** (used for deck 1) and **FX unit 2** (deck 2): slot 1 **Echo**, slot 2 **Reverb**, slot 3 a **riser** (a high-pass filter or noise).

The preset uses Serato 5.1's own command names. The stem buttons follow a known-working Serato 5 stems mapping; the FX, roll and censor entries are built from Serato's command list and haven't been tried on a real setup yet, so if a pad does nothing, say which. Serato has no MIDI command for stem levels, so the stem knobs aren't in the preset.

What fxbox sends: deck 1 on MIDI channel 14, deck 2 on channel 15. Notes 0–2 switch FX slots 1–3, notes 10–14 are loop rolls 1/16 to 1 beat, note 20 censor, notes 30–33 the vocals, melody, bass and drums stems. Notes 40–43 are auto loops 1–8 beats, notes 50 and 51 play Sampler slots 1 and 2 (snare, kick). CC 2 is FX slot 3's depth (BUILD), CC 10–13 the four stem levels and CC 50 / 51 the Sampler slot 1 / 2 levels.

FX slots and stems are on/off buttons in Serato: fxbox presses them once to switch on and once more to switch off.

**New songs:** Serato lights a deck's four stem buttons at once on fxbox's port when a track loads (with **Setup > MIDI > Enable output lighting** ticked). fxbox uses that to reset the deck's stems. It doesn't follow single stem changes made on the GRV6.

## The layout

The LPD8's own **NOTE / CC** buttons pick what the pads do (PROG CHNG does nothing) (they light up, so you always know):

- **NOTE: effects** (below).
- **CC: stems.** Top row = deck 1 (left), bottom row = deck 2 (right), vocals, melody, bass, drums from left to right. Hit a pad to take that stem out, hit it again to bring it back.

**Pad lights:** press **Set up** next to Pad lights in the hub once. fxbox writes two programs to the LPD8: **PROGRAM + pad 1 = effects** (hold pads) and **PROGRAM + pad 2 = stems** (toggle pads, red while a stem is out). NOTE or CC doesn't matter. The screen follows on your first pad hit. When a new song loads on a deck, fxbox resets that deck's stems and re-sends program 2 so its lit pads go dark.

Stems you take out stay out when you go back to NOTE. PANIC brings everything back. The knobs are the same in every mode. The effect pads work on the deck you last touched (a stem knob or stem pad), deck 1 to start with.

**Effect pads (PROGRAM + pad 1, toggle).** Tap a pad: its effect switches on. Tap it again: off. Tap another pad of the same type (another kick speed, another roll) and the first one switches off, so tapping KICK 1/4 then KICK 1/8 jumps the kick to 1/8. In **Customize** each pad can be set back to **HOLD** (plays only while held). The default layout; change any pad in **Customize**:

| Top row | Pad 5 SNARE 1/4 | Pad 6 SNARE 1/8 | Pad 7 SNARE 1/16 | Pad 8 SNARE 1/32 |
|---|---|---|---|---|
| **Bottom row** | **Pad 1 KICK 1/4** | **Pad 2 KICK 1/8** | **Pad 3 KICK 1/16** | **Pad 4 KICK 1/32** |

- **Drum pads (RMX style):** the snare or kick plays on the beat at that pad's speed until you tap it again. For a build-up, tap 1/4, then 1/8, 1/16, 1/32: each tap moves the drum to the new speed. Tap the last pad again for the drop. Snare and kick are separate, so both can roll at once. (On HOLD pads it's the old way: hold and slide, let go for the drop.) The drums play from Serato's Sampler: put `samples/fxbox snare.wav` in Sampler slot 1 and `samples/fxbox kick.wav` in slot 2 (or your own snare and kick), slots on Trigger. 
- **ECHO OUT** (in Customize; the GRV6 has its own echo out, so it's no longer a default pad): echo on straight away. On the next beat the track cuts out (all stems off) and only the echo rings. Let go to bring it back.
- Also in Customize: **ECHO**, **REVERB**, **ROLL**, **LOOP 1 / 2 / 4 / 8** (press on, press again off), **BASS KILL**, **BUILD** (a roll that keeps getting shorter while FX slot 3 rises), **REVERSE** (censor), **DRUMS ONLY**.
- **PANIC: pads 4 + 8 hit together.** Everything fxbox switched on in Serato goes off at once. Holding pad 8 and hitting pad 4 later doesn't count, so a snare 1/32 into an echo out is fine.

Two pads can share one thing (ECHO and ECHO OUT both use the echo, BASS KILL and DRUMS ONLY both use stems). Letting go of one doesn't switch off the other.

**Knobs** (the same in both programs; change them in **Customize**): top row K1 **SNARE VOLUME**, K2 **SNARE RATE**, K3 **SNARE ROLLOUT**, K4 **FX DECK**; bottom row K5 **KICK VOLUME**, K6 **KICK RATE**, K7 **KICK ROLLOUT**, K8 **KEY** (the effects deck's key, a semitone per step, middle = original; Serato's Sampler can't be retuned over MIDI, so it moves the track). VOLUME is the Sampler slot level (it glides, so fast turns stay smooth). RATE clicks between locked on-beat speeds, counted from where the knob sat when you pressed the pad: x1/4, x1/2, x1 (the pad's own speed), x2, x4, about a fifth of a turn per step. ROLLOUT: after you let go the drum keeps rolling and fades out over off / 1/2 beat / 1 beat / 2 beats / 1 bar. FX DECK: left = the effect pads work on deck 1, right = deck 2. A knob can also be a stem level (L/R VOCALS, MELODY, BASS, DRUMS), but Serato has no MIDI command for stem levels, so those only pick the deck.

The **Cheat sheet** button in the hub shows all of this on one page you can print.

## Staying in time with Serato

Rolls are timed by Serato itself. BUILD's length and ECHO OUT's cut need the BPM and beat:

1. **Serato Link (best).** With the GRV6 plugged in, go to Serato's **Setup > DJ Preferences**, turn on **Sync** (Simple or Smart) and **Snap to Beatgrid**. Click **Link** at the top left of Serato's main screen, then press **LINK** on the deck that's playing. The hub shows SYNC: LINK.
2. **By hand:** TAP on the beat or type the BPM in the hub's Tempo tile. AUTO goes back to Link.

If ECHO OUT feels a touch early or late, use **Nudge** in the Tempo tile.

## Stand-alone demo engine (fxbox makes the sound)

Run `python fxbox.py` on its own (not the hub). The pads play fxbox's own effects (ECHO, REVERB, ROLL, BASS KILL, ECHO OUT, BUILD, BACKSPIN, VINYL STOP, with FILTER, ECHO TIME, FEEDBACK, FX LEVEL, ROLL LEN, VERB SIZE, BUILD LEN and CRUSH on the knobs). It plays the demo beat, or processes a USB audio interface's input if you ever add one. Without Link it finds the beat by listening.

## Real LPD8 (MK2)

fxbox is set up for the LPD8 MK2 on its default program 1, with **NOTE** for effects and **CC** for stems (PROG CHNG does nothing). Plug it in and run fxbox. It finds anything named "LPD8", and it works whichever window is in front.

If pads or knobs don't respond, run `python fxbox.py --monitor`, press them, and put the numbers you see into the `PADS` and `KNOBS` lists at the top of `fxbox.py`. The real pad and the on-screen pad work at the same time. An original LPD8 (MK1) works too: its knob numbers (CC 1–8) are also accepted.

Pad lights: the MK2 doesn't let a computer light single pads while you play. the **Set up** button next to Pad lights writes programs 1 and 2 instead (program 1 effect pads, program 2 lit stem toggles). It overwrites whatever was in programs 1 and 2.

## Testing without a sound card

`python fxbox.py --render test.wav` plays every effect in turn on the demo beat and saves it as a WAV.

## Self-test

`python tests.py` checks every effect, PANIC, true bypass, the limiter, pad timing and the beat finder, with no sound card needed. Update runs it on the new version before switching to it.

## Updates

fxbox is kept in a private GitHub repository. Press **Update** in the hub to get the newest version: it pulls the changes, runs the self-test (and stays on your current version if it fails), installs new Python packages only if `requirements.txt` changed, and restarts the hub. When the hub starts, it checks once and shows "Update available" in the status line. Nothing updates unless you press the button, and your `settings.json` is never touched.

See `CHANGELOG.txt` for what changed in each version.
