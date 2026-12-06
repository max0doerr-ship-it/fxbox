"""
fxbox Serato mode: the LPD8 drives Serato's own effects over MIDI.

No audio interface needed. fxbox never touches the sound: it sends MIDI to
Serato through a virtual MIDI cable (loopMIDI), and Serato's own FX, loop
rolls, censor and stems make the sound. fxbox adds what Serato can't do on one
button: a build-up whose roll keeps getting shorter while an FX rises, an echo
out that cuts the track on the beat, stem combos, and PANIC.

What fxbox sends (set up once in Serato with MIDI Assign, see the hub):
    Deck 1 on MIDI channel 14, deck 2 on channel 15, same numbers on both.
    notes  0-2   FX slot 1-3 on/off (toggles: fxbox taps once to switch on,
                 once more to switch off)
    notes 10-14  loop roll 1/16, 1/8, 1/4, 1/2, 1 beat (held)
    note  20     censor (held)
    notes 30-33  stems vocals, melody, bass, drums (toggles)
    note  50     Sampler slot 1 play (the snare)
    note  51     Sampler slot 2 play (the kick)
    CC 2         FX slot 3 depth (BUILD's rise)
    CC 10-13     stem levels vocals, melody, bass, drums
    CC 50, 51    Sampler slot 1 / 2 level (snare / kick volume)
"""

import collections
import math
import threading
import time

import fxbox as fx

# ---------------------------------------------------------------------------
# The one fixed layout
# ---------------------------------------------------------------------------

# Effect pads 1-8 (LPD8 program 1). The hub's Customize panel can change them.
PADS = ["ECHO", "KICK BUILD", "ROLL", "SNARE BUILD", "LOOP 1", "LOOP 2", "LOOP 4", "LOOP 8"]
CLASSIC_PADS = ["ECHO", "REVERB", "ROLL", "BASS KILL", "ECHO OUT", "BUILD", "REVERSE", "DRUMS ONLY"]
LOOPS = {"LOOP 1": 1, "LOOP 2": 2, "LOOP 4": 4, "LOOP 8": 8}
# everything a pad can do in the effects layout, in the order the hub lists them
ACTIONS = ["ECHO", "REVERB", "ROLL", "SNARE BUILD", "KICK BUILD", "SNARE ROLL",
           "LOOP 1", "LOOP 2", "LOOP 4", "LOOP 8",
           "BASS KILL", "ECHO OUT", "BUILD", "REVERSE", "DRUMS ONLY"]
STEM_WAIT = 0.03             # s: a stem pad going dark waits this long (mode-switch burst)
GRACE = 0.05            # LOOP / SNARE wait this long, so PANIC (pads 4 + 8) can't start them
SNARE_RATES = [1/2, 1/4, 1/8, 1/16, 1/32]   # SNARE ROLL speed, picked by the SNARE SPEED knob

# Drum build-ups (SNARE BUILD, KICK BUILD): Serato's Sampler plays the drum
# (snare in slot 1, kick in slot 2) on the beat, quarter notes first, then
# faster and faster, and louder, until you let go (the drop).
#   (where in the build, 0..1, hits every this many beats)
DRUM_STEPS = [(0.0, 1.0), (0.5, 1/2), (0.75, 1/4), (0.875, 1/8)]
DRUMS = {"SNARE BUILD": ("SNARE", 1/8), "KICK BUILD": ("KICK", 1/4)}   # pad -> (drum, fastest hit)
DRUM_LENS = [32, 16, 8, 4]   # SPEED knob, slow to fast: 8, 4, 2 or 1 bar build
DRUM_START = 0.55            # a build starts at this much of its VOLUME knob, ends at all of it
# Knobs: each one has a job, set in Customize. The default: top row K1-K4 =
# the drum build-ups' volume and speed, K8 = which deck the effect pads use.
STEM_KNOBS = ["L VOCALS", "L MELODY", "L BASS", "L DRUMS",
              "R VOCALS", "R MELODY", "R BASS", "R DRUMS"]
