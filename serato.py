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
# Default: RMX-style drums. Top row = snare, bottom row = kick, slow to fast
# left to right: slide across a row for a build-up. Pad 4 = ECHO OUT.
PADS = ["KICK 1/4", "KICK 1/8", "KICK 1/16", "KICK 1/32",
        "SNARE 1/4", "SNARE 1/8", "SNARE 1/16", "SNARE 1/32"]
CLASSIC_PADS = ["ECHO", "REVERB", "ROLL", "BASS KILL", "ECHO OUT", "BUILD", "REVERSE", "DRUMS ONLY"]
LOOPS = {"LOOP 1": 1, "LOOP 2": 2, "LOOP 4": 4, "LOOP 8": 8}
# everything a pad can do in the effects layout, in the order the hub lists them
DRUM_RATES = {"1/4": 1.0, "1/8": 1/2, "1/16": 1/4, "1/32": 1/8}   # name -> beats between hits
# drum pad -> (drum, beats between hits)
DRUM_PADS = {f"{d} {r}": (d, b) for d in ("SNARE", "KICK") for r, b in DRUM_RATES.items()}
ACTIONS = list(DRUM_PADS) + ["ECHO", "REVERB", "ROLL", "LOOP 1", "LOOP 2", "LOOP 4", "LOOP 8",
                             "BASS KILL", "ECHO OUT", "BUILD", "REVERSE", "DRUMS ONLY"]
# pads from older versions -> what they are now
OLD_PADS = {"SNARE ROLL": "SNARE 1/16", "SNARE BUILD": "SNARE 1/16", "KICK BUILD": "KICK 1/4"}
# 4.29 toggles: effect pads tap on / tap off by default (Customize can set a
# pad back to HOLD). A tap on another pad of the same type switches the first
# one off: one kick speed at a time, one snare speed, one roll, and so on.
LOOP_GROUPS = {"ROLL": "ROLL", "BUILD": "ROLL", "ECHO": "ECHO", "ECHO OUT": "ECHO",
               "BASS KILL": "STEMS", "DRUMS ONLY": "STEMS"}


def pad_group(name):
    """The type of an effect pad: toggles of the same type switch each other off."""
    if name in DRUM_PADS:
        return DRUM_PADS[name][0]
    return LOOP_GROUPS.get(name, name)


def toggle_pads(names, modes=None):
    """Which pads (by index) tap on / tap off. modes: 8 x True (toggle) /
    False (hold), None = all toggle. LOOP pads always work their own way
    (press on, press again off), so they're never in here."""
    if not (isinstance(modes, list) and len(modes) == 8):
        modes = [True] * 8
    return {i for i, n in enumerate(names) if modes[i] and n not in LOOPS}


STEM_WAIT = 0.03             # s: a stem pad going dark waits this long (mode-switch burst)
GRACE = 0.05            # LOOP / SNARE wait this long, so PANIC (pads 4 + 8) can't start them
# Drums (RMX style): Serato's Sampler plays the snare (slot 1) or kick
# (slot 2) on the beat at the speed of the pad you hold. Hold a slower pad,
# slide to faster ones: that's the build-up, as long as you play it. The
# newest pad held sets the speed. Let go and it rolls out: it keeps going
# and fades away over the ROLLOUT knob's length (all the way left = stops dead).
RATE_LOCK = 0.06                   # RATE knob: this close to the middle = x1, on the beat
RATE_SETTLE = 0.3                  # s: RATE knob still this long -> snaps to an on-beat speed
ON_BEAT = [0.5, 1.0, 2.0]          # the on-beat speeds it snaps to (before 4.28)
# 4.28: RATE moves in locked steps (Max: "locked intervals to sound
# better"): x1/4, x1/2, x1, x2, x4 of the pad's speed, each a clean note
# value, so the roll never leaves the beat. Turn about a fifth of the way
# for each step; only the direction from where the knob sat counts (4.24).
RATE_STEPS = [0.25, 0.5, 1.0, 2.0, 4.0]
RATE_STEP = 0.2                    # knob travel per step
FASTEST = 1 / 16                   # beats: never faster than this (1/64 notes)
SLOWEST = 2.0                      # beats: never slower than this (half notes)
KNOB_JITTER = 2.5 / 127            # 4.25: knob changes this small are a hand resting on it, not a turn
LATE_HIT = 0.06     # 4.26: s; a press later than this after a step waits for the next step
RIDE_HOLD = 0.4                    # s: a drum's VOLUME knob moved this recently = you're riding it,
                                   # so a let-go drum keeps rolling (the roll-out starts when it stops)


