#!/usr/bin/env python3
"""
fxbox: beat-synced DJ effects box.

Sits between your DJ software and your speakers, adds echo, reverb,
build-ups, rolls, brakes and filters, all locked to the BPM.

Controls: Akai LPD8 over MIDI, or the on-screen pad (--virtual), or both.
          The LPD8 works while Serato (or any other app) has focus.
Tempo:    Ableton Link (Serato DJ Pro has it built in), with tap tempo as backup.

Quick start (no hardware needed):
    python fxbox.py --virtual --demo

Real mix (GRV6 master out -> USB interface in, interface out -> speakers):
    python fxbox.py --list                  # find device numbers
    python fxbox.py --in 12 --out 14        # use your own numbers

Other:
    python fxbox.py --monitor               # print what your MIDI pad sends
    python fxbox.py --render test.wav       # offline test, no sound card

Install:
    pip install numpy scipy sounddevice mido python-rtmidi aalink
"""

import argparse
import asyncio
import json
import math
import os
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np


# scipy is only needed for fxbox's own sound (not for Serato mode) and takes
# a long time to load the first time after a reboot, so it loads on first use.
_signal = None


def _sig():
    global _signal
    if _signal is None:
        import scipy.signal
        _signal = scipy.signal
    return _signal


def butter(*a, **k):
    return _sig().butter(*a, **k)


def lfilter(*a, **k):
    return _sig().lfilter(*a, **k)


def sosfilt(*a, **k):
    return _sig().sosfilt(*a, **k)

# --------------------------------------------------------------------------
# Settings you will probably want to change
# --------------------------------------------------------------------------

SR = 48000            # sample rate
BLOCK = 256           # audio block size (try 512 if it crackles)
DEFAULT_BPM = 124.0

# Set up for the Akai LPD8 MK2 on its default program 1, pads in NOTE mode:
# pads send notes 36..43 and knobs send CC 70..77 (any MIDI channel).
# Check yours with --monitor.
PADS = [36, 37, 38, 39, 40, 41, 42, 43]
KNOBS = [70, 71, 72, 73, 74, 75, 76, 77]
# Also accepted: the original LPD8 (MK1)'s knob CCs (1..8)
KNOBS_ALT = [1, 2, 3, 4, 5, 6, 7, 8]
# The LPD8's CC and PROG CHNG buttons make the pads send these instead of
# notes (Serato mode uses that to switch the pads to the stems layout)
PAD_CCS = [12, 13, 14, 15, 16, 17, 18, 19]        # LPD8 MK2 factory numbers
PAD_PROGS = [0, 1, 2, 3, 4, 5, 6, 7]
# LPD8 program 2 as fxbox writes it (lpd8.py): stem pads in toggle mode, so
# each pad stays lit while its stem is out. Every mode sends its own numbers.
LIT_NOTES = [48, 49, 50, 51, 52, 53, 54, 55]
LIT_CCS = [20, 21, 22, 23, 24, 25, 26, 27]
LIT_PROGS = [8, 9, 10, 11, 12, 13, 14, 15]

# One fixed layout, so you can play it blind while Serato has focus.
# Pads 1-4 are the bottom row, 5-8 the top row, like the real LPD8.
PAGES = {
    "FX": ["ECHO", "REVERB", "ROLL", "BASS KILL",
           "ECHO OUT", "BUILD", "BACKSPIN", "VINYL STOP"],
}
PAGE_ORDER = ["FX"]
ALL_PADS = PAGES["FX"]

KNOB_NAMES = ["FILTER", "ECHO TIME", "FEEDBACK", "FX LEVEL",
              "ROLL LEN", "VERB SIZE", "BUILD LEN", "CRUSH"]
KNOB_DEFAULTS = [0.5, 0.4, 0.45, 0.75, 0.5, 0.6, 0.6, 0.0]   # BUILD LEN starts at 8 bars

# Musical values each stepped knob chooses between (in beats)
ECHO_TIMES = [1/4, 1/2, 3/4, 1.0]
ROLL_LENS = [1/16, 1/8, 1/4, 1/2, 1.0]
BUILD_LENS = [8, 16, 32, 64]     # beats: 2, 4, 8 or 16 bars (house phrasing)

# Beat-step pads: name -> length in beats
STEP_ECHO = {"ECHO 1/8": 1/8, "ECHO 1/4": 1/4, "ECHO 1/2": 1/2, "ECHO 1": 1.0}
STEP_ROLL = {"ROLL 1/16": 1/16, "ROLL 1/8": 1/8, "ROLL 1/4": 1/4,
             "ROLL 1/2": 1/2, "ROLL 1": 1.0}
# Release FX fire on the next beat and keep the track muted until you let go
RELEASE_FX = ["ECHO OUT", "BACKSPIN", "VINYL STOP"]
ECHO_OUT_TIME = 1/2      # beats between repeats
ECHO_OUT_FADE = 4.0      # beats until the echo-out tail has faded away
BACKSPIN_LEN = 1.0       # beats
VINYL_STOP_LEN = 2.0     # beats

# Isolator crossover points (Hz)
ISO_LOW, ISO_HIGH = 250.0, 2500.0
LIMIT = 0.98             # the safety limiter only acts above this level

# PANIC: press these two pads together (pads 4 and 8, the right-hand column)
# to stop every effect at once. Indexes are 0-based.
PANIC_COMBO = (3, 7)
PANIC_TEXT = "Pads 4 + 8 together"
PANIC_WINDOW = 0.15      # s: the two PANIC pads must land this close together
                         # (holding pad 8 and hitting pad 4 later is just playing)


# BUILD's roll gets shorter as the build goes on: 1 beat, then 1/2, 1/4, 1/8, 1/16
BUILD_ROLL = [(0.0, 1.0), (0.4, 1/2), (0.65, 1/4), (0.82, 1/8), (0.93, 1/16)]


def build_roll_len(progress):
    L = 1.0
    for at, length in BUILD_ROLL:
        if progress >= at:
            L = length
    return L


def pick(options, v):
    """Map a 0..1 knob value onto a list of options."""
    i = min(len(options) - 1, int(v * len(options)))
    return options[i]


def fmt_beats(b):
    names = {1/16: "1/16", 1/8: "1/8", 3/16: "3/16", 1/4: "1/4", 3/8: "3/8",
             1/2: "1/2", 3/4: "3/4"}
    return names.get(b, f"{b:g}") + (" beat" if b <= 1 else " beats")


# --------------------------------------------------------------------------
# Shared control state (written by MIDI / web pad, read by the audio thread)
# --------------------------------------------------------------------------

