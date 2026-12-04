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

PADS = ["ECHO", "REVERB", "ROLL", "BASS KILL", "ECHO OUT", "BUILD", "REVERSE", "STEMS"]
KNOB_NAMES = ["ECHO AMT", "VERB AMT", "BUILD FX", "STEMS PAD",
              "ROLL LEN", "BUILD LEN", "FREE", "DECK"]
KNOB_DEFAULTS = [0.5, 0.5, 0.8, 0.0, 0.5, 0.6, 0.5, 0.0]

STEMS = ["VOCALS", "MELODY", "BASS", "DRUMS"]
# what pad 8 (STEMS) takes out while held, picked with K4
STEMS_PAD = [("DRUMS ONLY", {"VOCALS", "MELODY", "BASS"}),
             ("DRUMS + BASS", {"VOCALS", "MELODY"}),
             ("NO VOCALS", {"VOCALS"}),
             ("ACAPELLA", {"MELODY", "BASS", "DRUMS"})]
ROLL_LENS = [1/16, 1/8, 1/4, 1/2, 1.0]
BUILD_LENS = fx.BUILD_LENS                  # 2, 4, 8 or 16 bars
CHANNELS = [13, 14]                         # 0-based: MIDI channels 14 and 15
PORT_NAMES = ["fxbox", "loopmidi", "loopback a", "loopback"]   # loopMIDI, or Windows 11's built-in loopback (fxbox sends into A, Serato listens on B)

PAD_HELP = {
    "ECHO": "Serato's echo (FX slot 1) while held. Amount on K1.",
    "REVERB": "Serato's reverb (FX slot 2) while held. Amount on K2.",
    "ROLL": "Loop roll while held. Length on K5.",
    "BASS KILL": "Takes the bass stem out while held.",
    "ECHO OUT": "Echo on now, the track cuts out on the next beat and only the echo rings. Let go to bring it back.",
    "BUILD": "Roll that keeps getting shorter while FX slot 3 rises. Let go to drop.",
    "REVERSE": "Plays backwards while held, the track carries on underneath (Serato's censor).",
    "STEMS": "Strips the track while held: drums only, drums + bass, no vocals or acapella (K4).",
}
KNOB_HELP = {
    "ECHO AMT": ["echo depth in Serato", ""],
    "VERB AMT": ["reverb depth in Serato", ""],
    "BUILD FX": ["how far FX slot 3 rises", "during BUILD"],
    "STEMS PAD": ["what pad 8 keeps: drums,", "drums + bass, no vocals, acapella"],
    "ROLL LEN": ["1/16 to 1 beat", ""],
    "BUILD LEN": ["2, 4, 8 or 16 bars", ""],
    "FREE": ["map it to anything", "in Serato"],
    "DECK": ["left: deck 1", "right: deck 2"],
}

# ---------------------------------------------------------------------------
# What fxbox sends, and where to click in Serato to map it
# ---------------------------------------------------------------------------

# key: (kind, number, label, where to click in Serato)
#   kind "toggle": Serato switches on/off each press, "hold": on while held,
#   "knob": a CC
TARGETS = collections.OrderedDict([
    ("FX1",   ("toggle", 0, "Echo",    "FX unit {u}: the on/off button of slot 1. Pick Echo in that slot first.")),
    ("FX1D",  ("knob",   0, "Echo amount", "FX unit {u}: the depth knob of slot 1.")),
    ("FX2",   ("toggle", 1, "Reverb",  "FX unit {u}: the on/off button of slot 2. Pick Reverb in that slot first.")),
    ("FX2D",  ("knob",   1, "Reverb amount", "FX unit {u}: the depth knob of slot 2.")),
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
    ("FREE",  ("knob",   7, "K7", "Optional: anything you want K7 to control on deck {d}. Press NEXT to skip.")),
])
KNOB_FORWARD = {0: "FX1D", 1: "FX2D", 6: "FREE"}     # knob index -> CC target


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

    def __init__(self, controls, send, clock):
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
            roll = (held["ROLL"], pick(ROLL_LENS, k[4]))
        if "BUILD" in held:
            beats = max(0.0, now - self.started["BUILD"][1]) * bpm / 60.0
            p = min(1.0, beats / pick(BUILD_LENS, k[5]))
            on.add("FX3")
            ccs["FX3D"] = int(round(127 * k[2] * p))
            if roll is None or held["BUILD"] > roll[0]:
                roll = (held["BUILD"], fx.build_roll_len(p))
        if roll:
            on.add(f"ROLL{ROLL_LENS.index(roll[1])}")
        if "REVERSE" in held:
            on.add("CENSOR")
        out = set()
        if "BASS KILL" in held:
            out.add("BASS")
        if "STEMS" in held:
            out |= pick(STEMS_PAD, k[3])[1]
        if "ECHO OUT" in held and now >= self.started["ECHO OUT"][1]:
            out |= set(STEMS)
        on |= {"STEM " + s for s in out}
        return on, ccs

    def tick(self, now=None):
        now = time.perf_counter() if now is None else now
        with self.lock:
            for ev, t in self.c.pop_events():
                if ev == "tap":
                    self.clock.tap(now - max(0.0, time.monotonic() - t))
            k = self.c.knobs
            deck = 1 if k[7] >= 0.5 else 0
            self.deck = deck
            on, ccs = self.want(now)
            # switch off first (old roll before the new one, the old deck's
            # effects when K8 moves), then switch on
            for (d, key) in sorted(self.state):
                if d != deck or key not in on:
                    self._set(d, key, False)
            for key in sorted(on):
                if (deck, key) not in self.state:
                    self._set(deck, key, True)
            for key, v in ccs.items():
                if self.cc.get((deck, key)) != v:
                    self.cc[(deck, key)] = v
                    self._emit(deck, key, value=v)
            # knobs that go straight through to Serato, when they're turned
            for i, key in KNOB_FORWARD.items():
                if k[i] != self.knob_last[i]:
                    v = int(round(127 * k[i]))
                    if self.cc.get((deck, key)) != v:
                        self.cc[(deck, key)] = v
                        self._emit(deck, key, value=v)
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
        return [pct(k[0]), pct(k[1]), pct(k[2]), pick(STEMS_PAD, k[3])[0],
                fx.fmt_beats(pick(ROLL_LENS, k[4])), f"{pick(BUILD_LENS, k[5]) // 4} bars",
                pct(k[6]), f"DECK {2 if k[7] >= 0.5 else 1}"]

    def status(self):
        with self.lock:
            active = [TARGETS[key][2] for (d, key) in sorted(self.state) if d == self.deck]
        return {"bpm": self.bpm, "mode": self.clock.mode(), "beat": self.beat, "page": 0,
                "held": list(self.c.snapshot()), "armed": None,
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