KNOB_ACTIONS = ["SNARE VOLUME", "SNARE SPEED", "KICK VOLUME", "KICK SPEED", "FX DECK", "OFF"] + STEM_KNOBS
KNOB_NAMES = ["SNARE VOLUME", "SNARE SPEED", "KICK VOLUME", "KICK SPEED",
              "OFF", "OFF", "OFF", "FX DECK"]
KNOB_START = {"SNARE VOLUME": 0.8, "KICK VOLUME": 0.8, "SNARE SPEED": 0.6, "KICK SPEED": 0.6,
              "FX DECK": 0.0, "OFF": 0.0}
KNOB_DEFAULTS = [KNOB_START.get(n, 1.0) for n in KNOB_NAMES]
ROLL_LEN = 1/4          # ROLL pad length (beats)
BUILD_LEN = 32          # BUILD: 8 bars, the usual house build

STEMS = ["VOCALS", "MELODY", "BASS", "DRUMS"]

# The stem pads (LPD8 program 2): top row = deck 1
# (left), bottom row = deck 2 (right), vocals / melody / bass / drums left to
# right. Each hit takes that stem out, the next hit brings it back.
STEM_PADS = ["R VOCALS", "R MELODY", "R BASS", "R DRUMS",
             "L VOCALS", "L MELODY", "L BASS", "L DRUMS"]


def stem_pad(name):
    """'L BASS' -> (deck 0, 'STEM BASS')"""
    side, stem = name.split(" ", 1)
    return (0 if side == "L" else 1), "STEM " + stem


ROLL_LENS = [1/16, 1/8, 1/4, 1/2, 1.0]
BUILD_LENS = fx.BUILD_LENS                  # 2, 4, 8 or 16 bars
# The Serato preset's version (settings serato_mapped): the hub reinstalls it
# by itself when this goes up. 2 = 4.7's loops and snare, 3 = 4.15's kick
# and the Sampler volumes.
PRESET_VERSION = 3
CHANNELS = [13, 14]                         # 0-based: MIDI channels 14 and 15
PORT_NAMES = ["fxbox", "loopmidi", "loopback a", "loopback"]   # loopMIDI, or Windows 11's built-in loopback (fxbox sends into A, Serato listens on B)

PAD_HELP = {
    "ECHO": "Serato's echo (FX slot 1) while held.",
    "REVERB": "Serato's reverb (FX slot 2) while held.",
    "ROLL": "1/4-beat loop roll while held.",
    "BASS KILL": "Takes the bass stem out while held.",
    "ECHO OUT": "Echo on now, the track cuts out on the next beat and only the echo rings. Let go to bring it back.",
    "BUILD": "8-bar build: roll keeps getting shorter while FX slot 3 rises. Let go to drop.",
    "REVERSE": "Plays backwards while held, the track carries on underneath (Serato's censor).",
    "DRUMS ONLY": "Vocals, melody and bass out while held, just the drums play.",
    "SNARE ROLL": "Plays Serato's Sampler slot 1 (load a snare there) on the beat while held, "
                  "at one speed (the SNARE SPEED knob: 1/2 to 1/32 beat).",
    "SNARE BUILD": "Snare build-up (Sampler slot 1): quarter notes, then 8ths, 16ths and 32nds, "
                   "getting louder. Let go to drop. Knobs: SNARE VOLUME, SNARE SPEED (how long the build is).",
    "KICK BUILD": "Kick build-up (Sampler slot 2): quarter notes, then 8ths and 16ths, "
                  "getting louder. Let go to drop. Knobs: KICK VOLUME, KICK SPEED (how long the build is).",
}
for _n, _b in LOOPS.items():
    PAD_HELP[_n] = f"{_b}-beat loop. Press: on. Press again: off."
KNOB_HELP = {n: [f"deck {1 if n[0] == 'L' else 2} {n[2:].lower()}", "stem level (picks the deck)"]
             for n in STEM_KNOBS}
