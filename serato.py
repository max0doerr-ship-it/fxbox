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
    CC 0-2       FX slot 1-3 depth
    CC 7         K7, free for anything you like
"""

import collections
import math
import threading
import time

import fxbox as fx

# ---------------------------------------------------------------------------
# The one fixed layout
# ---------------------------------------------------------------------------

PADS = ["ECHO", "REVERB", "ROLL", "BASS KILL", "ECHO OUT", "BUILD", "REVERSE", "DRUMS ONLY"]
KNOB_NAMES = ["VOCALS", "MELODY", "BASS", "DRUMS",
              "FX DEPTH", "FX BEATS", "BUILD LEN", "DECK"]
KNOB_DEFAULTS = [1.0, 1.0, 1.0, 1.0, 0.5, 0.5, 0.6, 0.0]
# Knob pickup: a knob only takes over once it reaches the value Serato last
# got for that deck, so switching decks never makes a level jump.
PICKUP = 3 / 127

STEMS = ["VOCALS", "MELODY", "BASS", "DRUMS"]

# The STEMS layout (picked in the hub instead of the FX pads): top row = deck 1
# (left), bottom row = deck 2 (right), vocals / melody / bass / drums left to
# right. Each press switches that stem off, the next press brings it back.
STEM_PADS = ["R VOCALS", "R MELODY", "R BASS", "R DRUMS",
             "L VOCALS", "L MELODY", "L BASS", "L DRUMS"]


def stem_pad(name):
    """'L BASS' -> (deck 0, 'STEM BASS')"""
    side, stem = name.split(" ", 1)
    return (0 if side == "L" else 1), "STEM " + stem
ROLL_LENS = [1/16, 1/8, 1/4, 1/2, 1.0]
BUILD_LENS = fx.BUILD_LENS                  # 2, 4, 8 or 16 bars
CHANNELS = [13, 14]                         # 0-based: MIDI channels 14 and 15
PORT_NAMES = ["fxbox", "loopmidi", "loopback a", "loopback"]   # loopMIDI, or Windows 11's built-in loopback (fxbox sends into A, Serato listens on B)

PAD_HELP = {
    "ECHO": "Serato's echo (FX slot 1) while held. Amount on K5.",
    "REVERB": "Serato's reverb (FX slot 2) while held. Amount on K5.",
    "ROLL": "Loop roll while held. Length on K6.",
    "BASS KILL": "Takes the bass stem out while held.",
    "ECHO OUT": "Echo on now, the track cuts out on the next beat and only the echo rings. Let go to bring it back.",
    "BUILD": "Roll that keeps getting shorter while FX slot 3 rises. Let go to drop.",
    "REVERSE": "Plays backwards while held, the track carries on underneath (Serato's censor).",
    "DRUMS ONLY": "Vocals, melody and bass out while held, just the drums play.",
}
KNOB_HELP = {
    "VOCALS": ["vocals stem level", "on the K8 deck"],
    "MELODY": ["melody stem level", "on the K8 deck"],
    "BASS": ["bass stem level", "on the K8 deck"],
    "DRUMS": ["drums stem level", "on the K8 deck"],
    "FX DEPTH": ["Serato FX depth", "(dry/wet)"],
    "FX BEATS": ["FX beats and roll length", "1/16 to 1 beat"],
    "BUILD LEN": ["2, 4, 8 or 16 bars", ""],
    "DECK": ["left: deck 1", "right: deck 2"],
}
for _n in STEM_PADS:
    PAD_HELP[_n] = (f"Deck {1 if _n[0] == 'L' else 2}: {_n[2:].lower()} off. "
                    "Press again to bring it back.")

# ---------------------------------------------------------------------------
# What fxbox sends, and where to click in Serato to map it
# ---------------------------------------------------------------------------

# key: (kind, number, label, where to click in Serato)
#   kind "toggle": Serato switches on/off each press, "hold": on while held,
#   "knob": a CC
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
    ("STEM VOCALS", ("toggle", 30, "Vocals off", "Deck {d}: the Vocals stem button.")),
    ("STEM MELODY", ("toggle", 31, "Melody off", "Deck {d}: the Melody stem button.")),
    ("STEM BASS",   ("toggle", 32, "Bass off",   "Deck {d}: the Bass stem button.")),
    ("STEM DRUMS",  ("toggle", 33, "Drums off",  "Deck {d}: the Drums stem button.")),
    ("LVL VOCALS", ("knob", 10, "Vocals level", "Deck {d}: the Vocals stem level.")),
    ("LVL MELODY", ("knob", 11, "Melody level", "Deck {d}: the Melody stem level.")),
    ("LVL BASS",   ("knob", 12, "Bass level",   "Deck {d}: the Bass stem level.")),
    ("LVL DRUMS",  ("knob", 13, "Drums level",  "Deck {d}: the Drums stem level.")),
    ("FXD",     ("knob", 3, "FX depth", "FX unit {u}: the main depth (dry/wet) knob.")),
    ("FXBEATS", ("knob", 4, "FX beats", "FX unit {u}: the beats control (skip with Next if Serato won't take a knob there).")),
])
# knob index -> CC target, sent with pickup
KNOB_FORWARD = {0: "LVL VOCALS", 1: "LVL MELODY", 2: "LVL BASS", 3: "LVL DRUMS",
                4: "FXD", 5: "FXBEATS"}


def pick(options, v):
    return fx.pick(options, v)


def message_for(deck, key, on=True, value=None):
    """The MIDI message(s) for one target, as (type, channel, number, value)."""
    kind, num, _, _ = TARGETS[key]
    ch = CHANNELS[deck]
    if kind == "knob":
        return [("control_change", ch, num, int(value))]
    if kind == "toggle":            # a tap: press and release
        return [("note_on", ch, num, 127), ("note_off", ch, num, 0)]
    return [("note_on", ch, num, 127) if on else ("note_off", ch, num, 0)]


def describe(msg):
    t, ch, num, val = msg
    if t == "control_change":
        return f"ch {ch + 1} CC {num} = {val}"
    return f"ch {ch + 1} {'NOTE ON ' if t == 'note_on' else 'NOTE OFF'} {num}"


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
        self.layout = layout             # "fx", "stems" (hit = flip) or "stems_hold"
        self.latched = set()             # STEMS layout: (deck, key) switched off
        self.panic_seen = controls.panic_at
        self.picked = set()              # (deck, knob target) that follow the knob now
        self.last_deck = 0
        self.c = controls
        self.send = send                 # send((type, channel, number, value))
        self.clock = clock
        self.state = {}                  # (deck, key) -> True while switched on
        self.cc = {}                     # (deck, key) -> last CC value sent
        self.started = {}                # pad name -> (press counter, time)
        self.knob_last = list(controls.knobs)
        self.out_log = collections.deque(maxlen=40)
        self.deck = 0
        self.errors = 0
        self.bpm, self.beat = clock.manual_bpm, 0.0
        self.lock = threading.Lock()
        self.stop = threading.Event()

    # ---- sending --------------------------------------------------------------
    def _emit(self, deck, key, on=True, value=None):
        for m in message_for(deck, key, on, value):
            self.send(m)
        label = TARGETS[key][2]
        if key == "FX3D" and value % 16 and value != 127:
            return                       # BUILD's rise: don't flood the hub's list
        if TARGETS[key][0] == "knob":
            txt = f"{label} {round(100 * value / 127)}%"
        elif key.startswith("STEM "):
            txt = f"{key[5:].lower()} {'out' if on else 'back in'}"
        else:
            txt = f"{label} {'on' if on else 'off'}"
        self.out_log.appendleft({"t": time.time(), "src": "SERATO",
                                 "msg": f"deck {deck + 1}: {txt}"})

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
        k = self.c.knobs
        bpm, beat = self.clock.bpm_beat(now)
        self.bpm, self.beat = bpm, beat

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
            roll = (held["ROLL"], pick(ROLL_LENS, k[5]))
        if "BUILD" in held:
            beats = max(0.0, now - self.started["BUILD"][1]) * bpm / 60.0
            p = min(1.0, beats / pick(BUILD_LENS, k[6]))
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
        deck = 1 if k[7] >= 0.5 else 0
        return {(deck, key) for key in on}, ccs

    def want_stems(self, flips=()):
        """Stems layouts. "stems" (PROG CHNG): each hit flips one stem.
        "stems_hold" (CC): a stem is out while its pad is held."""
        held = self.c.snapshot()
        if self.layout == "stems_hold":
            return set(self.latched) | {stem_pad(n) for n in held if n in STEM_PADS}, {}
        for i in flips:                       # PROG CHNG hits (no release)
            self.latched ^= {stem_pad(STEM_PADS[i])}
        return set(self.latched), {}

    def tick(self, now=None):
        now = time.perf_counter() if now is None else now
        with self.lock:
            flips = []
            for ev, t in self.c.pop_events():
                if ev == "tap":
                    self.clock.tap(now - max(0.0, time.monotonic() - t))
                elif ev.startswith("flip"):
                    flips.append(int(ev[4:]))
            if self.c.panic_at != self.panic_seen:     # PANIC: every stem back
                self.panic_seen = self.c.panic_at
                self.latched.clear()
            k = self.c.knobs
            deck = 1 if k[7] >= 0.5 else 0
            self.deck = deck
            if self.layout in ("stems", "stems_hold"):
                on, ccs = self.want_stems(flips if self.layout == "stems" else ())
                self.bpm, self.beat = self.clock.bpm_beat(now)
            else:
                on, ccs = self.want(now)
                on |= self.latched            # stems switched off in the stems layout stay off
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
            # knobs that go straight through to Serato, with pickup
            for i, key in KNOB_FORWARD.items():
                prev, new = self.knob_last[i], k[i]
                if new == prev:
                    continue
                last = self.cc.get((deck, key))
                if last is not None and (deck, key) not in self.picked:
                    lv = last / 127
                    crossed = (prev - lv) * (new - lv) <= 0
                    if not (crossed or abs(new - lv) <= PICKUP):
                        continue                  # not there yet: Serato keeps its value
                self.picked.add((deck, key))
                v = int(round(127 * new))
                if last != v:
                    self.cc[(deck, key)] = v
                    self._emit(deck, key, value=v)
            if deck != self.last_deck:            # other deck: pick knobs up again
                self.picked = set()
                self.last_deck = deck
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

    def run(self, period=0.002):
        def loop():
            while not self.stop.is_set():
                try:
                    self.tick()
                except Exception:
                    self.errors += 1
                    if self.errors == 1:
                        import traceback
                        fx_log(traceback.format_exc())
                    self.stop.wait(0.05)
                time.sleep(period)
        threading.Thread(target=loop, daemon=True, name="serato-brain").start()
        return self

    # ---- for the hub ------------------------------------------------------------
    def labels(self):
        k = self.c.knobs
        pct = lambda v: f"{round(100 * v)}%"
        lab = [pct(k[0]), pct(k[1]), pct(k[2]), pct(k[3]), pct(k[4]),
               fx.fmt_beats(pick(ROLL_LENS, k[5])), f"{pick(BUILD_LENS, k[6]) // 4} bars",
               f"DECK {2 if k[7] >= 0.5 else 1}"]
        # a knob still waiting to be picked up shows where Serato is
        for i, key in KNOB_FORWARD.items():
            last = self.cc.get((self.deck, key))
            if i < 5 and last is not None and (self.deck, key) not in self.picked:
                lab[i] = f"→ {round(100 * last / 127)}%"
        return lab

    def status(self):
        with self.lock:
            if self.layout != "fx":
                active = [f"{'L' if d == 0 else 'R'} {TARGETS[key][2].lower()}"
                          for (d, key) in sorted(self.state)]
            else:
                active = [TARGETS[key][2] for (d, key) in sorted(self.state) if d == self.deck]
        return {"bpm": self.bpm, "mode": self.clock.mode(), "beat": self.beat, "page": 0,
                "held": (list(self.c.snapshot()) if self.layout == "fx" else
                         [n for n in STEM_PADS if stem_pad(n) in self.latched
                          or n in self.c.snapshot()]),
                "armed": None,
                "knobs": list(self.c.knobs), "level": 0, "active": active,
                "labels": self.labels(), "deck": self.deck + 1}


def fx_log(text):
    import logging
    logging.getLogger("hub").error("serato brain: %s", text)


# ---------------------------------------------------------------------------
# One-time mapping in Serato, driven from the LPD8 so Serato stays in front
# ---------------------------------------------------------------------------

SETUP_KEYS = list(TARGETS)


def setup_step(deck, i):
    """Plain instruction for mapping step i on a deck."""
    key = SETUP_KEYS[i]
    kind, _, label, where = TARGETS[key]
    return {"key": key, "label": label, "kind": kind,
            "where": where.format(d=deck + 1, u=deck + 1),
            "n": i + 1, "of": len(SETUP_KEYS)}


class Setup:
    """Pad 1 sends this step's message to Serato (click the control in Serato
    first), pad 2 goes to the next step, pad 3 back one. The hub shows the
    steps and has the same buttons."""

    def __init__(self, send):
        self.send = send
        self.active = False
        self.deck = 0
        self.i = 0
        self.sent = False

    def start(self, deck=0):
        self.active, self.deck, self.i, self.sent = True, int(deck) % 2, 0, False

    def stop(self):
        self.active = False

    def fire(self):
        key = SETUP_KEYS[self.i]
        if TARGETS[key][0] == "knob":
            for v in (60, 64, 68):            # a little movement, like turning a knob
                self.send(("control_change", CHANNELS[self.deck], TARGETS[key][1], v))
        else:
            for m in message_for(self.deck, key, True):
                self.send(m)
            if TARGETS[key][0] == "hold":
                for m in message_for(self.deck, key, False):
                    self.send(m)
        self.sent = True

    def move(self, step):
        self.i = max(0, min(len(SETUP_KEYS) - 1, self.i + step))
        self.sent = False

    def pad(self, i):
        """An LPD8 pad press while mapping."""
        if i == 0:
            self.fire()
        elif i == 1:
            if self.i == len(SETUP_KEYS) - 1:
                self.active = False
            else:
                self.move(1)
        elif i == 2:
            self.move(-1)

    def status(self):
        if not self.active:
            return None
        st = setup_step(self.deck, self.i)
        st.update({"deck": self.deck + 1, "sent": self.sent})
        return st