class Controls:
    def __init__(self, pads=None, knob_names=None, knob_defaults=None):
        self.pad_names = list(pads or ALL_PADS)            # one fixed layout
        self.knob_names = list(knob_names or KNOB_NAMES)
        self.page = 0
        self.held = {}              # effect name -> press counter (latest = biggest)
        self.owners = {}            # (source, pad index) -> effect name
        self.counter = 0
        self.knobs = list(knob_defaults or KNOB_DEFAULTS)
        self.events = []            # one-off events: "tap", "panic"
        self.bypass = set()         # knobs PANIC switched off until they're moved
        self.panic_at = 0.0         # time of the last PANIC (for the hub)
        self.stamps = {}            # effect name -> exact time it was last pressed / let go
        self.lock = threading.Lock()
        self.presses = {}           # effect name -> counter of its latest press
        self.down_at = {}           # (source, pad index) -> when it went down
        # 4.29 toggles: pads (by index) that switch on with one tap and off
        # with the next, instead of playing only while held. Pressing another
        # toggle pad of the same type (group_of) switches the first one off.
        self.toggles = set()
        self.latched = set()        # effect names a toggle pad has switched on
        self.group_of = lambda name: name

    def set_page(self, p):
        if 0 <= p < len(PAGE_ORDER):
            self.page = p

    def pad(self, i, on, source="web"):
        """A pad was pressed or released. The effect is picked by the page
        showing when it was pressed, so switching pages while holding is safe."""
        if not 0 <= i < 8:
            return
        key = (source, i)
        with self.lock:
            if on:
                if key in self.owners:
                    return
                name = self.pad_names[i]
                self.owners[key] = name
                now = time.perf_counter()
                self.down_at[key] = now
                if i in PANIC_COMBO:
                    others = [max((t for (src, idx), t in self.down_at.items()
                                   if idx == p and (src, idx) in self.owners), default=None)
                              for p in PANIC_COMBO if p != i]
                    if all(t is not None and now - t <= PANIC_WINDOW for t in others):
                        self._panic_locked()
                        return
                toggle = i in self.toggles
                if toggle and name in self.latched:
                    # a second tap: off (this press's release does nothing)
                    self.owners[key] = None
                    self._unlatch_locked(name, now)
                    return
                if toggle:
                    group = self.group_of(name)
                    for other in [n for n in self.latched if n != name and self.group_of(n) == group]:
                        self._unlatch_locked(other, now)     # same type: the old one goes off
                    self.latched.add(name)
                self.counter += 1
                self.held[name] = self.counter
                self.presses[name] = self.counter     # kept after letting go
                self.stamps[name] = time.perf_counter()
                if name == "TAP":
                    self.events.append(("tap", time.monotonic()))
                if name == "PANIC":
                    self.events.append(("panic", time.monotonic()))
            else:
                name = self.owners.pop(key, None)
                self.down_at.pop(key, None)
                if name and name not in self.owners.values() and name not in self.latched:
                    self.held.pop(name, None)
                    self.stamps[name] = time.perf_counter()

    def _unlatch_locked(self, name, now):
        """A toggled-on effect goes off (unless a hold pad is still holding it)."""
        self.latched.discard(name)
        if name not in self.owners.values():
            self.held.pop(name, None)
            self.stamps[name] = now

    def set_pads(self, names, toggles=()):
        """New pad jobs (Customize / mode switch): everything is let go."""
        with self.lock:
            self.pad_names = list(names)
            self.toggles = set(toggles)
            self.owners.clear()
            self.held.clear()
            self.latched.clear()

    def _panic_locked(self):
        """Stop everything. Pads still being held stay silent until they're
        let go, and FILTER and CRUSH stay off until those knobs are turned."""
        for k in self.owners:
            self.owners[k] = None
        self.held.clear()
        self.latched.clear()
        self.stamps["__panic__"] = time.perf_counter()
        self.bypass = {self.knob_names.index(n) for n in ("FILTER", "CRUSH")
                       if n in self.knob_names}
        self.panic_at = time.time()
        self.events.append(("panic", time.monotonic()))

    def panic(self):
        with self.lock:
            self._panic_locked()

    def hold(self, name, on):
        """Hold an effect by name (used by the offline test)."""
        with self.lock:
            if on and name not in self.held:
                self.counter += 1
                self.held[name] = self.counter
            elif not on:
                self.held.pop(name, None)

    def snapshot(self):
        with self.lock:
            return dict(self.held)

    def stamp_snapshot(self):
        with self.lock:
            return dict(self.stamps)

    def knob(self, i, v):
        if 0 <= i < 8:
            self.knobs[i] = float(min(1.0, max(0.0, v)))
            self.bypass.discard(i)          # turning a knob brings it back after PANIC

    def push(self, ev):
        with self.lock:
            self.events.append((ev, time.monotonic()))

    def pop_events(self):
        with self.lock:
            ev, self.events = self.events, []
        return ev

    def k(self, name):
        return self.knobs[self.knob_names.index(name)]

    def fx_k(self, name):
        """Knob value as the effects hear it: FILTER sits in the middle (off)
        and CRUSH at zero while PANIC has them switched off."""
        i = self.knob_names.index(name)
        if i in self.bypass:
            return 0.5 if name == "FILTER" else 0.0
        return self.knobs[i]


# --------------------------------------------------------------------------
# Tempo: Ableton Link (Serato's "LINK" button) with tap tempo fallback
# --------------------------------------------------------------------------

class LinkClock:
    """Runs an Ableton Link session in a background thread."""

    def __init__(self, bpm):
        self.link = None
        self.error = None
        ready = threading.Event()

        def run():
            try:
                import warnings
                from aalink import Link
                warnings.filterwarnings("ignore", category=DeprecationWarning)
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self.link = Link(bpm, loop)
                self.link.quantum = 4
                self.link.enabled = True
            except Exception as e:  # library missing or failed
                self.error = e
                ready.set()
                return
            ready.set()
            loop.run_forever()

        threading.Thread(target=run, daemon=True).start()
        ready.wait(3)

    @property
    def ok(self):
        return self.link is not None

    def peers(self):
        try:
            return self.link.num_peers if self.link else 0
        except Exception:
            return 0

    def tempo_beat(self):
        try:
            return float(self.link.tempo), float(self.link.beat)
        except Exception:
            return None


# --------------------------------------------------------------------------
# DSP building blocks
# --------------------------------------------------------------------------

class EchoLine:
    """Stereo ping-pong echo, closer to a hardware DJ echo than a plain delay:
    - each repeat gets a bit darker and thinner (filters in the feedback loop)
    - soft tape-style saturation stops loud feedback from clipping
    - repeats bounce left / right
    - changing the echo time crossfades instead of clicking"""

    XFADE = 512                      # samples to crossfade on a time change

    def __init__(self, max_samples, sr, pingpong=True, hp=140, lp=5200):
        self.buf = np.zeros((max_samples, 2), dtype=np.float32)
        self.n = max_samples
        self.w = 0
        self.d = None
        self.pingpong = pingpong
        self.hp = butter(1, hp / (sr / 2), "highpass", output="sos")
        self.lp = butter(2, lp / (sr / 2), "lowpass", output="sos")
        self.zhp = np.zeros((1, 2, 2))
        self.zlp = np.zeros((1, 2, 2))

    def clear(self):
        self.buf[:] = 0
        self.zhp[:] = 0
        self.zlp[:] = 0

    def _read(self, d, length):
        idx = (self.w - d + np.arange(length)) % self.n
        return self.buf[idx]

    def _write(self, x):
        idx = (self.w + np.arange(len(x))) % self.n
        self.buf[idx] = x
        self.w = (self.w + len(x)) % self.n

    def process(self, x, d, fb):
        """Returns the echoes of x, d samples apart, each fb times quieter."""
        d = int(max(1, min(self.n - 1, d)))
        old = self.d if self.d is not None else d
        self.d = d
        out = np.empty_like(x)
        i = 0
        while i < len(x):
            m = min(d, old, len(x) - i)
            y = self._read(d, m)
            if old != d:                       # echo time changed: crossfade
                f = min(m, self.XFADE)
                g = np.linspace(0, 1, f, endpoint=False, dtype=np.float32)[:, None]
                y[:f] = self._read(old, f) * (1 - g) + y[:f] * g
                old = d
            # feedback path: thinner and darker each time round, soft clip
            if fb > 0:
                fbk, self.zhp = sosfilt(self.hp, y, axis=0, zi=self.zhp)
                fbk, self.zlp = sosfilt(self.lp, fbk, axis=0, zi=self.zlp)
                fbk = np.tanh(fb * 1.15 * fbk) / 1.15
            else:                              # just recording: skip the filters
                fbk = np.zeros_like(y)
            xin = x[i:i + m]
            if self.pingpong:
                mono = 0.5 * (xin[:, 0] + xin[:, 1])
                xin = np.stack([mono, np.zeros_like(mono)], axis=1)
                fbk = fbk[:, ::-1]             # bounce to the other side
            self._write((xin + fbk).astype(np.float32))
            if self.pingpong:                  # not hard left/right
                y = np.stack([0.72 * y[:, 0] + 0.28 * y[:, 1],
                              0.28 * y[:, 0] + 0.72 * y[:, 1]], axis=1) * 1.35
            out[i:i + m] = y
            i += m
        return out


class Comb:
    """Freeverb comb: feedback delay with a damping low-pass in the loop."""

    def __init__(self, d):
        self.d = d
        self.buf = np.zeros(d, dtype=np.float64)
        self.w = 0
        self.z = np.zeros(1)

    def process(self, x, fb, damp):
        out = np.empty_like(x)
        i = 0
        while i < len(x):
            m = min(self.d, len(x) - i)
            idx = (self.w + np.arange(m)) % self.d
            y = self.buf[idx]
            out[i:i + m] = y
            f, self.z = lfilter([1 - damp], [1, -damp], y, zi=self.z)
            self.buf[idx] = x[i:i + m] + fb * f
            self.w = (self.w + m) % self.d
            i += m
        return out

    def clear(self):
        self.buf[:] = 0
        self.z[:] = 0


class Allpass:
    def __init__(self, d, g=0.5):
        self.d, self.g = d, g
        self.buf = np.zeros(d, dtype=np.float64)
        self.w = 0

    def process(self, x):
        out = np.empty_like(x)
        i = 0
        while i < len(x):
            m = min(self.d, len(x) - i)
            idx = (self.w + np.arange(m)) % self.d
            b = self.buf[idx]
            xi = x[i:i + m]
            out[i:i + m] = b - xi
            self.buf[idx] = xi + self.g * b
            self.w = (self.w + m) % self.d
            i += m
        return out

    def clear(self):
        self.buf[:] = 0


