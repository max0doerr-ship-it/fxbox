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
from scipy.signal import butter, lfilter, sosfilt

# --------------------------------------------------------------------------
# Settings you will probably want to change
# --------------------------------------------------------------------------

SR = 48000            # sample rate
BLOCK = 256           # audio block size (try 512 if it crackles)
DEFAULT_BPM = 124.0

# Set up for the original Akai LPD8 (MK1), program 1, in PAD mode:
# pads send notes 36..43 and knobs send CC 1..8. Check yours with --monitor.
PADS = [36, 37, 38, 39, 40, 41, 42, 43]
KNOBS = [1, 2, 3, 4, 5, 6, 7, 8]
# Also accepted: the LPD8 MK2's default knob CCs (70..77)
KNOBS_ALT = [70, 71, 72, 73, 74, 75, 76, 77]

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
KNOB_DEFAULTS = [0.5, 0.4, 0.45, 0.75, 0.5, 0.6, 0.45, 0.0]

# Musical values each stepped knob chooses between (in beats)
ECHO_TIMES = [1/4, 1/2, 3/4, 1.0]
ROLL_LENS = [1/16, 1/8, 1/4, 1/2, 1.0]
BUILD_LENS = [2, 4, 8, 16, 32]

# Beat-step pads: name -> length in beats
STEP_ECHO = {"ECHO 1/8": 1/8, "ECHO 1/4": 1/4, "ECHO 1/2": 1/2, "ECHO 1": 1.0}
STEP_ROLL = {"ROLL 1/16": 1/16, "ROLL 1/8": 1/8, "ROLL 1/4": 1/4,
             "ROLL 1/2": 1/2, "ROLL 1": 1.0}
# Release FX fire on the next beat and keep the track muted until you let go
RELEASE_FX = ["ECHO OUT", "BACKSPIN", "VINYL STOP"]
ECHO_OUT_TIME = 1/2      # beats between repeats
BACKSPIN_LEN = 1.0       # beats
VINYL_STOP_LEN = 2.0     # beats

# Isolator crossover points (Hz)
ISO_LOW, ISO_HIGH = 250.0, 2500.0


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
    def __init__(self):
        self.page = 0
        self.held = {}              # effect name -> press counter (latest = biggest)
        self.owners = {}            # (source, pad index) -> effect name
        self.counter = 0
        self.knobs = list(KNOB_DEFAULTS)
        self.events = []            # one-off events: "tap", "panic"
        self.lock = threading.Lock()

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
                name = PAGES[PAGE_ORDER[self.page]][i]
                self.owners[key] = name
                self.counter += 1
                self.held[name] = self.counter
                if name == "TAP":
                    self.events.append(("tap", time.monotonic()))
                if name == "PANIC":
                    self.events.append(("panic", time.monotonic()))
            else:
                name = self.owners.pop(key, None)
                if name and name not in self.owners.values():
                    self.held.pop(name, None)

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

    def knob(self, i, v):
        if 0 <= i < 8:
            self.knobs[i] = float(min(1.0, max(0.0, v)))

    def push(self, ev):
        with self.lock:
            self.events.append((ev, time.monotonic()))

    def pop_events(self):
        with self.lock:
            ev, self.events = self.events, []
        return ev

    def k(self, name):
        return self.knobs[KNOB_NAMES.index(name)]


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