def snap_mult(m):
    """The on-beat speed nearest to m (x1/2, x1 or x2)."""
    return min(ON_BEAT, key=lambda x: abs(math.log2(m / x)))


def drum_mult(v):
    """RATE knob (0..1, 0.5 = the pad's own speed) -> a locked speed step:
    x1/4, x1/2, x1, x2 or x4. The middle step is wider so a small brush
    stays x1."""
    i = int(round((v - 0.5) / RATE_STEP))
    i = max(-2, min(2, i))
    return RATE_STEPS[i + 2]

ROLLOUTS = [0, 1/2, 1, 2, 4]       # ROLLOUT knob, in beats
ROLLOUT_NAMES = ["off", "1/2 beat", "1 beat", "2 beats", "1 bar"]
LEVEL_GLIDE = 0.06                 # s: the Sampler volume glides to the knob this fast
LEVEL_EVERY = 0.012                # s: at most one volume message this often
# Knobs: each one has a job, set in Customize. The default: top row = snare
# volume, rate, rollout; bottom row = kick volume, rate, rollout; K8 = which
# deck the effect pads use.
STEM_KNOBS = ["L VOCALS", "L MELODY", "L BASS", "L DRUMS",
              "R VOCALS", "R MELODY", "R BASS", "R DRUMS"]
DRUM_KNOBS = [f"{d} {j}" for d in ("SNARE", "KICK") for j in ("VOLUME", "RATE", "ROLLOUT")]
KNOB_ACTIONS = DRUM_KNOBS + ["FX DECK", "KEY", "OFF"] + STEM_KNOBS
KNOB_NAMES = ["SNARE VOLUME", "SNARE RATE", "SNARE ROLLOUT", "FX DECK",
              "KICK VOLUME", "KICK RATE", "KICK ROLLOUT", "KEY"]
KNOB_START = {"SNARE VOLUME": 0.8, "KICK VOLUME": 0.8, "SNARE RATE": 0.5, "KICK RATE": 0.5,
              "SNARE ROLLOUT": 0.6, "KICK ROLLOUT": 0.6, "FX DECK": 0.0, "KEY": 0.5, "OFF": 0.0}
# KEY knob (4.22): shifts the key of the deck the effects are on, one
# semitone per step, middle = the track's own key. Serato's Sampler can't be
# retuned over MIDI, so it's the deck's key (Serato's key shift up / down).
KEY_RANGE = 6                      # semitones each way


def key_steps(v):
    """KEY knob 0..1 -> semitones (-6 .. +6), a wide middle = 0."""
    return max(-KEY_RANGE, min(KEY_RANGE, int(round((v - 0.5) * 2 * (KEY_RANGE + 0.5)))))
KNOB_DEFAULTS = [KNOB_START.get(n, 1.0) for n in KNOB_NAMES]
ROLL_LEN = 1/4          # ROLL pad length (beats)
BUILD_LEN = 32          # BUILD: 8 bars, the usual house build
# BUILD's roll steps down on bar lines, counted from the beat it started on:
# 4 bars of 1 beat, 2 bars of 1/2, 1 bar of 1/4, then 2 beats of 1/8 and the
# last 2 beats at 1/16 (beat in the build -> roll length)
BUILD_STEPS = [(0, 1.0), (16, 1/2), (24, 1/4), (28, 1/8), (30, 1/16)]


def build_roll(beats):
    """BUILD's roll length after this many beats (on the beat, never mid-beat)."""
    L = 1.0
    for at, length in BUILD_STEPS:
        if beats >= at * BUILD_LEN / 32 - 1e-6:
            L = length
    return L


def build_depth(p):
    """BUILD's riser amount (0..1) at progress p (0..1): a little straight
    away, then it climbs faster and faster into the drop, like a real riser
    (a straight line sounded flat, then too loud too early)."""
    p = max(0.0, min(1.0, p))
    return 0.05 + 0.95 * p ** 2.2


def rollout_gain(p):
    """Roll-out fade (0..1) at progress p: holds near full, then dies away
    smoothly (an S-curve sounds like a hand on a fader, not a step down)."""
    p = max(0.0, min(1.0, p))
    return 0.5 * (1 + math.cos(math.pi * p))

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
# and the Sampler volumes, 4 = 4.17's fix: the Sampler is addressed as
# deck_set "Sample Player", deck_id = slot (3 never reached the Sampler).
PRESET_VERSION = 5            # 5 = 4.22's key shift up / down
CHANNELS = [13, 14]                         # 0-based: MIDI channels 14 and 15
PORT_NAMES = ["fxbox", "loopmidi", "loopback a", "loopback"]   # loopMIDI, or Windows 11's built-in loopback (fxbox sends into A, Serato listens on B)