KNOB_HELP.update({
    "SNARE VOLUME": ["Sampler slot 1", "how loud the snare build-up ends"],
    "SNARE SPEED": ["snare build length", "left = 8 bars, right = 1 bar"],
    "KICK VOLUME": ["Sampler slot 2", "how loud the kick build-up ends"],
    "KICK SPEED": ["kick build length", "left = 8 bars, right = 1 bar"],
    "FX DECK": ["effects deck", "left = deck 1, right = deck 2"],
    "OFF": ["", "not used"],
})
for _n in STEM_PADS:
    PAD_HELP[_n] = (f"Deck {1 if _n[0] == 'L' else 2}: {_n[2:].lower()} off. "
                    "Press again to bring it back.")

# ---------------------------------------------------------------------------
# What fxbox sends, and where to click in Serato to map it
# ---------------------------------------------------------------------------

# key: (kind, number, label, where to click in Serato)
#   kind "toggle": Serato switches on/off each press, "hold": on while held,
#   "knob": a CC
LIGHT = (" Then press L on the keyboard (turns its light on), so Serato tells fxbox "
         "when this stem is switched on the GRV6 too.")
TARGETS = collections.OrderedDict([
    ("FX1",   ("toggle", 0, "Echo",    "FX unit {u}: the on/off button of slot 1. Pick Echo in that slot first.")),
    ("FX2",   ("toggle", 1, "Reverb",  "FX unit {u}: the on/off button of slot 2. Pick Reverb in that slot first.")),
    ("FX3",   ("toggle", 2, "Build FX", "FX unit {u}: the on/off button of slot 3. Pick a riser there first (a high-pass filter or noise works well).")),
    ("FX3D",  ("knob",   2, "Build FX amount", "FX unit {u}: the depth knob of slot 3.")),
    ("ROLL0", ("hold",  10, "Roll 1/16", "Deck {d}: loop roll 1/16.")),
    ("ROLL1", ("hold",  11, "Roll 1/8",  "Deck {d}: loop roll 1/8.")),
    ("ROLL2", ("hold",  12, "Roll 1/4",  "Deck {d}: loop roll 1/4.")),
    ("ROLL3", ("hold",  13, "Roll 1/2",  "Deck {d}: loop roll 1/2.")),
    ("ROLL4", ("hold",  14, "Roll 1",    "Deck {d}: loop roll 1 beat.")),
    ("CENSOR", ("hold", 20, "Reverse",   "Deck {d}: Censor.")),
    ("LOOP1", ("hold",  40, "Loop 1",    "Deck {d}: auto loop 1 beat.")),
    ("LOOP2", ("hold",  41, "Loop 2",    "Deck {d}: auto loop 2 beats.")),
    ("LOOP4", ("hold",  42, "Loop 4",    "Deck {d}: auto loop 4 beats.")),
    ("LOOP8", ("hold",  43, "Loop 8",    "Deck {d}: auto loop 8 beats.")),
    ("SNARE", ("toggle", 50, "Snare",    "Sampler slot 1.")),
    ("KICK",  ("toggle", 51, "Kick",     "Sampler slot 2.")),
    ("SNARE LVL", ("knob", 50, "Snare volume", "Sampler slot 1 level.")),
    ("KICK LVL",  ("knob", 51, "Kick volume",  "Sampler slot 2 level.")),
    ("STEM VOCALS", ("toggle", 30, "Vocals off", "Deck {d}: the Vocals stem button." + LIGHT)),
    ("STEM MELODY", ("toggle", 31, "Melody off", "Deck {d}: the Melody stem button." + LIGHT)),
    ("STEM BASS",   ("toggle", 32, "Bass off",   "Deck {d}: the Bass stem button." + LIGHT)),
    ("STEM DRUMS",  ("toggle", 33, "Drums off",  "Deck {d}: the Drums stem button." + LIGHT)),
    ("LVL VOCALS", ("knob", 10, "Vocals level", "Deck {d}: the Vocals stem level.")),
    ("LVL MELODY", ("knob", 11, "Melody level", "Deck {d}: the Melody stem level.")),
    ("LVL BASS",   ("knob", 12, "Bass level",   "Deck {d}: the Bass stem level.")),
    ("LVL DRUMS",  ("knob", 13, "Drums level",  "Deck {d}: the Drums stem level.")),
])