class Delay:
    """Stereo ring buffer delay with feedback, safe for any block size."""

    def __init__(self, max_samples, channels=2):
        self.buf = np.zeros((max_samples, channels), dtype=np.float32)
        self.n = max_samples
        self.w = 0

    def clear(self):
        self.buf[:] = 0

    def _read(self, d, length):
        idx = (self.w - d + np.arange(length)) % self.n
        return self.buf[idx]

    def _write(self, x):
        idx = (self.w + np.arange(len(x))) % self.n
        self.buf[idx] = x
        self.w = (self.w + len(x)) % self.n

    def process(self, x, d, fb):
        """y = x delayed by d samples; buffer gets x + fb*y (feedback)."""
        d = int(max(1, min(self.n - 1, d)))
        out = np.empty_like(x)
        i = 0
        while i < len(x):
            m = min(d, len(x) - i)
            y = self._read(d, m)
            out[i:i + m] = y
            self._write(x[i:i + m] + fb * y)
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
        self.mode = "TAP"
        self.demo = DemoBeat(sr) if demo else None
        self.taps = []

        self.echo = Delay(int(sr * 4.5))
        self.eout = Delay(int(sr * 4.5))   # always records, plays on ECHO OUT
        self.verb = Reverb(sr)
        self.lpf = Biquad("lowpass", sr)
        self.hpf = Biquad("highpass", sr)
        self.noise_hp = Biquad("highpass", sr)
        self.iso = Isolator(sr)
        self.rng = np.random.default_rng(7)

        self.hn = int(sr * self.HIST_SECONDS)
        self.hist = np.zeros((self.hn, 2), dtype=np.float32)
        self.abs = 0                 # samples processed so far

        # smoothed values
        self.echo_send = 0.0
        self.verb_send = 0.0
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
        self.rel = None              # release FX state
        self.prev = {}
        self.level = 0.0
        self.active = []

    # ---- tempo -----------------------------------------------------------
    def _tempo(self, n):
        spb = 60.0 / self.bpm
        self.beat += n / self.sr / spb
        if self.link and self.link.ok and self.link.peers() > 0:
            tb = self.link.tempo_beat()
            if tb:
                self.mode = "LINK"
                self.bpm = tb[0]
                err = tb[1] - self.beat
                if abs(err) > 0.5:
                    self.beat = tb[1]           # big jump: snap
                else:
                    self.beat += err * 0.1      # small drift: ease in
                return
        self.mode = "TAP"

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
        for ev, when in c.pop_events():
            if ev == "tap":
                self._tap(when)
            elif ev == "panic":
                self.echo.clear()
                self.verb.clear()
                self.eout_gain = 0.0
                self.echo_send = self.verb_send = 0.0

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

        # ---- ROLL (beat-step): repeats a slice that starts on the beat grid --
        rname = self._latest(held, list(STEP_ROLL) + ["ROLL"])
        if rname:
            L = STEP_ROLL.get(rname) or pick(ROLL_LENS, c.k("ROLL LEN"))
            if self.roll is None or self.roll[0] != L:
                start_beat = math.floor(beat0 / L) * L
                start = self.abs - int(round((beat0 - start_beat) * spbs))
                self.roll = (L, start)
            Ls = max(64, int(round(L * spbs)))
            start = self.roll[1]
            k = (abs_pos - start) % Ls
            fade = np.minimum(1.0, np.minimum(k, Ls - k) / 48.0)[:, None].astype(np.float32)
            sig = self.hist[(start + k) % self.hn] * fade
        else:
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

        # echo out: the eout line always records the last half beat, so when it
        # fires the echoes start straight away
        eo_d = ECHO_OUT_TIME * spbs
        if firing and self.rel["kind"] == "ECHO OUT":
            if f > 0:
                self.eout.process(sig[:f], eo_d, 0.0)
            tail = self.eout.process(np.zeros((n - f, 2), np.float32), eo_d, 0.62)
            eout = np.zeros_like(sig)
            eout[f:] = tail
            self.eout_gain = 1.0
            mute = np.ones((n, 1), np.float32)
            mute[f:] = 0.0
            sig = sig * mute
        else:
            self.eout.process(sig, eo_d, 0.0)
            eout = None
            if self.eout_gain > 0:          # pad released: fade the tail fast
                self.eout_gain = 0.0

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

        # ---- BUILD: rising filter + noise riser ------------------------------
        build = 0.0
        if H("BUILD"):
            if "BUILD" in pressed or self.build_start is None:
                self.build_start = self.beat
            blen = pick(BUILD_LENS, c.k("BUILD LEN"))
            build = min(1.0, (self.beat - self.build_start) / blen)
        else:
            self.build_start = None

        # ---- FILTER knob and build-up sweep --------------------------------
        fv = c.k("FILTER")
        lp_target, hp_target = 20000.0, 10.0
        if fv < 0.47:
            lp_target = 20000.0 * (150 / 20000) ** ((0.47 - fv) / 0.47)
        elif fv > 0.53:
            hp_target = 10.0 * (6000 / 10.0) ** ((fv - 0.53) / 0.47)
        if build > 0:
            hp_target = max(hp_target, 30.0 * (2500 / 30.0) ** build)
        self.lp_fc = math.exp(smooth(math.log(self.lp_fc), math.log(lp_target), 0.25))
        self.hp_fc = math.exp(smooth(math.log(self.hp_fc), math.log(hp_target), 0.25))
        sig = self.lpf.process(sig, self.lp_fc)
        sig = self.hpf.process(sig, self.hp_fc).astype(np.float32)

        # ---- ISOLATOR kills -------------------------------------------------
        sig = self.iso.process(sig, (H("KILL LOW") or H("BASS KILL"), H("KILL MID"), H("KILL HIGH")))

        # ---- CRUSH: fewer bits and a lower sample rate -----------------------
        cr_target = 1.0 if (H("CRUSH") or c.k("CRUSH") > 0.03) else 0.0
        if cr_target or self.crush_mix:
            a = max(0.05, c.k("CRUSH"))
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
            sig = sig + nz * (0.35 * build ** 2)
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
        e_ramp = ramp(self.echo_send, e_target, n)
        v_ramp = ramp(self.verb_send, v_target, n)
        self.echo_send, self.verb_send = e_target, v_target

        fb = 0.15 + 0.75 * c.k("FEEDBACK")
        e_out = self.echo.process(sig * e_ramp, self.echo_time * spbs, fb)
        v_out = self.verb.process(sig * v_ramp, c.k("VERB SIZE")).astype(np.float32)

        wet_target = c.k("FX LEVEL")
        w = ramp(self.wet, wet_target, n) * 1.2
        self.wet = wet_target
        # MUTE pad: track drops out, echo and reverb tails keep going
        d_target = 0.0 if H("MUTE") else 1.0
        dry = ramp(self.dry, d_target, n)
        self.dry = d_target
        # when echo/reverb is held, the dry signal dips so the effect is heard
        dry_gain = dry * (1.0 - 0.5 * np.maximum(e_ramp, v_ramp) * w)
        out = sig * dry_gain + (e_out + v_out) * w
        if eout is not None:
            out = out + eout * 0.9

        # ---- safety limiter ----------------------------------------------------
        out = np.tanh(out * 1.1) / 1.1
        out = np.nan_to_num(out).astype(np.float32)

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
        }

    def knob_labels(self):
        k = self.c.k
        fv = k("FILTER")
        if fv < 0.47:
            ftxt = f"LP {int(self.lp_fc)} Hz"
        elif fv > 0.53:
            ftxt = f"HP {int(self.hp_fc)} Hz"
        else:
            ftxt = "OFF"
        a = k("CRUSH")
        return [
            ftxt,
            fmt_beats(pick(ECHO_TIMES, k("ECHO TIME"))),
            f"{int(100 * k('FEEDBACK'))}%",
            f"{int(100 * k('FX LEVEL'))}%",
            fmt_beats(pick(ROLL_LENS, k("ROLL LEN"))),
            f"{int(100 * k('VERB SIZE'))}%",
            fmt_beats(pick(BUILD_LENS, k("BUILD LEN"))),
            "OFF" if a <= 0.03 else f"{round(12 - 9 * a)}-bit",
        ]