class Reverb:
    """Stereo Freeverb-style reverb."""
    COMBS = [1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617]
    ALLPASS = [556, 441, 341, 225]
    SPREAD = 23

    def __init__(self, sr):
        s = sr / 44100
        self.ch = []
        for c in range(2):
            off = self.SPREAD * c
            combs = [Comb(int((d + off) * s)) for d in self.COMBS]
            aps = [Allpass(int((d + off) * s)) for d in self.ALLPASS]
            self.ch.append((combs, aps))

    def process(self, x, size):
        fb = 0.70 + 0.28 * size
        damp = 0.45 - 0.25 * size
        out = np.zeros_like(x)
        for c, (combs, aps) in enumerate(self.ch):
            inp = x[:, c].astype(np.float64) * 0.015
            acc = np.zeros_like(inp)
            for cb in combs:
                acc += cb.process(inp, fb, damp)
            for ap in aps:
                acc = ap.process(acc)
            out[:, c] = acc * 3.0
        return out

    def clear(self):
        for combs, aps in self.ch:
            for f in combs + aps:
                f.clear()


class Biquad:
    """2nd order Butterworth filter whose cutoff can change every block."""

    def __init__(self, kind, sr, channels=2):
        self.kind, self.sr = kind, sr
        self.zi = np.zeros((2, channels))
        self.fc = None
        self.b = self.a = None

    def process(self, x, fc):
        fc = float(min(self.sr * 0.45, max(10.0, fc)))
        if self.fc is None or abs(fc - self.fc) / self.fc > 0.002:
            self.b, self.a = butter(2, fc / (self.sr / 2), btype=self.kind)
            self.fc = fc
        y, self.zi = lfilter(self.b, self.a, x, axis=0, zi=self.zi)
        return y

    def reset(self):
        self.zi[:] = 0


def rbj(kind, fc, q, sr):
    """Biquad coefficients (Audio EQ Cookbook) for a low- or high-pass."""
    w = 2 * math.pi * fc / sr
    cw, al = math.cos(w), math.sin(w) / (2 * q)
    if kind == "lowpass":
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]
    else:
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
    a0 = 1 + al
    return (np.array(b) / a0, np.array([1, -2 * cw / a0, (1 - al) / a0]))