def knob_forward(name):
    """A stem knob -> (deck, CC target), else None."""
    if name in STEM_KNOBS:
        side, stem = name.split(" ", 1)
        return (0 if side == "L" else 1), "LVL " + stem
    return None


def knob_deck(name, v):
    """The deck a knob turn points the effect pads at, else None."""
    if name in STEM_KNOBS:
        return 0 if name[0] == "L" else 1
    if name == "FX DECK":
        return 0 if v < 0.5 else 1
    return None


def drum_rate(progress, fastest):
    """Beats between drum hits this far into a build."""
    r = 1.0
    for at, rate in DRUM_STEPS:
        if progress >= at:
            r = rate
    return max(r, fastest)


def pick(options, v):
    return fx.pick(options, v)


def message_for(deck, key, on=True, value=None):
    """The MIDI message(s) for one target, as (type, channel, number, value)."""
    kind, num, _, _ = TARGETS[key]
    ch = CHANNELS[deck]
    if kind == "knob":
        return [("control_change", ch, num, int(value))]
    # releases are Note On with velocity 0: Serato's "Note On" mappings
    # (fxbox's preset) see both the press and the release that way
    if kind == "toggle":            # a tap: press and release
        return [("note_on", ch, num, 127), ("note_on", ch, num, 0)]
    return [("note_on", ch, num, 127 if on else 0)]


STEM_NOTES = {TARGETS["STEM " + st][1]: "STEM " + st for st in STEMS}


def heard_from_serato(data):
    """Raw MIDI bytes Serato sent back to fxbox's port -> (deck, key, lit) for
    a stem button's light, else None. Serato lights a mapped button on the
    same channel and note it was mapped with (127 on, 0 off)."""
    if len(data) < 3:
        return None
    kind, ch, note, vel = data[0] & 0xF0, data[0] & 15, data[1], data[2]
    if kind not in (0x90, 0x80) or ch not in CHANNELS or note not in STEM_NOTES:
        return None
    return CHANNELS.index(ch), STEM_NOTES[note], kind == 0x90 and vel > 0


# ---------------------------------------------------------------------------
# Tempo: Serato Link, or tap / typed BPM
# ---------------------------------------------------------------------------