# --------------------------------------------------------------------------
# MIDI (real LPD8)
# --------------------------------------------------------------------------

def handle_midi(controls, kind, note=None, velocity=0, control=None, value=0,
                source="lpd8"):
    """The one place LPD8 messages are turned into effects. The real LPD8 and
    the on-screen pad both come through here with the same notes and CCs."""
    if kind in ("note_on", "note_off") and note in PADS:
        on = kind == "note_on" and velocity > 0
        controls.pad(PADS.index(note), on, source=source)
    elif kind == "control_change":
        if control in KNOBS:
            controls.knob(KNOBS.index(control), value / 127)
        elif control in KNOBS_ALT:
            controls.knob(KNOBS_ALT.index(control), value / 127)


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
    (28, 36, "BUILD"),
]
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
            print(f"Link: not available ({link.error}). Using tap tempo (pad 7).")
            link = None

    eng = Engine(controls, bpm=a.bpm, link=link, demo=a.demo)
    midi_ports = start_midi(controls, a.midi)

    if a.virtual or a.phone:
        _, url = start_web(eng, controls, a.port, a.phone, a.show_midi)
        if not a.no_browser:
            webbrowser.open(url)

    def callback(indata, outdata, frames, t, status):
        x = indata if indata is not None else np.zeros((frames, 2), np.float32)
        if x.shape[1] == 1:
            x = np.repeat(x, 2, axis=1)
        outdata[:] = eng.process(x[:, :2].astype(np.float32))[:, :outdata.shape[1]]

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
