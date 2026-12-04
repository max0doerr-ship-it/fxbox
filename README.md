# fxbox

Play Serato's own effects and stems from an Akai LPD8, with one-button combos Serato can't do on its own: a build-up whose roll keeps getting shorter while an FX rises, an echo out that cuts the track on the beat, stem pads for both decks, and PANIC. No audio interface needed: fxbox sends MIDI to Serato through its own virtual **fxbox** MIDI port, and Serato makes the sound.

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

The preset uses Serato 5.1's own command names. The stem buttons follow a known-working Serato 5 stems mapping; the FX, roll and censor entries are built from Serato's command list and haven't been tried on a real setup yet, so if a pad does nothing, say which. Serato has no MIDI command for stem levels, so the knobs aren't in the preset. Mapping by hand is still there (Setup > How > Map by hand instead).

What fxbox sends: deck 1 on MIDI channel 14, deck 2 on channel 15. Notes 0–2 switch FX slots 1–3, notes 10–14 are loop rolls 1/16 to 1 beat, note 20 censor, notes 30–33 the vocals, melody, bass and drums stems. CC 2 is FX slot 3's depth (BUILD) and CC 10–13 the four stem levels.

FX slots and stems are on/off buttons in Serato: fxbox presses them once to switch on and once more to switch off.

**Following the GRV6:** Serato lights a mapped button by sending a message back to the **fxbox** port. With **Setup > MIDI > Enable output lighting** ticked and **L** pressed while mapping each stem button, fxbox hears when a stem is switched in Serato or on the GRV6 and keeps in step. It learns which way round the light works the first two times you switch a stem from the LPD8, then remembers it. This only works on fxbox's own "fxbox" port (a loopMIDI port would echo fxbox's own messages back). The LPD8's own pad lights can't follow it. FX slots are not followed: if you switch one by hand while fxbox holds it, press it once more by hand.

## The layout

The LPD8's own **NOTE / CC** buttons pick what the pads do (PROG CHNG does nothing) (they light up, so you always know):

- **NOTE: effects** (below).
- **CC: stems.** Top row = deck 1 (left), bottom row = deck 2 (right), vocals, melody, bass, drums from left to right. Hit a pad to take that stem out, hit it again to bring it back.

**Lit stem pads:** press **Set up LPD8 lights** in the hub once. fxbox writes two programs to the LPD8 (the same thing Akai's editor does). Then **PROGRAM + pad 2** on the LPD8 gives you the stem pads, coloured by stem (vocals blue, melody green, bass orange, drums purple) and **red while that stem is out**. **PROGRAM + pad 1** goes back to the effect pads. The LPD8 can't take light changes from a computer while you play, so the lights come from its own toggle mode: after PANIC a red pad stays red until you hit it.

Stems you take out stay out when you go back to NOTE. PANIC brings everything back. The knobs are the same in every mode. The effect pads work on the deck you last touched (a stem knob or stem pad), deck 1 to start with.

**Effect pads (NOTE, hold):**

| Top row | Pad 5 ECHO OUT | Pad 6 BUILD | Pad 7 REVERSE | Pad 8 DRUMS ONLY |
|---|---|---|---|---|
| **Bottom row** | **Pad 1 ECHO** | **Pad 2 REVERB** | **Pad 3 ROLL** | **Pad 4 BASS KILL** |

- **ECHO / REVERB:** Serato's echo (FX slot 1) or reverb (slot 2) while held.
- **ROLL:** 1/4-beat loop roll while held.
- **BASS KILL:** the bass stem out while held.
- **ECHO OUT:** echo on straight away. On the next beat the track cuts out (all stems off) and only the echo rings. Let go to bring it back.
- **BUILD:** a loop roll that keeps getting shorter (1 beat down to 1/16) over 8 bars while FX slot 3 rises. Let go for the drop.
- **REVERSE:** Serato's censor. Plays backwards while held, and the track carries on underneath.
- **DRUMS ONLY:** vocals, melody and bass out while held.
- **PANIC: pads 4 + 8 together.** Everything fxbox switched on in Serato goes off at once.

Two pads can share one thing (ECHO and ECHO OUT both use the echo, BASS KILL and DRUMS ONLY both use stems). Letting go of one doesn't switch off the other.

**Knobs:**

Stem levels, laid out like the stem pads: the top row is deck 1 (left), the bottom row deck 2 (right).

| | Vocals | Melody | Bass | Drums |
|---|---|---|---|---|
| **Top row (deck 1)** | K1 | K2 | K3 | K4 |
| **Bottom row (deck 2)** | K5 | K6 | K7 | K8 |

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

Pad lights: the MK2 doesn't let a computer light single pads while you play. fxbox's **Set up LPD8 lights** button writes programs 1 and 2 instead (program 1 effect pads, program 2 lit stem toggles). It overwrites whatever was in programs 1 and 2.

## Testing without a sound card

`python fxbox.py --render test.wav` plays every effect in turn on the demo beat and saves it as a WAV.

## Self-test

`python tests.py` checks every effect, PANIC, true bypass, the limiter, pad timing and the beat finder, with no sound card needed. Update runs it on the new version before switching to it.

## Updates

fxbox is kept in a private GitHub repository. Press **Stop**, then **Update** in the hub to get the newest version: it pulls the changes, runs the self-test (and stays on your current version if it fails), installs new Python packages only if `requirements.txt` changed, and restarts the hub. When the hub starts, it checks once and shows "Update available" in the status line. Nothing updates unless you press the button, and your `settings.json` is never touched.

See `CHANGELOG.txt` for what changed in each version.