PAD_HELP = {
    "ECHO": "Serato's echo (FX slot 1).",
    "REVERB": "Serato's reverb (FX slot 2).",
    "ROLL": "1/4-beat loop roll.",
    "BASS KILL": "Takes the bass stem out.",
    "ECHO OUT": "Echo on now, the track cuts out on the next beat and only the echo rings. Switch it off to bring the track back.",
    "BUILD": "8-bar build: roll keeps getting shorter while FX slot 3 rises. Switch it off to drop.",
    "REVERSE": "Plays backwards, the track carries on underneath (Serato's censor).",
    "DRUMS ONLY": "Vocals, melody and bass out, just the drums play.",
}
for _n, (_d, _b) in DRUM_PADS.items():
    PAD_HELP[_n] = (f"{_d.capitalize()} (Sampler slot {1 if _d == 'SNARE' else 2}) every "
                    f"{_n.split()[1]} note, on the beat. Tap a faster {_d.lower()} pad to build up "
                    f"(the slower one goes off). Volume: the {_d} VOLUME knob.")
for _n, _b in LOOPS.items():
    PAD_HELP[_n] = f"{_b}-beat loop. Press: on. Press again: off."
KNOB_HELP = {n: [f"deck {1 if n[0] == 'L' else 2} {n[2:].lower()}", "stem level (picks the deck)"]
             for n in STEM_KNOBS}