class Clock:
    def __init__(self, link=None, bpm=fx.DEFAULT_BPM):
        self.link = link
        self.pref = "auto"           # "auto" = Link when Serato is linked
        self.manual_bpm = float(bpm)
        self.anchor = time.perf_counter()
        self.taps = []
        self.nudge = 0.0             # seconds: + = effects later

    def linked(self):
        return self.pref != "manual" and self.link is not None and self.link.peers() > 0

    def mode(self):
        return "LINK" if self.linked() else "MANUAL"

    def bpm_beat(self, now):
        """Tempo and beat position at perf_counter time `now`."""
        if self.linked():
            tb = self.link.tempo_beat()
            if tb:
                bpm, beat = tb
                beat += (now - time.perf_counter()) * bpm / 60.0
                return bpm, beat - self.nudge * bpm / 60.0
        bpm = self.manual_bpm
        return bpm, (now - self.anchor - self.nudge) * bpm / 60.0

    def next_beat(self, now):
        """When the next beat lands. Pressed just after a beat (within a
        sixteenth) counts as on it, so a slightly late hit isn't a beat late."""
        bpm, beat = self.bpm_beat(now)
        frac = beat - math.floor(beat)
        if frac < 0.25:
            return now
        return now + (1.0 - frac) * 60.0 / bpm

    def set_manual(self, bpm):
        bpm = float(bpm)
        if abs(bpm - self.manual_bpm) > 1e-6:
            # keep the beat where it is while the tempo changes
            now = time.perf_counter()
            _, beat = self.bpm_beat(now)
            self.manual_bpm = bpm
            self.anchor = now - self.nudge - beat * 60.0 / bpm

    def tap(self, t=None):
        t = time.perf_counter() if t is None else t
        if self.taps and t - self.taps[-1] > 2.0:
            self.taps = []
        self.taps = (self.taps + [t])[-8:]
        if len(self.taps) >= 2:
            gaps = sorted(b - a for a, b in zip(self.taps, self.taps[1:]))
            bpm = 60.0 / gaps[len(gaps) // 2]
            while bpm < 70:
                bpm *= 2
            while bpm > 200:
                bpm /= 2
            self.manual_bpm = round(bpm, 1)
        self.anchor = t - self.nudge       # the tap is a beat
        self.pref = "manual"


# ---------------------------------------------------------------------------
# The brain: pads and knobs in, MIDI to Serato out
# ---------------------------------------------------------------------------

class Brain:
    """Each tick works out what Serato should be doing right now (which FX
    are on, which roll is held, which stems are out, on which deck) and sends
    only the changes. Two pads wanting the same thing share it, so letting go
    of one doesn't switch off the other, and PANIC (nothing held) switches
    everything fxbox turned on back off."""

    def __init__(self, controls, send, clock, layout="fx"):
        self.layout = layout             # "fx" or "stems"
        self.latched = set()             # STEMS layout: (deck, key) switched off
        self.panic_seen = controls.panic_at
        self.c = controls
        self.send = send                 # send((type, channel, number, value))
        self.clock = clock
        self.state = {}                  # (deck, key) -> True while switched on
        self.cc = {}                     # (deck, key) -> last CC value sent
        self.started = {}                # pad name -> (press counter, time)
        self.knob_last = list(controls.knobs)
        self.deck = 0
        self.errors = 0
        self.bpm, self.beat = clock.manual_bpm, 0.0
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()    # poke(): a pad or knob moved, act now
        self.loop_latched = None         # LOOP pad tapped: that loop stays on
        self.loop_press = {}             # LOOP pad name -> press counter seen
        self.loop_at = 0.0               # when the loop was switched on
        self.loop_deck = 0               # ... and on which deck
        self.loop_seen = controls.counter   # presses before this don't count
        self.stem_back = []              # (pad, time): stem pads gone dark, waiting
        self.snare_step = None           # SNARE ROLL: last grid step it played
        self.drum = {}                   # SNARE / KICK BUILD pad -> where its build is

    # ---- sending --------------------------------------------------------------
    def _emit(self, deck, key, on=True, value=None):
        for m in message_for(deck, key, on, value):
            self.send(m)

    def _set(self, deck, key, on):
        self._emit(deck, key, on)
        if on:
            self.state[(deck, key)] = True
        else:
            self.state.pop((deck, key), None)

    # ---- one step -------------------------------------------------------------
    def want(self, now):
        """What Serato should be doing now: {key: True} and {cc key: value}."""
        held = self.c.snapshot()
        stamps = self.c.stamp_snapshot()
        bpm, beat = self.clock.bpm_beat(now)
        self.bpm, self.beat = bpm, beat

        self._loops(held, stamps, now)
        for name in ("ECHO OUT", "BUILD"):           # remember when they started
            cnt = held.get(name)
            if cnt is None:
                self.started.pop(name, None)
            elif self.started.get(name, (None,))[0] != cnt:
                t0 = min(now, stamps.get(name, now))
                if name == "ECHO OUT":
                    t0 = self.clock.next_beat(t0)
                self.started[name] = (cnt, t0)

        on, ccs = set(), {}
        if "ECHO" in held or "ECHO OUT" in held:
            on.add("FX1")
        if "REVERB" in held:
            on.add("FX2")
        roll = None                                   # (press counter, length)
        if "ROLL" in held:
            roll = (held["ROLL"], ROLL_LEN)
        if "BUILD" in held:
            beats = max(0.0, now - self.started["BUILD"][1]) * bpm / 60.0
            p = min(1.0, beats / BUILD_LEN)
            on.add("FX3")
            ccs["FX3D"] = int(round(127 * p))
            if roll is None or held["BUILD"] > roll[0]:
                roll = (held["BUILD"], fx.build_roll_len(p))
        if roll:
            on.add(f"ROLL{ROLL_LENS.index(roll[1])}")
        if "REVERSE" in held:
            on.add("CENSOR")
        out = set()
        if "BASS KILL" in held:
            out.add("BASS")
        if "DRUMS ONLY" in held:
            out |= {"VOCALS", "MELODY", "BASS"}
        if "ECHO OUT" in held and now >= self.started["ECHO OUT"][1]:
            out |= set(STEMS)
        on |= {"STEM " + s for s in out}
        return {(self.deck, key) for key in on} | self._loop_on(now), ccs

    def _loop_on(self, now):
        """The loop stays on its own deck, and keeps going while the stem
        pads are used."""
        loop = self._loop_now(now)
        return {(self.loop_deck, "LOOP%d" % LOOPS[loop])} if loop else set()

    def _loops(self, held, stamps, now):
        """LOOP pads: one press turns the loop on, the next press turns it
        off (pressing another LOOP pad switches to that loop)."""
        with self.c.lock:
            presses = {n: self.c.presses.get(n) for n in LOOPS}
        for name in sorted(LOOPS, key=lambda n: presses[n] or 0):
            cnt = presses[name]
            if cnt is not None and self.loop_press.get(name) != cnt:
                first = name not in self.loop_press
                self.loop_press[name] = cnt          # a new press
                if first and cnt <= self.loop_seen:
                    continue                         # pressed before fxbox started watching
                if self.loop_latched == name:
                    self.loop_latched = None
                else:
                    self.loop_latched = name
                    self.loop_at = stamps.get(name, now)
                    self.loop_deck = self.deck

    def _loop_now(self, now):
        """The loop Serato should be playing (after GRACE, so PANIC on pads
        4 + 8 never starts LOOP 8)."""
        if self.loop_latched and now - self.loop_at >= GRACE:
            return self.loop_latched
        return None

    def knob_value(self, job):
        """The value of the first knob doing this job (its start value if no
        knob has it)."""
        names = self.c.knob_names
        return self.c.knobs[names.index(job)] if job in names else KNOB_START.get(job, 1.0)

    def _level(self, drum, v):
        """Sampler slot level (0..1), sent only when it changes."""
        v = int(round(127 * max(0.0, min(1.0, v))))
        if self.cc.get((0, drum + " LVL")) != v:
            self.cc[(0, drum + " LVL")] = v
            self._emit(0, drum + " LVL", value=v)

    def _hit(self, drum):
        for m in message_for(0, drum):
            self.send(m)

    def _grace(self, name):
        """PANIC is pads 4 + 8: a drum on one of those pads waits GRACE so
        PANIC never fires a stray hit. Other pads start straight away."""
        names = self.c.pad_names
        return GRACE if name in names and names.index(name) in fx.PANIC_COMBO else 0.0

    def _drums(self, now):
        """SNARE ROLL (one speed) and the SNARE / KICK BUILD build-ups."""
        held, stamps = self.c.snapshot(), self.c.stamp_snapshot()
        _, beat = self.clock.bpm_beat(now)
        # SNARE ROLL: Sampler slot 1 on the grid at the SNARE SPEED rate
        if "SNARE ROLL" not in held or now - stamps.get("SNARE ROLL", now) < self._grace("SNARE ROLL"):
            self.snare_step = None
        else:
            rate = pick(SNARE_RATES, self.knob_value("SNARE SPEED"))
            step = math.floor(beat / rate + 1e-6)
            if self.snare_step is None or step != self.snare_step[0]:
                self._level("SNARE", self.knob_value("SNARE VOLUME"))
                self._hit("SNARE")
            self.snare_step = (step, rate)
        # build-ups
        for name, (drum, fastest) in DRUMS.items():
            cnt = held.get(name)
            st = self.drum.get(name)
            if cnt is None:
                self.drum.pop(name, None)
                continue
            if st is None or st["cnt"] != cnt:
                t0 = min(now, stamps.get(name, now))
                _, b = self.clock.bpm_beat(t0)
                # pressed just after a beat (within a sixteenth) counts as on it
                b0 = math.floor(b) if b - math.floor(b) < 0.25 else math.ceil(b)
                st = self.drum[name] = {"cnt": cnt, "t0": t0, "b0": b0, "next": float(b0)}
            if now - st["t0"] < self._grace(name):
                continue
            length = pick(DRUM_LENS, self.knob_value(drum + " SPEED"))
            if st["next"] - beat > 4:                 # the beat jumped back (tempo / Link)
                st["next"] = float(math.ceil(beat))
            p = min(1.0, max(0.0, beat - st["b0"]) / length)
            self._level(drum, self.knob_value(drum + " VOLUME") * (DRUM_START + (1 - DRUM_START) * p))
            if beat >= st["next"] - 1e-6:
                self._hit(drum)
                while st["next"] <= beat + 1e-6:      # never a burst of late hits
                    st["next"] += drum_rate((st["next"] - st["b0"]) / length, fastest)

    def want_stems(self, flips=()):
        """Stem pads (LPD8 program 2): each stem follows its pad's light."""
        for i, out in flips:
            dk = stem_pad(STEM_PADS[i])
            self.latched = self.latched | {dk} if out else self.latched - {dk}
        return set(self.latched), {}

    def tick(self, now=None):
        now = time.perf_counter() if now is None else now
        with self.lock:
            flips = []
            for ev, t in self.c.pop_events():
                if ev == "tap":
                    self.clock.tap(now - max(0.0, time.monotonic() - t))
                elif ev.startswith("stem"):              # lit pad: stem out / back
                    i, lit = ev[4:].split("=")
                    if lit == "1":
                        flips.append((int(i), True))
                    else:                                # wait: maybe a mode switch
                        self.stem_back.append((int(i), t))
            flips += self._stems_back()
            if self.c.panic_at != self.panic_seen:     # PANIC: every stem back, loops off
                self.panic_seen = self.c.panic_at
                self.latched.clear()
                self.loop_latched = None
            k = self.c.knobs
            # the effect pads work on the deck you last touched (a stem knob
            # or stem pad), deck 1 to start with
            # ... but never while an effect pad is held, so turning the other
            # deck's knob mid-echo doesn't move the echo across
            names = list(self.c.knob_names)
            if not any(n in ACTIONS for n in self.c.snapshot()):
                for i in range(8):
                    if k[i] != self.knob_last[i]:
                        d = knob_deck(names[i], k[i])
                        if d is not None:
                            self.deck = d
                if flips:
                    f = flips[-1]
                    self.deck = stem_pad(STEM_PADS[f[0]])[0]
            deck = self.deck
            if self.layout == "stems":
                on, ccs = self.want_stems(flips)
                on |= self._loop_on(now)
                self.bpm, self.beat = self.clock.bpm_beat(now)
            else:
                on, ccs = self.want(now)
                self.want_stems(flips)        # program 2 pads still switch stems
                on |= self.latched            # stems switched off in the stems layout stay off
                self._drums(now)
            # switch off first (old roll before the new one, the old deck's
            # effects when K8 moves), then switch on
            for dk in sorted(self.state):
                if dk not in on:
                    self._set(dk[0], dk[1], False)
            for dk in sorted(on):
                if dk not in self.state:
                    self._set(dk[0], dk[1], True)
            for key, v in ccs.items():
                if self.cc.get((deck, key)) != v:
                    self.cc[(deck, key)] = v
                    self._emit(deck, key, value=v)
            # stem level knobs go straight through to Serato when turned
            for i in range(8):
                fwd = knob_forward(names[i])
                if fwd and k[i] != self.knob_last[i]:
                    d, key = fwd
                    v = int(round(127 * k[i]))
                    if self.cc.get((d, key)) != v:
                        self.cc[(d, key)] = v
                        self._emit(d, key, value=v)
            self.knob_last = list(k)

    def all_off(self):
        """Switch off everything fxbox switched on (when stopping)."""
        with self.lock:
            for (d, key) in sorted(self.state):
                try:
                    self._set(d, key, False)
                except Exception:
                    pass
            self.state.clear()

    def stems(self):
        """Which stems are out on each deck, as fxbox believes Serato has them."""
        with self.lock:
            return [{st: (d, "STEM " + st) in self.state for st in STEMS} for d in (0, 1)]

    def track_loaded(self, deck, keep=False):
        """A new song on this deck: Serato has all its stems playing again.
        keep: switch the stems that were out back out on the new song, so
        the LPD8's lit pads still match. Else forget them. True if any were."""
        with self.lock:
            mine = {dk for dk in self.state if dk[0] == deck and dk[1].startswith("STEM ")}
            mine |= {dk for dk in self.latched if dk[0] == deck}
            for dk in mine:
                self.state.pop(dk, None)     # Serato has them in now
            if not keep:
                self.latched -= mine
        if keep and mine:
            self.poke()                      # next tick sends them out again
        return bool(mine)

    def _stems_back(self):
        """Lit pads going dark bring stems back, but leaving CC mode on the
        LPD8 lets go of every pad at once: that burst must not touch stems.
        Each 'back' waits STEM_WAIT; four or more pads at once are dropped."""
        if not self.stem_back:
            return []
        now = time.monotonic()
        first = self.stem_back[0][1]
        if len({i for i, _ in self.stem_back}) >= 4:
            self.stem_back.clear()               # mode switch: ignore it
            return []
        if now - first < STEM_WAIT:
            return []
        out = [(i, False) for i, _ in self.stem_back]
        self.stem_back.clear()
        return out

    def poke(self):
        """A pad or knob changed: tick straight away instead of waiting."""
        self.wake.set()

    def busy(self):
        """Something is timed (BUILD's roll, ECHO OUT waiting for the beat)."""
        held = self.c.snapshot()
        return bool(self.started) or bool(self.stem_back) or \
            any(n in held for n in ("SNARE ROLL", *DRUMS, *LOOPS))

    def run(self):
        """Ticks the moment a pad or knob changes (poke), and every 2 ms while
        BUILD or ECHO OUT run. Otherwise it sleeps, so it costs almost no CPU."""
        def loop():
            while not self.stop.is_set():
                self.wake.wait(0.002 if self.busy() else 0.05)
                self.wake.clear()
                try:
                    self.tick()
                except Exception:
                    self.errors += 1
                    if self.errors == 1:
                        import traceback
                        fx_log(traceback.format_exc())
                    self.stop.wait(0.05)
        threading.Thread(target=loop, daemon=True, name="serato-brain").start()
        return self

    # ---- for the hub ------------------------------------------------------------
    def labels(self):
        out = []
        for name, v in zip(self.c.knob_names, self.c.knobs):
            if name.endswith(" SPEED"):
                bars = pick(DRUM_LENS, v) // 4
                out.append(f"{bars} bar" + ("s" if bars > 1 else ""))
            elif name == "FX DECK":
                out.append("deck 1" if v < 0.5 else "deck 2")
            elif name == "OFF":
                out.append("")
            else:
                out.append(f"{round(100 * v)}%")
        return out

    def status(self):
        with self.lock:
            if self.layout != "fx":
                active = [f"{'L' if d == 0 else 'R'} {TARGETS[key][2].lower()}"
                          for (d, key) in sorted(self.state)]
            else:
                active = [TARGETS[key][2] for (d, key) in sorted(self.state) if d == self.deck]
            fx_on = [[TARGETS[key][2] for (d, key) in sorted(self.state)
                      if d == i and not key.startswith("STEM ")] for i in (0, 1)]
        return {"bpm": self.bpm, "mode": self.clock.mode(), "beat": self.beat, "page": 0,
                "held": (list(self.c.snapshot()) if self.layout == "fx" else
                         [n for n in STEM_PADS if stem_pad(n) in self.latched
                          or n in self.c.snapshot()]),
                "armed": None,
                "knobs": list(self.c.knobs), "level": 0, "active": active,
                "labels": self.labels(), "deck": self.deck + 1,
                "stems": self.stems(), "fx_on": fx_on}


def fx_log(text):
    import logging
    logging.getLogger("hub").error("serato brain: %s", text)