class DJFilter:
    """A DJ-mixer style sweep filter: 24 dB/oct, with resonance that grows the
    further you turn, and the cutoff glides smoothly inside each block so a
    fast knob turn sweeps instead of stepping."""

    SUB = 64                             # update the cutoff every 64 samples

    def __init__(self, kind, sr, start):
        self.kind, self.sr = kind, sr
        self.fc = start
        self.key = self.co = None
        self.z1 = np.zeros((2, 2))
        self.z2 = np.zeros((2, 2))

    def process(self, x, fc, q):
        n = len(x)
        fc = float(min(self.sr * 0.45, max(10.0, fc)))
        lo, hi = math.log(self.fc), math.log(fc)
        out = np.empty_like(x, dtype=np.float64)
        steps = max(1, (n + self.SUB - 1) // self.SUB)
        for j in range(steps):
            a, b = j * self.SUB, min(n, (j + 1) * self.SUB)
            f = math.exp(lo + (hi - lo) * (j + 1) / steps)
            key = (round(f, 2), q)
            if key != self.key:              # only recompute when it moves
                self.key = key
                self.co = (rbj(self.kind, f, q, self.sr), rbj(self.kind, f, 0.54, self.sr))
            (b1, a1), (b2, a2) = self.co
            y, self.z1 = lfilter(b1, a1, x[a:b], axis=0, zi=self.z1)
            y, self.z2 = lfilter(b2, a2, y, axis=0, zi=self.z2)
            out[a:b] = y
        self.fc = fc
        return out

    def reset(self):
        self.z1[:] = 0
        self.z2[:] = 0

    def prime(self, x, fc, q):
        self.reset()
        self.fc = fc
        self.process(x, fc, q)


def edge(a, b, n, k, fade=144):
    """Like ramp(), but the change starts at sample k of the block (where the
    pad was actually hit) with a short fade (3 ms), instead of spread over the
    block. A hit late in the block starts its fade a little earlier, so the
    fade always finishes inside the block and never clicks."""
    if a == b:
        return np.full((n, 1), a, dtype=np.float32)
    fade = max(1, min(fade, n))
    k = int(min(max(k, 0), n - fade))
    out = np.full(n, b, dtype=np.float32)
    out[:k] = a
    end = min(n, k + fade)
    out[k:end] = np.linspace(a, b, end - k, endpoint=False, dtype=np.float32)
    return out[:, None]


class Fader:
    """A 0..1 level that glides to a new target in about 3 ms, starting at the
    exact sample a pad was hit, and carries on into the next block if needed
    (so a late hit is neither cut short nor moved earlier)."""

    def __init__(self, v=0.0, fade=144):
        self.v = self.target = float(v)
        self.fade = fade
        self.step = 0.0

    def set(self, v):
        self.v = self.target = float(v)

    @property
    def on(self):
        return self.v > 0 or self.target > 0

    def block(self, target, n, k=0):
        out = np.empty(n, dtype=np.float32)
        start = 0
        if target != self.target:
            self.target = float(target)
            self.step = (self.target - self.v) / self.fade
            start = int(min(max(k, 0), n - 1))
        out[:start] = self.v
        if self.v == self.target:
            out[start:] = self.v
        else:
            left = int(math.ceil(abs(self.target - self.v) / abs(self.step) - 1e-9))
            m = min(n - start, left)
            seg = self.v + self.step * np.arange(1, m + 1)
            if m == left:
                seg[-1] = self.target
            out[start:start + m] = seg
            self.v = float(seg[-1])
            out[start + m:] = self.v
        return out[:, None]


def ramp(a, b, n):
    """Per-sample linear ramp from a to b, shaped (n, 1) for stereo."""
    return np.linspace(a, b, n, endpoint=False, dtype=np.float32)[:, None]


def smooth(cur, target, amount):
    return cur + (target - cur) * amount


# --------------------------------------------------------------------------
# Demo house beat, generated live so it always follows the tempo
# --------------------------------------------------------------------------

class DemoBeat:
    BASS = [43.65, 43.65, 51.91, 38.89]   # F1, F1, G#1, D#1 (one note per bar)
    CHORDS = [[349.2, 415.3, 523.3], [349.2, 415.3, 523.3],
              [415.3, 523.3, 622.3], [311.1, 392.0, 466.2]]

    def __init__(self, sr):
        self.sr = sr
        self.rng = np.random.default_rng(1)

    def render(self, beats, spb):
        """beats: beat position of each sample. spb: seconds per beat."""
        n = len(beats)
        out = np.zeros(n)
        noise = self.rng.uniform(-1, 1, n)

        # kick on every beat
        t = (beats % 1.0) * spb
        f = 45 + 110 * np.exp(-t * 28)
        ph = 2 * np.pi * (45 * t + 110 * (1 - np.exp(-t * 28)) / 28)
        out += 0.9 * np.sin(ph) * np.exp(-t * 6) * (t < 0.45)
        _ = f

        # open hat on the off-beat, closed hats on 16ths
        t_off = ((beats - 0.5) % 1.0) * spb
        hat = np.diff(np.concatenate([[0], noise]))       # crude high-pass
        out += 0.22 * hat * np.exp(-t_off * 18)
        t16 = (beats % 0.25) * spb
        out += 0.06 * hat * np.exp(-t16 * 90)

        # clap on beats 2 and 4
        t_clap = ((beats - 1) % 2.0) * spb
        env = np.exp(-t_clap * 22) + 0.5 * np.exp(-np.maximum(0, t_clap - 0.012) * 30) * (t_clap > 0.012)
        out += 0.30 * noise * env * (t_clap < 0.3)

        # off-beat bass
        bar = (np.floor(beats / 4) % 4).astype(int)
        bf = np.array(self.BASS)[bar] * 2
        tb = ((beats - 0.5) % 1.0) * spb
        benv = np.minimum(1, tb * 200) * np.exp(-tb * 7) * (((beats - 0.5) % 1.0) < 0.42)
        out += 0.45 * np.tanh(2.5 * np.sin(2 * np.pi * bf * tb)) * benv

        # chord stab on the "and" of 4 and on 1 of every bar
        tc = ((beats + 0.5) % 2.0) * spb
        cenv = np.minimum(1, tc * 300) * np.exp(-tc * 9) * (tc < 0.5)
        chords = np.array(self.CHORDS)[bar]
        stab = sum(np.sign(np.sin(2 * np.pi * chords[:, j] * tc)) for j in range(3))
        out += 0.045 * stab * cenv

        out = np.tanh(out * 0.9) * 0.6
        # tiny stereo width: hats a bit to the right
        st = np.stack([out, out], axis=1)
        st[:, 1] += 0.03 * hat * np.exp(-t16 * 90)
        return st.astype(np.float32)


# --------------------------------------------------------------------------
# The effects engine
# --------------------------------------------------------------------------

class Isolator:
    """3-band isolator: splits low / mid / high and lets you kill each one.
    Linkwitz-Riley crossovers, so with nothing killed the bands add back up
    to the full sound."""

    def __init__(self, sr):
        def lr4(fc, kind):
            s = butter(2, fc / (sr / 2), kind, output="sos")
            return np.vstack([s, s])
        self.lp1, self.hp1 = lr4(ISO_LOW, "lowpass"), lr4(ISO_LOW, "highpass")
        self.lp2, self.hp2 = lr4(ISO_HIGH, "lowpass"), lr4(ISO_HIGH, "highpass")
        self.z = {k: np.zeros((2, 2, 2)) for k in ("lp1", "hp1", "lp2", "hp2", "aplp", "aphp")}
        self.g = [1.0, 1.0, 1.0]

    def _f(self, name, sos, x):
        y, self.z[name] = sosfilt(sos, x, axis=0, zi=self.z[name])
        return y

    def prime(self, x):
        """Warm the filters up on recent audio before switching in (no click)."""
        for k in self.z:
            self.z[k][:] = 0
        self.g = [1.0, 1.0, 1.0]
        self.process(x, (False, False, False))

    def process(self, x, kills):
        low = self._f("lp1", self.lp1, x)
        rest = self._f("hp1", self.hp1, x)
        mid = self._f("lp2", self.lp2, rest)
        high = self._f("hp2", self.hp2, rest)
        # put the low band through the same phase shift as mid + high
        low = self._f("aplp", self.lp2, low) + self._f("aphp", self.hp2, low)
        n = len(x)
        out = np.zeros_like(x, dtype=np.float64)
        for j, band in enumerate((low, mid, high)):
            target = 0.0 if kills[j] else 1.0
            out += band * ramp(self.g[j], target, n)
            self.g[j] = target
        return out.astype(np.float32)


class Engine:
    HIST_SECONDS = 10

    def __init__(self, controls, sr=SR, bpm=DEFAULT_BPM, link=None, demo=False):
        self.c = controls
        self.sr = sr
        self.bpm = bpm
        self.beat = 0.0              # running beat position
        self.link = link
        self.mode = "DEMO"
        self.demo = DemoBeat(sr) if demo else None
        self.taps = []
        # seconds to add to Link's beat so the effects line up with what you
        # hear (set by the hub from the audio delay, plus your sync nudge)
        self.sync_offset = 0.0
        self.nudge = 0.0             # seconds: + moves the effects later
        self.tempo_pref = "auto"     # "auto" (Link, else listen) or "manual"
        self.detected = None         # beat found by BeatDetector

        self.echo = EchoLine(int(sr * 4.5), sr)
        # ECHO OUT: repeats get thinner faster, so the tail never muddies the next track
        self.eout = EchoLine(int(sr * 4.5), sr, hp=420, lp=4200)
        self.verb = Reverb(sr)
        self.verb_hp = butter(2, 220 / (sr / 2), "highpass", output="sos")   # keeps tails off the kick
        self.verb_hz = np.zeros((1, 2, 2))
        self.lpf = DJFilter("lowpass", sr, 20000.0)
        self.hpf = DJFilter("highpass", sr, 10.0)
        self.noise_hp = Biquad("highpass", sr)
        self.iso = Isolator(sr)
        self.rng = np.random.default_rng(7)

        self.hn = int(sr * self.HIST_SECONDS)
        self.hist = np.zeros((self.hn, 2), dtype=np.float32)
        self.abs = 0                 # samples processed so far

        # smoothed values
        self.echo_send = Fader()
        self.verb_send = Fader()
        self.lp_fc = 20000.0
        self.hp_fc = 10.0
        self.wet = KNOB_DEFAULTS[7]
        self.dry = 1.0
        self.crush_mix = 0.0
        self.crush_last = np.zeros(2, dtype=np.float32)
        self.eout_gain = 0.0

        # effect state
        self.echo_time = 1/2
        self.build_start = None
        self.roll = None             # (length in beats, start sample)
        self.roll_mix = Fader()
        self.build_was = False
        # idle tracking: effects that aren't doing anything are skipped (saves CPU)
        self.echo_idle = self.verb_idle = True
        self.echo_quiet = self.verb_quiet = 0
        self.iso_mix = Fader()
        self.filt_on = False
        self.prev_pre = np.zeros((256, 2), np.float32)   # last block before filters
        self.prev_iso = np.zeros((256, 2), np.float32)
        self.t_block = None          # when the last block was processed
        self.limit_gain = 1.0
        self.rel = None              # release FX state
        self.was_firing = False
        self.prev = {}
        self.level = 0.0
        self.active = []

    # ---- tempo -----------------------------------------------------------
    # Where the beat comes from, best first:
    #   LINK    Serato's own beat over Ableton Link (tightest)
    #   AUTO    found by listening to the music coming in (no Link needed)
    #   MANUAL  the BPM you tapped or typed in the hub
    #   DEMO    the demo beat's own tempo
    def _tempo(self, n):
        spb = 60.0 / self.bpm
        self.beat += n / self.sr / spb          # beat at the start of the next block
        if self.tempo_pref != "manual":
            if self.link and self.link.ok and self.link.peers() > 0:
                tb = self.link.tempo_beat()
                if tb:
                    self.mode = "LINK"
                    self.bpm = tb[0]
                    # Link's beat right now, moved by the audio delay so it
                    # matches the beat of the music in this block
                    target = tb[1] + (self.sync_offset - self.nudge) * tb[0] / 60.0
                    self._ease(target)
                    return
            d = self.detected
            if d is not None and self.demo is None:
                self.mode = "AUTO"
                self.bpm = d["bpm"]
                spbs = self.sr * 60.0 / d["bpm"]
                target = d["beat"] + (self.abs + n - d["abs"]) / spbs - self.nudge * d["bpm"] / 60.0
                self._ease(target)
                return
        self.mode = "MANUAL" if (self.tempo_pref == "manual" or self.demo is None) else "DEMO"

    def _ease(self, target):
        err = target - self.beat
        if abs(err) > 0.25:
            self.beat = target          # big jump (tempo nudge, new track): snap
        else:
            self.beat += err * 0.15     # small timing wobble: ease in

    def set_manual_bpm(self, bpm):
        if 50 <= bpm <= 220:
            self.bpm = float(bpm)

    def _tap(self, when):
        self.taps = [t for t in self.taps if when - t < 2.5] + [when]
        if len(self.taps) >= 2:
            iv = np.diff(self.taps)
            bpm = 60.0 / float(np.median(iv))
            if 60 <= bpm <= 200:
                self.bpm = bpm
        # the tap lands on a beat
        self.beat = float(round(self.beat))

    # ---- history (for roll, brake, backspin) --------------------------------
    def _hist_write(self, x):
        idx = (self.abs + np.arange(len(x))) % self.hn
        self.hist[idx] = x

    def _hist_read(self, pos):
        """pos: absolute sample positions (float ok), linear interpolation."""
        p0 = np.floor(pos).astype(np.int64)
        fr = (pos - p0)[:, None].astype(np.float32)
        a = self.hist[p0 % self.hn]
        b = self.hist[(p0 + 1) % self.hn]
        return a + (b - a) * fr

    @staticmethod
    def _latest(held, names):
        """The most recently pressed of these effects, or None."""
        best = None
        for nm in names:
            if nm in held and (best is None or held[nm] > held[best]):
                best = nm
        return best

    # ---- main block --------------------------------------------------------
    def process(self, x):
        """x: (n, 2) float32 input (ignored in demo mode). Returns (n, 2)."""
        n = len(x)
        c = self.c
        # Pad timing: a pad hit between the last block and this one starts at
        # the matching sample of this block, so every hit has the same delay
        # (one block) instead of landing anywhere from 0 to one block late.
        now = time.perf_counter()
        t_prev = self.t_block if self.t_block is not None else now - n / self.sr
        span = max(1e-4, now - t_prev)
        self.t_block = now
        stamps = c.stamp_snapshot()

        def at(*names):
            ks = [int((stamps[nm] - t_prev) / span * n) for nm in names
                  if nm in stamps and stamps[nm] > t_prev]
            return min(n - 1, max(ks)) if ks else 0

        panic = False
        for ev, when in c.pop_events():
            if ev == "tap":
                self._tap(when)
            elif ev == "panic":
                panic = True

        beat0 = self.beat
        self._tempo(n)
        spb = 60.0 / self.bpm
        spbs = spb * self.sr                       # samples per beat
        beats = beat0 + np.arange(n) / spbs        # beat position per sample

        if self.demo is not None:
            x = self.demo.render(beats, spb)

        self._hist_write(x)
        held = c.snapshot()
        pressed = {k for k, v in held.items() if self.prev.get(k) != v}
        self.prev = held
        H = held.__contains__
        abs_pos = self.abs + np.arange(n)
        sig = x

        # ---- BUILD: a roll that keeps getting shorter, rising filter, reverb,
        # noise riser. Everything stops dead the moment you let go (the drop).
        build = 0.0
        if H("BUILD"):
            if "BUILD" in pressed or self.build_start is None:
                self.build_start = beat0 + at("BUILD") / spbs
            blen = pick(BUILD_LENS, c.k("BUILD LEN"))
            build = min(1.0, (self.beat - self.build_start) / blen)
        else:
            self.build_start = None
        build_drop = self.build_was and not H("BUILD")
        self.build_was = H("BUILD")

        # ---- ROLL: repeats a slice that starts on the beat grid ---------------
        # Each repeat crossfades from where the last one would have carried on,
        # so the loop point doesn't click, and the roll fades in and out.
        rname = self._latest(held, list(STEP_ROLL) + ["ROLL"])
        L = None
        if rname:
            L = STEP_ROLL.get(rname) or pick(ROLL_LENS, c.k("ROLL LEN"))
        elif H("BUILD"):
            L = build_roll_len(build)
        if L:
            if self.roll is None or self.roll[0] != L:
                start_beat = math.floor(beat0 / L) * L
                start = self.abs - int(round((beat0 - start_beat) * spbs))
                self.roll = (L, start)
        r_target = 1.0 if L else 0.0
        if self.roll is not None and (L or self.roll_mix.on):
            L, start = self.roll
            Ls = max(64, int(round(L * spbs)))
            rel = abs_pos - start
            k = rel % Ls
            loop = self.hist[(start + k) % self.hn]
            F = max(1, min(Ls // 4, int(0.006 * self.sr)))
            wrap = (k < F) & (rel >= Ls)
            if wrap.any():
                g = np.minimum(1.0, k / F)[:, None].astype(np.float32)
                cont = self.hist[(start + Ls + k) % self.hn]
                loop = np.where(wrap[:, None], loop * g + cont * (1 - g), loop)
            mix = self.roll_mix.block(r_target, n, at("ROLL", "BUILD", *STEP_ROLL))
            sig = sig * (1 - mix) + loop * mix
        else:
            self.roll_mix.set(r_target if L else 0.0)
        if not L and not self.roll_mix.on:
            self.roll = None

        # ---- RELEASE FX: arm on press, fire on the next beat -----------------
        relname = self._latest(held, RELEASE_FX)
        if relname is None:
            self.rel = None
        elif self.rel is None or self.rel["kind"] != relname or relname in pressed:
            fire_beat = math.ceil(beat0 + 1e-9)
            self.rel = {"kind": relname, "fire_beat": fire_beat,
                        "fire_abs": None, "pos": None}
        f = n                                   # sample where the effect starts
        if self.rel:
            r = self.rel
            if r["fire_abs"] is None:
                if beats[-1] >= r["fire_beat"] or beat0 >= r["fire_beat"]:
                    f = int(np.searchsorted(beats, r["fire_beat"]))
                    r["fire_abs"] = self.abs + f
                    r["pos"] = float(self.abs + f)
            else:
                f = 0
        firing = self.rel is not None and self.rel["fire_abs"] is not None
        if self.was_firing and not firing:
            sig = sig * ramp(0.0, 1.0, n)       # track comes back without a click
        self.was_firing = firing

        # echo out: the eout line always records the last half beat, so when it
        # fires the echoes start straight away
        eo_d = ECHO_OUT_TIME * spbs
        if firing and self.rel["kind"] == "ECHO OUT":
            if f > 0:
                self.eout.process(sig[:f], eo_d, 0.0)
            tail = self.eout.process(np.zeros((n - f, 2), np.float32), eo_d, 0.72)
            # the whole tail fades away over about 4 beats
            t = (abs_pos[f:] - self.rel["fire_abs"]).astype(np.float32)
            fade = np.clip(1.0 - t / (ECHO_OUT_FADE * spbs), 0.0, 1.0) ** 1.4
            eout = np.zeros_like(sig)
            eout[f:] = tail * fade[:, None]
            self.eout_gain = 1.0
            mute = np.ones((n, 1), np.float32)
            mute[f:] = 0.0
            sig = sig * mute
        elif self.eout_gain > 0:            # pad let go: tail fades out, no click
            eout = self.eout.process(np.zeros_like(sig), eo_d, 0.72) * ramp(1.0, 0.0, n)
            self.eout.clear()
            self.eout_gain = 0.0
        else:
            self.eout.process(sig, eo_d, 0.0)
            eout = None

        if firing and self.rel["kind"] in ("BACKSPIN", "VINYL STOP"):
            r = self.rel
            m = n - f
            t = (abs_pos[f:] - r["fire_abs"]).astype(np.float64)
            if r["kind"] == "VINYL STOP":
                T = VINYL_STOP_LEN * spbs
                speed = np.clip(1.0 - t / T, 0.0, 1.0) ** 1.5
                gain = np.minimum(1.0, speed * 4)
            else:
                T = BACKSPIN_LEN * spbs
                u = np.clip(t / T, 0.0, 1.0)
                speed = -3.2 * (1.0 - u) ** 2 * np.minimum(1.0, t / (0.04 * T) + 0.2)
                gain = np.minimum(1.0, np.abs(speed) * 2) * (u < 1)
            pos = r["pos"] + np.cumsum(speed)
            r["pos"] = float(pos[-1]) if m else r["pos"]
            out_seg = self._hist_read(pos) * gain[:, None].astype(np.float32)
            sig = sig.copy()
            sig[f:] = out_seg


        # ---- FILTER knob and build-up sweep --------------------------------
        fv = c.fx_k("FILTER")
        lp_target, hp_target = 20000.0, 10.0
        depth = 0.0                              # how far from the middle, 0..1
        if fv < 0.47:
            depth = (0.47 - fv) / 0.47
            lp_target = 20000.0 * (120 / 20000) ** (depth ** 0.85)
        elif fv > 0.53:
            depth = (fv - 0.53) / 0.47
            hp_target = 20.0 * (5000 / 20.0) ** (depth ** 0.85)
        if build > 0:
            hp_target = max(hp_target, 30.0 * (2500 / 30.0) ** build)
            depth = max(depth, 0.7 * build)
        q = 0.75 + 1.35 * depth                  # more resonance further out
        if fv < 0.47:
            q = 0.75 + 0.85 * depth              # low-pass: less boom at the bottom
        self.lp_fc = math.exp(smooth(math.log(self.lp_fc), math.log(lp_target), 0.35))
        self.hp_fc = math.exp(smooth(math.log(self.hp_fc), math.log(hp_target), 0.35))
        q_lp = q if fv < 0.47 else 0.75
        q_hp = q if (fv > 0.53 or build > 0) else 0.75
        want = self.lp_fc < 19000 or self.hp_fc > 12 or lp_target < 19000 or hp_target > 12
        if want and not self.filt_on:            # switching in: warm up first
            self.lpf.prime(self.prev_pre, self.lp_fc, q_lp)
            self.hpf.prime(self.prev_pre, self.hp_fc, q_hp)
        pre = sig
        if want or self.filt_on:
            y = self.lpf.process(sig, self.lp_fc, q_lp)
            y = self.hpf.process(y, self.hp_fc, q_hp).astype(np.float32)
            if want:
                sig = y
            else:                                # back to flat: crossfade out
                m = ramp(1.0, 0.0, n)
                sig = (y * m + sig * (1 - m)).astype(np.float32)
        self.filt_on = want
        self.prev_pre = pre

        # ---- ISOLATOR kills -------------------------------------------------
        kills = (H("KILL LOW") or H("BASS KILL"), H("KILL MID"), H("KILL HIGH"))
        iso_target = 1.0 if any(kills) else 0.0
        if iso_target or self.iso_mix.on:        # skipped entirely when unused
            if not self.iso_mix.on:
                self.iso.prime(self.prev_iso)
            y = self.iso.process(sig, kills)
            m = self.iso_mix.block(iso_target, n, at("BASS KILL", "KILL LOW", "KILL MID", "KILL HIGH"))
            self.prev_iso = sig
            sig = (sig * (1 - m) + y * m).astype(np.float32)
        else:
            self.prev_iso = sig

        # ---- CRUSH: fewer bits and a lower sample rate -----------------------
        cr_target = 1.0 if (H("CRUSH") or c.fx_k("CRUSH") > 0.03) else 0.0
        if cr_target or self.crush_mix:
            a = max(0.05, c.fx_k("CRUSH"))
            bits = 12 - 9 * a                        # 12 bits down to 3
            hold = 1 + int(a * 15)                   # sample-rate divider
            kk = abs_pos % hold
            idx = np.where(kk == 0, np.arange(n), -1)
            idx = np.maximum.accumulate(idx)
            held_s = np.where((idx >= 0)[:, None], sig[np.maximum(idx, 0)], self.crush_last)
            self.crush_last = held_s[-1].copy()
            q = 2 ** (bits - 1)
            crushed = np.round(held_s * q) / q
            mix = ramp(self.crush_mix, cr_target, n)
            sig = (sig * (1 - mix) + crushed * mix).astype(np.float32)
        self.crush_mix = cr_target

        if build > 0:
            nz = self.rng.uniform(-1, 1, (n, 2)).astype(np.float32)
            nz = self.noise_hp.process(nz, 300 + 6000 * build).astype(np.float32)
            sig = sig + nz * (0.25 * build ** 2)
            sig = sig * (1.0 - 0.25 * build)        # duck the track a little

        # ---- ECHO and REVERB sends (tails keep ringing after release) -------
        ename = self._latest(held, list(STEP_ECHO) + ["ECHO", "DUB"])
        if ename in STEP_ECHO:
            self.echo_time = STEP_ECHO[ename]
        elif ename:
            self.echo_time = pick(ECHO_TIMES, c.k("ECHO TIME"))
        e_target = 1.0 if ename else 0.0
        v_target = 1.0 if (H("REVERB") or H("DUB")) else 0.0
        if build > 0:
            v_target = max(v_target, 0.6 * build)   # builds get washy
        e_ramp = self.echo_send.block(e_target, n, at("ECHO", "DUB", *STEP_ECHO))
        v_ramp = self.verb_send.block(v_target, n, at("REVERB", "DUB", "BUILD"))

        fb = 0.15 + 0.75 * c.k("FEEDBACK")
        # echo and reverb are skipped once nothing is going in and the tail has died
        if e_target or not self.echo_idle:
            e_out = self.echo.process(sig * e_ramp, self.echo_time * spbs, fb)
            self.echo_idle = False
            self.echo_quiet = 0 if (e_target or np.max(np.abs(e_out)) > 2e-4) else self.echo_quiet + 1
            if self.echo_quiet * n > self.sr // 2:
                self.echo.clear()
                self.echo_idle = True
        else:
            e_out = np.zeros_like(sig)
        if v_target or not self.verb_idle:
            v_in, self.verb_hz = sosfilt(self.verb_hp, sig * v_ramp, axis=0, zi=self.verb_hz)
            v_out = self.verb.process(v_in, c.k("VERB SIZE")).astype(np.float32) * 1.25
            self.verb_idle = False
            self.verb_quiet = 0 if (v_target or np.max(np.abs(v_out)) > 2e-4) else self.verb_quiet + 1
            if self.verb_quiet * n > self.sr // 2:
                self.verb.clear()
                self.verb_idle = True
        else:
            v_out = np.zeros_like(sig)
        if build_drop and not H("REVERB") and not H("DUB"):
            v_out = v_out * ramp(1.0, 0.0, n)    # BUILD let go: the wash stops dead
            self.verb.clear()
            self.verb_idle = True
            self.verb_send.set(0.0)

        wet_target = c.k("FX LEVEL")
        w = ramp(self.wet, wet_target, n) * 1.2
        self.wet = wet_target
        # MUTE pad: track drops out, echo and reverb tails keep going
        d_target = 0.0 if H("MUTE") else 1.0
        dry = ramp(self.dry, d_target, n)
        self.dry = d_target
        # when echo/reverb is held, the dry signal dips so the effect is heard
        dry_gain = dry * (1.0 - 0.25 * np.maximum(e_ramp, v_ramp) * w)
        if panic:                                # PANIC: tails fade out in one block
            pf = edge(1.0, 0.0, n, at("__panic__"), fade=96)
            e_out, v_out = e_out * pf, v_out * pf
            if eout is not None:
                eout = eout * pf
        out = sig * dry_gain + (e_out + v_out) * w
        if eout is not None:
            out = out + eout * 0.9
        if panic:
            self.echo.clear()
            self.verb.clear()
            self.eout.clear()
            self.echo_send.set(0.0)
            self.verb_send.set(0.0)
            self.echo_idle = self.verb_idle = True

        # ---- safety limiter ----------------------------------------------------
        # Untouched unless the level would clip: then it turns down smoothly
        # (fast attack, slow release) instead of squashing everything all the time.
        out = np.nan_to_num(out).astype(np.float32)
        peak = float(np.max(np.abs(out))) if n else 0.0
        want = min(1.0, LIMIT / peak) if peak > LIMIT else 1.0
        g0 = self.limit_gain
        if want < g0:
            g1 = want                                      # attack: right away
        else:
            g1 = g0 + (1.0 - g0) * min(1.0, n / (0.08 * self.sr))   # release ~80 ms
            g1 = min(g1, want) if want < 1.0 else g1
            if g1 > 0.9999:
                g1 = 1.0
        if g0 != 1.0 or g1 != 1.0:
            out = out * ramp(g0, g1, n)
            if want < g0:
                out = out * np.minimum(1.0, LIMIT / np.maximum(np.abs(out), 1e-9))   # no overs in the attack
        self.limit_gain = g1
        out = np.clip(out, -1.0, 1.0)

        self.abs += n
        self.level = max(float(np.max(np.abs(out))), self.level * 0.85)
        self.active = [nm for nm in ALL_PADS if nm in held and nm not in ("TAP", "PANIC")]
        return out

    def status(self):
        held = self.c.snapshot()
        armed = None
        if self.rel and self.rel["fire_abs"] is None:
            armed = self.rel["kind"]
        return {
            "bpm": round(self.bpm, 1),
            "mode": self.mode,
            "beat": self.beat,
            "page": self.c.page,
            "held": list(held),
            "armed": armed,
            "knobs": list(self.c.knobs),
            "level": round(self.level, 3),
            "active": self.active,
            "labels": self.knob_labels(),
            "panic_at": self.c.panic_at,
            "bypass": sorted(self.c.bypass),
        }

    def knob_labels(self):
        k = self.c.k
        fv = self.c.fx_k("FILTER")
        if fv < 0.47:
            ftxt = f"LP {int(self.lp_fc)} Hz"
        elif fv > 0.53:
            ftxt = f"HP {int(self.hp_fc)} Hz"
        else:
            ftxt = "OFF"
        a = self.c.fx_k("CRUSH")
        return [
            ftxt,
            fmt_beats(pick(ECHO_TIMES, k("ECHO TIME"))),
            f"{int(100 * k('FEEDBACK'))}%",
            f"{int(100 * k('FX LEVEL'))}%",
            fmt_beats(pick(ROLL_LENS, k("ROLL LEN"))),
            f"{int(100 * k('VERB SIZE'))}%",
            f'{pick(BUILD_LENS, k("BUILD LEN")) // 4} bars',
            "OFF" if a <= 0.03 else f"{round(12 - 9 * a)}-bit",
        ]



# --------------------------------------------------------------------------
# Beat finder: tempo and beat from the music itself, for when Link is off
# --------------------------------------------------------------------------

class BeatDetector:
    """Listens to the last few seconds of the music coming in and finds the
    BPM and where the beats land (kick drums and other hits). Runs in its own
    thread about once a second and hands the result to the engine, which then
    eases onto it the same way it follows Link."""

    SECONDS = 8.0
    FPS = 200                        # onset frames per second

    def __init__(self, engine):
        self.e = engine
        sr = engine.sr / 4                  # analysed at a quarter of the rate (lighter)
        self.hop = int(sr // self.FPS)
        self.sr4 = sr
        self.low = butter(2, 160 / (sr / 2), "lowpass", output="sos")
        self.high = butter(2, 2500 / (sr / 2), "highpass", output="sos")
        self.last = None             # last accepted (bpm, time)
        self.pending = None
        self.jump = None
        self.confidence = 0.0
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self):
        while not self.stop.wait(1.0):
            try:
                self.step()
            except Exception:
                pass

    def _envelope(self, mono):
        h = self.hop
        m = len(mono) // h * h
        out = None
        for sos, w in ((self.low, 1.0), (self.high, 0.35)):
            y = sosfilt(sos, mono[:m])
            e = (y * y).reshape(-1, h).mean(axis=1)
            e = np.log1p(1000.0 * e / (np.mean(e) + 1e-12))
            f = np.maximum(0.0, np.diff(e, prepend=e[0]))
            out = w * f if out is None else out + w * f
        out = out - np.convolve(out, np.ones(25) / 25, mode="same")   # remove slow swell
        return np.maximum(out, 0.0)

    @staticmethod
    def _comb(env, period, phases):
        """Average onset strength on a beat grid of this period, per phase."""
        k = np.arange(int((len(env) - phases.max() - 2) / period))
        pos = phases[:, None] + k[None, :] * period
        i0 = pos.astype(np.int64)
        fr = pos - i0
        v = env[i0] * (1 - fr) + env[i0 + 1] * fr
        return v.mean(axis=1)

    def analyse(self, audio, end_abs):
        """audio: (n, 2) samples ending at absolute sample end_abs.
        Returns (bpm, abs sample of a beat, confidence) or None."""
        mono = audio.mean(axis=1).astype(np.float64)
        if np.sqrt(np.mean(mono ** 2)) < 0.003:          # silence
            return None
        mono = mono[:len(mono) // 4 * 4].reshape(-1, 4).mean(axis=1)
        env = self._envelope(mono)
        fps = self.sr4 / self.hop
        # 1) rough tempo from the autocorrelation, DJ range 80-160 BPM
        x = env - env.mean()
        ac = np.correlate(x, x, mode="full")[len(x) - 1:]
        lo, hi = int(fps * 60 / 160), int(fps * 60 / 80) + 1
        lags = np.arange(lo, hi)
        bpms = 60 * fps / lags
        weight = np.exp(-0.5 * (np.log2(bpms / 124.0) / 0.6) ** 2)
        score = ac[lags] + 0.5 * ac[np.minimum(2 * lags, len(ac) - 1)]
        rough = float(bpms[np.argmax(score * weight)])
        # 2) fine tempo + phase: the beat grid that lands on the most hits
        # (coarse steps first, then fine steps around the best: light on CPU)
        def search(bpms, step):
            best = (-1.0, None, None, None)
            for bpm in bpms:
                period = 60 * fps / bpm
                phases = np.arange(0, period, step)
                c = self._comb(env, period, phases)
                j = int(np.argmax(c))
                if c[j] > best[0]:
                    best = (float(c[j]), float(bpm), float(phases[j]), float(np.mean(c)))
            return best
        coarse = search(np.arange(rough * 0.97, rough * 1.03, 0.25), 1.0)
        peak, bpm, phase, mean = search(np.arange(coarse[1] - 0.3, coarse[1] + 0.3, 0.02), 0.5)
        conf = peak / (mean + 1e-9)
        beat_abs = end_abs - 4 * len(mono) + 4 * phase * self.hop
        return bpm, beat_abs, conf

    def step(self):
        e = self.e
        if e.demo is not None or e.mode == "LINK" or e.tempo_pref == "manual":
            return                                      # not needed right now
        n = int(self.SECONDS * e.sr)
        end = e.abs
        if end < n:
            return
        idx = (end - n + np.arange(n)) % e.hn
        r = self.analyse(e.hist[idx], end)
        if r is None:
            self.confidence = 0.0
            return
        bpm, beat_abs, conf = r
        self.confidence = conf
        if conf < 6.0:
            return                                      # breakdown, no clear beat
        # take a new tempo only once it's been heard twice in a row
        if self.last and abs(bpm - self.last) / self.last < 0.01:
            bpm = 0.7 * self.last + 0.3 * bpm
        elif not (self.pending and abs(bpm - self.pending) / self.pending < 0.01):
            self.pending = bpm
            if self.last is not None:
                bpm = self.last
            else:
                return
        self.last = bpm
        # don't jump to a different place in the beat (e.g. the off-beat) on
        # one reading: only move when it's heard there twice in a row
        d = e.detected
        if d is not None:
            pred = d["beat"] + (beat_abs - d["abs"]) * d["bpm"] / 60.0 / e.sr
            off = pred - round(pred)
            if abs(off) > 0.12:
                if self.jump is None or abs(off - self.jump) > 0.08:
                    self.jump = off
                    return
            self.jump = None
        # number the beat so it's the one nearest the engine's own count
        spbs = e.sr * 60.0 / e.bpm
        here = e.beat - (e.abs - beat_abs) / spbs
        e.detected = {"bpm": bpm, "abs": beat_abs, "beat": float(round(here)),
                      "time": time.time(), "conf": conf}


# --------------------------------------------------------------------------
# MIDI (real LPD8)
# --------------------------------------------------------------------------

def pad_mode(kind, note=None, control=None, program=None):
    """Which LPD8 program a pad hit came from: "note" = program 1 (effects),
    "cc" = program 2 (stems). None otherwise (knobs, PROG CHNG pads).
    (The names are kept from when NOTE / CC picked the layout.)"""
    if (kind in ("note_on", "note_off") and note in PADS) or \
            (kind == "control_change" and control in PAD_CCS):
        return "note"
    if (kind in ("note_on", "note_off") and note in LIT_NOTES) or \
            (kind == "control_change" and control in LIT_CCS):
        return "cc"
    return None


# Vertical mode: the LPD8 turned a quarter turn clockwise, pads at the top.
# The two rows of pads become two columns (pads 1-4 left, 5-8 right) and the
# knobs sit below (K5-K8 left, K1-K4 right), so the rows swap jobs: the left
# column does what the top row did, and deck 1 stays on the left.
VERTICAL = False


def place(i):
    """The job of physical pad / knob i (0-7), after vertical mode."""
    return (i + 4) % 8 if VERTICAL else i


def handle_midi(controls, kind, note=None, velocity=0, control=None, value=0,
                source="lpd8", program=None):
    """The one place LPD8 messages are turned into effects. The real LPD8 and
    the on-screen pad both come through here with the same notes and CCs."""
    # 4.10: two separate LPD8 programs, NOTE / CC don't matter.
    # Program 1 (hold pads) = effects, program 2 (toggle pads, lit) = stems.
    if kind in ("note_on", "note_off") and note in PADS:
        on = kind == "note_on" and velocity > 0
        controls.pad(place(PADS.index(note)), on, source=source)
    elif kind == "control_change" and control in PAD_CCS:
        controls.pad(place(PAD_CCS.index(control)), value > 0, source=source + " cc")
    # PROG CHNG pads do nothing
    # program 2: the stem follows the pad's light (lit = stem out)
    elif kind in ("note_on", "note_off") and note in LIT_NOTES:
        lit = kind == "note_on" and velocity > 0
        controls.push(f"stem{place(LIT_NOTES.index(note))}={int(lit)}")
    elif kind == "control_change" and control in LIT_CCS:
        controls.push(f"stem{place(LIT_CCS.index(control))}={int(value > 0)}")
    elif kind == "control_change":
        if control in KNOBS:
            controls.knob(place(KNOBS.index(control)), value / 127)
        elif control in KNOBS_ALT:
            controls.knob(place(KNOBS_ALT.index(control)), value / 127)


def start_midi(controls, name_filter):
    try:
        import mido
    except ImportError:
        print("MIDI: mido not installed, skipping (pip install mido python-rtmidi)")
        return []
    try:
        names = mido.get_input_names()
    except Exception as e:
        print(f"MIDI: could not list ports ({e})")
        return []
    wanted = [n for n in names if name_filter.lower() in n.lower()]
    if not wanted:
        print(f"MIDI: no input matching '{name_filter}'. Found: {names or 'none'}")
        return []

    def handle(msg):
        handle_midi(controls, msg.type, note=getattr(msg, "note", None),
                    velocity=getattr(msg, "velocity", 0),
                    control=getattr(msg, "control", None),
                    value=getattr(msg, "value", 0), source="lpd8")

    ports = []
    for n in wanted:
        try:
            ports.append(mido.open_input(n, callback=handle))
            print(f"MIDI: listening to {n}")
        except Exception as e:
            print(f"MIDI: could not open {n} ({e})")
    return ports


def midi_monitor():
    import mido
    names = mido.get_input_names()
    if not names:
        print("No MIDI inputs found. Is the pad plugged in?")
        return
    print("Press pads and turn knobs. Ctrl+C to stop.")
    for n in names:
        print(" -", n)
    ports = [mido.open_input(n, callback=lambda m, n=n: print(f"[{n}] {m}")) for n in names]
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        for p in ports:
            p.close()


# --------------------------------------------------------------------------
# Virtual pad (browser / phone)
# --------------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))


def start_web(engine, controls, port, phone, verbose=False):
    page_path = os.path.join(HERE, "pad.html")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(page_path, "rb") as f:
                    page = f.read()
                cfg = json.dumps({"pages": [[p, PAGES[p]] for p in PAGE_ORDER],
                                  "release": RELEASE_FX, "knobs": KNOB_NAMES,
                                  "padNotes": PADS, "knobCCs": KNOBS,
                                  "defaults": KNOB_DEFAULTS}).encode()
                page = page.replace(b"/*CONFIG*/null", cfg)
                self._send(200, page, "text/html; charset=utf-8")
            elif self.path == "/state":
                self._send(200, json.dumps(engine.status()).encode(), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            try:
                ln = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(ln) or b"{}")
                if self.path == "/midi":
                    # the on-screen pad sends the same MIDI messages as an LPD8
                    kind = str(data["type"])
                    n = data.get("note")
                    cc = data.get("control")
                    handle_midi(controls, kind,
                                note=int(n) if n is not None else None,
                                velocity=int(data.get("velocity", 0)),
                                control=int(cc) if cc is not None else None,
                                value=int(data.get("value", 0)), source="virtual")
                    if verbose:
                        print(f"\n[virtual LPD8] {kind} " + " ".join(
                            f"{k}={v}" for k, v in data.items() if k != "type"))
                self._send(200, b"{}", "application/json")
            except Exception as e:
                self._send(400, str(e).encode(), "text/plain")

    host = "0.0.0.0" if phone else "127.0.0.1"
    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"Virtual pad: {url}")
    if phone:
        print(f"On your phone (same Wi-Fi): http://{lan_ip()}:{port}/")
    return srv, url


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


# --------------------------------------------------------------------------
# Offline render (testing without a sound card)
# --------------------------------------------------------------------------

# (start beat, end beat, effect) - each effect held in turn.
# Release FX are pressed mid-beat on purpose so you can hear them wait.
RENDER_SCRIPT = [
    (4, 6, "ECHO"), (8, 10, "REVERB"), (12, 14, "ROLL"), (14, 16, "BASS KILL"),
    (16.4, 20, "ECHO OUT"), (20.3, 24, "BACKSPIN"), (24.6, 28, "VINYL STOP"),
    (28, 36, "BUILD"), (37, 42, "ECHO"), (37, 42, "REVERB"),
]
RENDER_PANIC_BEAT = 40          # PANIC while echo + reverb are held
RENDER_BEATS = 48


def render_test(path, block):
    """Renders the demo beat with a scripted run through every effect."""
    import wave
    c = Controls()
    eng = Engine(c, demo=True)
    spb = 60 / eng.bpm
    script = RENDER_SCRIPT
    total = int(RENDER_BEATS * spb * SR)
    out = []
    times = []
    done = 0
    while done < total:
        b = done / SR / spb
        for s, e, name in script:
            c.hold(name, s <= b < e)
        if b >= RENDER_PANIC_BEAT and not c.panic_at:
            c.panic()
        # filter sweep at the end
        c.knob(3, 0.5 if b < RENDER_BEATS - 8 else min(1.0, 0.5 + (b - RENDER_BEATS + 8) / 8))
        t0 = time.perf_counter()
        out.append(eng.process(np.zeros((block, 2), np.float32)))
        times.append(time.perf_counter() - t0)
        done += block
    audio = np.concatenate(out)
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    budget = block / SR
    print(f"Wrote {path}: {len(audio) / SR:.1f}s, peak {np.max(np.abs(audio)):.2f}, "
          f"NaN: {bool(np.isnan(audio).any())}")
    print(f"CPU per block: avg {1000 * np.mean(times):.2f} ms, max {1000 * np.max(times):.2f} ms "
          f"(budget {1000 * budget:.2f} ms, avg load {100 * np.mean(times) / budget:.0f}%)")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="fxbox: beat-synced DJ effects")
    ap.add_argument("--list", action="store_true", help="list audio devices")
    ap.add_argument("--monitor", action="store_true", help="print incoming MIDI")
    ap.add_argument("--in", dest="inp", type=int, help="input device number")
    ap.add_argument("--out", type=int, help="output device number")
    ap.add_argument("--demo", action="store_true", help="play a built-in beat instead of input")
    ap.add_argument("--virtual", action="store_true", help="open the on-screen pad")
    ap.add_argument("--phone", action="store_true", help="let a phone on your Wi-Fi use the pad")
    ap.add_argument("--port", type=int, default=8765, help="virtual pad port")
    ap.add_argument("--midi", default="LPD8", help="MIDI input name to look for")
    ap.add_argument("--bpm", type=float, default=DEFAULT_BPM, help="start BPM")
    ap.add_argument("--block", type=int, default=BLOCK, help="audio block size")
    ap.add_argument("--show-midi", action="store_true",
                    help="print every message the on-screen pad sends")
    ap.add_argument("--no-link", action="store_true", help="don't join Ableton Link")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--render", metavar="WAV", help="offline test render, no sound card")
    a = ap.parse_args()

    if a.render:
        render_test(a.render, a.block)
        return
    if a.monitor:
        midi_monitor()
        return

    import sounddevice as sd
    if a.list:
        print(sd.query_devices())
        print("\nTip: on Windows pick the 'Windows WASAPI' entries for the lowest delay.")
        return

    if a.inp is None and not a.demo:
        print("No input chosen. Use --demo to test with the built-in beat,")
        print("or --in N --out M with numbers from --list.")
        sys.exit(1)

    controls = Controls()
    link = None
    if not a.no_link:
        link = LinkClock(a.bpm)
        if link.ok:
            print("Link: on. Turn on LINK in Serato and fxbox follows its BPM.")
        else:
            print(f"Link: not available ({link.error}). Finding the beat from the music instead.")
            link = None

    eng = Engine(controls, bpm=a.bpm, link=link, demo=a.demo)
    if not a.demo:
        BeatDetector(eng).start()       # finds the beat itself when Link is off
    midi_ports = start_midi(controls, a.midi)

    if a.virtual or a.phone:
        _, url = start_web(eng, controls, a.port, a.phone, a.show_midi)
        if not a.no_browser:
            webbrowser.open(url)

    def callback(indata, outdata, frames, t, status):
        x = indata if indata is not None else np.zeros((frames, 2), np.float32)
        if x.shape[1] == 1:
            x = np.repeat(x, 2, axis=1)
        try:
            outdata[:] = eng.process(x[:, :2].astype(np.float32))[:, :outdata.shape[1]]
        except Exception:                       # never cut the music
            outdata[:] = np.clip(np.nan_to_num(x[:, :2]), -1, 1)[:, :outdata.shape[1]]

    def out_only(outdata, frames, t, status):
        callback(None, outdata, frames, t, status)

    extra = {}
    try:
        extra["extra_settings"] = sd.WasapiSettings(exclusive=False)
    except Exception:
        pass

    if a.demo and a.inp is None:
        stream = sd.OutputStream(samplerate=SR, blocksize=a.block, channels=2,
                                 device=a.out, dtype="float32", callback=out_only,
                                 latency="low")
    else:
        stream = sd.Stream(samplerate=SR, blocksize=a.block, channels=2,
                           device=(a.inp, a.out), dtype="float32", callback=callback,
                           latency="low")

    print("Pads:  " + "  ".join(f"{i + 1}={n}" for i, n in enumerate(ALL_PADS)))
    print("Knobs: " + "  ".join(f"{i + 1}={n}" for i, n in enumerate(KNOB_NAMES)))
    print("Ctrl+C to quit.\n")
    with stream:
        try:
            while True:
                s = eng.status()
                fx = ",".join(s["active"]) or "-"
                bar = "#" * int(s["level"] * 20)
                print(f"\r{s['mode']:4} {s['bpm']:6.1f} BPM  beat {int(s['beat']) % 4 + 1}  "
                      f"fx: {fx[:30]:30} cpu {100 * stream.cpu_load:3.0f}%  {bar:20}",
                      end="", flush=True)
                time.sleep(0.1)
        except KeyboardInterrupt:
            print("\nBye.")
    for p in midi_ports:
        p.close()


if __name__ == "__main__":
    main()