KNOB_HELP.update({
    "SNARE VOLUME": ["Sampler slot 1", "snare volume; keep turning it after you let go and the roll keeps going"],
    "KICK VOLUME": ["Sampler slot 2", "kick volume; keep turning it after you let go and the roll keeps going"],
    "SNARE RATE": ["snare speed", "a pad starts at its own speed; during the roll turn RATE up = faster, down = slower, from wherever it sits (glides, then snaps to x1/2, x1 or x2 on the beat)"],
    "KICK RATE": ["kick speed", "a pad starts at its own speed; during the roll turn RATE up = faster, down = slower, from wherever it sits (glides, then snaps to x1/2, x1 or x2 on the beat)"],
    "SNARE ROLLOUT": ["snare roll-out", "after you let go: keeps rolling and fades over off ... 1 bar"],
    "KICK ROLLOUT": ["kick roll-out", "after you let go: keeps rolling and fades over off ... 1 bar"],
    "FX DECK": ["effects deck", "left = deck 1, right = deck 2"],
    "KEY": ["track key", "the effects deck's key, a semitone per step; middle = original"],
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
    ("KEY DOWN", ("toggle", 60, "Key down", "Deck {d}: key shift down a semitone.")),
    ("KEY UP",   ("toggle", 61, "Key up",   "Deck {d}: key shift up a semitone.")),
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

# 4.26: Serato plays a Sampler hit one audio buffer (plus its MIDI handling)
# after the note arrives, while Link's beat is when Serato's music is HEARD.
# So with Link, fxbox sends each hit this much early to land with the music.
# The hub's Nudge slider fine-tunes on top.
LINK_AHEAD = 0.020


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
                beat += (now - time.perf_counter() + LINK_AHEAD) * bpm / 60.0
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
        self.fails = 0                   # ticks failed in a row (0 = all well)
        self.last_error = None           # (time, text) of the last tick that failed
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
        self.drum_last = {}              # drum -> beat of its last hit
        self.drum_rate = {}              # drum -> beats between hits while it plays
        self.drum_free = {}              # drum -> True while RATE has it off the beat grid
        self.rate_seen = {}              # drum -> (RATE knob value, when it last moved)
        self.vol_seen = {}               # drum -> (VOLUME knob value, when it last moved)
        self.rate_press = {}             # drum -> (press counter, RATE value then, moved since?)
        self.key_now = {0: 0, 1: 0}      # deck -> semitones fxbox has shifted its key
        self.key_seen = None             # KEY knob value last acted on (None = not yet)
        self.rollout = {}                # drum -> (beat it was let go, roll-out beats)
        self.level_want = {}             # drum -> Sampler volume it should glide to (0..1)
        self.level_now = {}              # drum -> (volume now, last time it was sent)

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
                elif name == "BUILD":
                    # count the build from the beat (a touch late counts as
                    # on it), so its roll steps land on bar lines
                    bpm0, b0 = self.clock.bpm_beat(t0)
                    frac = b0 - math.floor(b0)
                    if frac < 0.25:
                        t0 -= frac * 60.0 / bpm0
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
            ccs["FX3D"] = int(round(127 * build_depth(p)))
            if roll is None or held["BUILD"] > roll[0]:
                roll = (held["BUILD"], build_roll(beats))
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
        if "BUILD" not in held and self.cc.get((self.deck, "FX3D")):
            ccs["FX3D"] = 0          # the riser back down, so the next build starts quiet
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
        """Where the Sampler slot's volume should be (0..1). _glide sends it."""
        self.level_want[drum] = max(0.0, min(1.0, v))

    def _glide(self, now):
        """Moves each Sampler volume smoothly to where it should be, a little
        each tick and at most one message every LEVEL_EVERY: a fast knob
        turn never jumps the volume (that sounded choppy)."""
        for drum, want in self.level_want.items():
            cur, sent = self.level_now.get(drum, (None, 0.0))
            if cur is None:
                if drum not in self.drum_last:
                    continue                     # not played yet: nothing to send
                cur = want                       # the first one goes straight there
            elif now - sent < LEVEL_EVERY:
                continue
            else:
                step = (want - cur) * min(1.0, (now - sent) / LEVEL_GLIDE)
                if abs(step) < 2 / 127:              # the tail of the glide: small steady steps
                    step = math.copysign(min(abs(want - cur), 2 / 127), want - cur)
                cur += step
            v = int(round(127 * cur))
            if self.cc.get((0, drum + " LVL")) != v:
                self.cc[(0, drum + " LVL")] = v
                self._emit(0, drum + " LVL", value=v)
            self.level_now[drum] = (cur, now)

    def gliding(self):
        return any(d in self.level_now and abs(self.level_now[d][0] - w) > 0.5 / 127
                   for d, w in self.level_want.items())

    def _hit(self, drum):
        for m in message_for(0, drum):
            self.send(m)

    def _grace(self, name):
        """PANIC is pads 4 + 8: a drum on one of those pads waits GRACE so
        PANIC never fires a stray hit. Other pads start straight away."""
        names = self.c.pad_names
        return GRACE if name in names and names.index(name) in fx.PANIC_COMBO else 0.0

    def rate_value(self, drum):
        """4.24: RATE counts from where the knob was when the roll started:
        turn up from there = faster, down = slower, whatever its position.
        -> 0..1 with 0.5 = the pad's own speed."""
        v = self.knob_value(drum + " RATE")
        rp = self.rate_press.get(drum)
        if rp is None:
            return v
        return max(0.0, min(1.0, 0.5 + v - rp[1]))

    def _rate(self, drum, now):
        """RATE knob -> a locked speed step (4.28: it no longer glides)."""
        v = self.rate_value(drum)
        seen = self.rate_seen.get(drum)
        if seen is None or abs(seen[0] - v) >= KNOB_JITTER:   # a flicker doesn't keep it gliding
            self.rate_seen[drum] = seen = (v, now if seen is not None else -1e9)
        return drum_mult(seen[0])          # 4.28: locked steps, no glide

    def _shift_key(self, deck, target):
        """Serato's key shift goes one semitone per press: press up / down
        until the deck is at the target."""
        while self.key_now[deck] != target:
            up = target > self.key_now[deck]
            self._emit(deck, "KEY UP" if up else "KEY DOWN")
            self.key_now[deck] += 1 if up else -1

    def _key(self):
        """KEY knob: moves the effects deck's key, only when the knob moves
        (where it sits at start, or after PANIC, changes nothing)."""
        if "KEY" not in self.c.knob_names:
            return
        v = self.knob_value("KEY")
        if self.key_seen is None:
            self.key_seen = v
        if v != self.key_seen:
            self.key_seen = v
            self._shift_key(self.deck, key_steps(v))

    def _riding(self, drum, now):
        """True while the drum's VOLUME knob is being turned."""
        v = self.knob_value(drum + " VOLUME")
        seen = self.vol_seen.get(drum)
        if seen is None or abs(seen[0] - v) >= KNOB_JITTER:   # a real turn, not a flicker
            self.vol_seen[drum] = seen = (v, now if seen is not None else -1e9)
        return now - seen[1] < RIDE_HOLD

    def _drums(self, now):
        """Drum pads: each drum plays on the beat grid of the newest pad held
        for it (1/4 = every beat ... 1/32 = every 1/8 beat)."""
        held, stamps = self.c.snapshot(), self.c.stamp_snapshot()
        bpm, beat = self.clock.bpm_beat(now)
        late_beats = LATE_HIT * bpm / 60.0
        # drum -> the newest pad held for it (one still in its GRACE wait
        # leaves the one before it playing, so a roll never skips a step)
        newest = {}                               # drum -> (press counter, pad)
        for name, cnt in held.items():
            if name in DRUM_PADS and now - stamps.get(name, now) >= self._grace(name):
                d = DRUM_PADS[name][0]
                if d not in newest or cnt > newest[d][0]:
                    newest[d] = (cnt, name)
        for drum in ("SNARE", "KICK"):
            switched = False
            vol = self.knob_value(drum + " VOLUME")
            mult = self._rate(drum, now)
            riding = self._riding(drum, now)
            if drum not in newest:
                if any(n in held and DRUM_PADS[n][0] == drum for n in DRUM_PADS):
                    continue                          # a pad still in its GRACE wait
                riding = riding and drum in self.drum_rate
                if drum in self.drum_last and drum not in self.rollout:   # just let go
                    length = pick(ROLLOUTS, self.knob_value(drum + " ROLLOUT"))
                    if (length > 0 or riding) and drum in self.drum_rate:
                        self.rollout[drum] = (beat, length)
                    else:
                        self.drum_last.pop(drum, None)
                if drum not in self.rollout:
                    self._level(drum, vol)
                    continue
                b0, length = self.rollout[drum]
                if riding:
                    # you're riding the volume: keep rolling at the knob's
                    # level, and the roll-out starts over once the knob stops
                    self.rollout[drum] = (beat, length)
                    self._level(drum, vol)
                else:
                    p = (beat - b0) / length if length > 0 else 1.0
                    if p >= 1 or beat < b0 - 1:           # faded out (or the beat jumped)
                        self.rollout.pop(drum)
                        self.drum_last.pop(drum, None)
                        self._level(drum, vol)
                        continue
                    self._level(drum, vol * rollout_gain(p))
                rate = self.drum_rate[drum]
            else:
                self.rollout.pop(drum, None)          # pressed again: rolling, full volume
                cnt, name = newest[drum]
                # 4.21: a pad plays its own speed (1/4, 1/8 ...). The RATE knob
                # only changes it once you move the knob during that roll; the
                # next pad press is back to the pad's own speed. 4.24: and it
                # counts from where the knob was (only the direction matters)
                v = self.knob_value(drum + " RATE")
                rp = self.rate_press.get(drum)
                if rp is None or rp[0] != cnt:
                    rp = self.rate_press[drum] = (cnt, v, False)
                if not rp[2] and abs(v - rp[1]) >= KNOB_JITTER:   # really turned, not brushed
                    rp = self.rate_press[drum] = (cnt, rp[1], True)
                mult = self._rate(drum, now) if rp[2] else 1.0
                rate = min(SLOWEST, max(FASTEST, DRUM_PADS[name][1] / mult))
                if self.drum_rate.get(drum, rate) != rate:
                    # 4.28: RATE stepped: a step of the new speed that has
                    # just gone by isn't played late, the next one is on time
                    switched = True
                self.drum_rate[drum] = rate
                self.drum_free[drum] = mult not in RATE_STEPS
                self._level(drum, vol)
            grid = math.floor(beat / rate + 1e-6) * rate      # the grid point just passed
            last = self.drum_last.get(drum)
            if last is None:
                # first hit: now if pressed up to a quarter step after a grid
                # point (a slightly late hit isn't a step late), else the next one
                pressed = self.clock.bpm_beat(min(now, stamps.get(name, now)))[1]
                # 4.26: at most LATE_HIT late (a quarter step of a 1/4 roll
                # was ~110 ms: a clearly late first kick)
                # 4.28: and never closer than half a step to the next one
                # (a 1/32 pad's PANIC wait made its first hit flam)
                if pressed - grid > min(0.25 * rate, late_beats) + 1e-6 or beat - grid > 0.5 * rate:
                    self.drum_last[drum] = grid
                    continue
            elif self.drum_free.get(drum):
                # RATE off the middle: the next hit is one (gliding) step after the last
                nxt = last + rate
                if beat < nxt - 1e-6 and nxt - beat < 4:
                    continue
                if beat - nxt > 0.25 * rate or nxt - beat >= 4:   # far behind / beat jumped
                    self.drum_last[drum] = beat
                    continue
                self.drum_last[drum] = nxt
                self._glide(now)
                self._hit(drum)
                continue
            elif grid <= last + 1e-6:
                if last - grid > 4:                   # the beat jumped back (tempo / Link)
                    self.drum_last[drum] = grid
                continue
            elif grid - last < 0.5 * rate - 1e-6:
                # back on the grid after RATE glided off it: a grid step this
                # close to the last hit would flam, so skip it
                self.drum_last[drum] = grid
                continue
            elif beat - grid > (min(0.25 * rate, late_beats) if not switched
                                else 0.003 * bpm / 60.0) + 1e-6:   # too late for this step: skip it
                self.drum_last[drum] = grid
                continue
            self.drum_last[drum] = grid
            self._glide(now)                          # the volume goes before the hit
            self._hit(drum)
        self._glide(now)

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
                self.rollout.clear()                  # drums stop dead, no roll-out
                self.drum_last.clear()
                for d in (0, 1):                      # both decks back to their own key
                    self._shift_key(d, 0)
                self.key_seen = None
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
            self._key()
            # switch off first (old roll before the new one, the old deck's
            # effects when K8 moves), then switch on
            for dk in sorted(self.state):
                if dk not in on:
                    self._set(dk[0], dk[1], False)
            # amounts before switching on: BUILD's riser starts quiet instead
            # of blasting at the last build's full amount for a moment
            for key, v in ccs.items():
                if self.cc.get((deck, key)) != v:
                    self.cc[(deck, key)] = v
                    self._emit(deck, key, value=v)
            for dk in sorted(on):
                if dk not in self.state:
                    self._set(dk[0], dk[1], True)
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
            self.key_now[deck] = 0           # a new song plays in its own key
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
        now = time.perf_counter()
        settling = any(now - t < RATE_SETTLE + 0.05 for _, t in self.rate_seen.values())
        return bool(self.started) or bool(self.stem_back) or bool(self.rollout) or settling or \
            self.gliding() or any(n in held for n in (*DRUM_PADS, *LOOPS))

    def run(self):
        """Ticks the moment a pad or knob changes (poke), and every 2 ms while
        BUILD or ECHO OUT run. Otherwise it sleeps, so it costs almost no CPU."""
        def loop():
            while not self.stop.is_set():
                self.wake.wait(0.002 if self.busy() else 0.05)
                self.wake.clear()
                try:
                    self.tick()
                    self.fails = 0
                except Exception as e:
                    # never let one bad moment stop the pads: log it (each
                    # new kind of error once), carry on, and tell the hub
                    self.errors += 1
                    self.fails = getattr(self, "fails", 0) + 1
                    self.last_error = (time.time(), f"{type(e).__name__}: {e}")
                    import traceback
                    where = traceback.extract_tb(e.__traceback__)[-1]
                    sig = (type(e).__name__, where.lineno)
                    seen = getattr(self, "seen_errors", set())
                    self.seen_errors = seen
                    if sig not in seen and len(seen) < 20:
                        seen.add(sig)
                        fx_log(traceback.format_exc())
                    self.stop.wait(0.05)
        threading.Thread(target=loop, daemon=True, name="serato-brain").start()
        return self

    # ---- for the hub ------------------------------------------------------------
    def labels(self):
        out = []
        for name, v in zip(self.c.knob_names, self.c.knobs):
            if name.endswith(" RATE"):
                drum = name.split()[0]
                m = self._rate(drum, time.perf_counter()) if drum in ("SNARE", "KICK") else drum_mult(v)
                rp = self.rate_press.get(drum)
                playing = any(n in self.c.held and DRUM_PADS[n][0] == drum for n in DRUM_PADS)
                if playing and rp and rp[2]:
                    m = self._rate(drum, time.perf_counter())   # relative to where the roll started
                if playing and rp and not rp[2]:
                    out.append("pad")            # playing the pad's own speed until RATE moves
                    continue
                out.append({0.25: "x1/4", 0.5: "x1/2", 1.0: "x1", 2.0: "x2", 4.0: "x4"}.get(m, f"x{m:.2f}"))
            elif name.endswith(" ROLLOUT"):
                out.append(ROLLOUT_NAMES[ROLLOUTS.index(pick(ROLLOUTS, v))])
            elif name == "FX DECK":
                out.append("deck 1" if v < 0.5 else "deck 2")
            elif name == "KEY":
                n = self.key_now[self.deck]
                out.append("original" if n == 0 else f"{n:+d}")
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
