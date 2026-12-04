#!/usr/bin/env python3
"""
fxbox hub: one page to run fxbox.

Double-click "fxbox hub.bat" (or run `python hub.py`). The hub opens in your
browser at http://127.0.0.1:8765/ and keeps running in the background, so
Serato can stay in focus. From the hub you can:

  - start and stop the effects
  - Serato mode (default): the LPD8 drives Serato's own effects over MIDI,
    through a loopMIDI virtual cable. No audio interface needed.
  - Built-in sound mode: the demo beat or an audio interface
  - see BPM, Link, LPD8 connection, CPU and what the pads are sending
  - open the virtual LPD8 and read the changelog

Your choices are saved in settings.json next to this file.
The LPD8 is picked up automatically, even if you plug it in later.
"""

import collections
import json
import logging
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(HERE, "settings.json")
LOG_PATH = os.path.join(HERE, "fxbox.log")
PORT = 8765
VERSION = "4.6"

# Logging comes first, so even a missing package ends up in fxbox.log.
logging.basicConfig(filename=LOG_PATH, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("hub")


def popup(msg):
    """A Windows message box, so errors show even without a console window."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, msg, "fxbox", 0x30)
    except Exception:
        pass


# module name -> pip package name. aalink (Link) is optional: without it
# fxbox uses its own tempo.
NEEDED = {"numpy": "numpy", "scipy": "scipy", "sounddevice": "sounddevice",
          "mido": "mido", "rtmidi": "python-rtmidi"}


def missing_packages():
    import importlib.util
    return [pip for mod, pip in NEEDED.items() if importlib.util.find_spec(mod) is None]


def install_requirements(why):
    """Install requirements.txt once, with a popup saying what's going on."""
    log.warning("missing Python package(s): %s - installing requirements.txt", why)
    popup(f"fxbox needs the Python package {why}, which isn't installed.\n\n"
          "Click OK to install it now. This can take a minute; the hub opens "
          "by itself when it's done.")
    import subprocess
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-r",
                        os.path.join(HERE, "requirements.txt")],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    log.info("pip install finished (exit %s):\n%s", r.returncode,
             r.stdout.decode(errors="replace")[-3000:])
    return r.returncode == 0


def import_engine():
    """Import numpy and fxbox, installing missing packages once if needed."""
    miss = missing_packages()
    if miss:
        install_requirements(", ".join(miss))
        still = missing_packages()
        if still:
            log.error("still missing after install: %s", ", ".join(still))
            popup(f"fxbox couldn't install: {', '.join(still)}.\n\n"
                  "The hub will still open, but the parts that need it won't work "
                  "(the status line at the top says which). Double-click install.bat "
                  "to see why. Details are in fxbox.log.")
    try:
        import numpy
        import fxbox
        return numpy, fxbox
    except ImportError as e:
        if miss:        # already tried installing: give up with a clear message
            raise
        install_requirements(getattr(e, "name", None) or str(e))
        import numpy
        import fxbox
        return numpy, fxbox


np = fx = se = None      # loaded in main(), after the window is already showing


def load_engine():
    global np, fx, se
    try:
        np, fx = import_engine()
        import serato as se
    except ImportError as e:
        log.error("can't start, package missing: %s", traceback.format_exc())
        popup(f"fxbox can't start: the Python package {getattr(e, 'name', None) or e} "
              "is missing and couldn't be installed.\n\nDouble-click install.bat to see "
              "why, then start fxbox again. Details are in fxbox.log.")
        sys.exit(1)

DEFAULTS = {
    "engine": "serato",      # "serato" = drive Serato's FX over MIDI, "audio" = built-in sound
    "serato_port": "",
    "layout": "fx",          # Serato mode pads: "fx" = effect pads, "stems" = deck stems       # MIDI output to Serato; empty = find loopMIDI by itself
    "source": "demo",        # "demo" = built-in beat, "input" = audio interface
    "input": "",             # device key "name | host api"
    "output": "",
    "block": 256,
    "link": True,
    "midi_name": "LPD8",
    "autostart": False,      # start the effects as soon as the hub opens
    "sync_nudge": 0,         # ms: + moves the effects later, - earlier
    "tempo": "auto",         # "auto": Serato Link, else find the beat in the music
    "manual_bpm": 124.0,     # used when tempo is "manual" (tap or type)
    "serato_mapped": False,  # the one-time Serato mapping has been done
    "lights_done": False,    # the LPD8's pad-light programs have been written once
    "vertical": False,       # LPD8 turned with the pads at the top
    "stem_light": "",        # Serato's stem button light: "in" = lit while playing, "out" = lit while out, "" = not learned yet
}


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH) as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    except Exception as e:
        log.warning("settings.json unreadable, using defaults: %s", e)
    return s


def save_settings(s):
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


# --------------------------------------------------------------------------
# Audio devices
# --------------------------------------------------------------------------

def get_sd():
    try:
        import sounddevice as sd
        return sd, None
    except Exception as e:
        return None, str(e)


def list_devices():
    """All audio devices, with a stable key (name | host api)."""
    sd, err = get_sd()
    if sd is None:
        return [], err
    try:
        apis = sd.query_hostapis()
        out = []
        for i, d in enumerate(sd.query_devices()):
            api = apis[d["hostapi"]]["name"]
            out.append({
                "index": i,
                "key": f"{d['name']} | {api}",
                "name": d["name"],
                "api": api,
                "inputs": d["max_input_channels"],
                "outputs": d["max_output_channels"],
                "rate": d["default_samplerate"],
            })
        return out, None
    except Exception as e:
        return [], str(e)


def refresh_audio_devices():
    """Make PortAudio look for devices again (needed after a re-plug)."""
    sd, _ = get_sd()
    if sd is None:
        return
    try:
        sd._terminate()
        sd._initialize()
    except Exception as e:
        log.info("audio device refresh failed: %s", e)


def default_output_name(sd):
    try:
        return sd.query_devices(kind="output")["name"]
    except Exception:
        return "the Windows default output"


def fallback_outputs(sd):
    """Other outputs to try when the default one is busy: the laptop's own
    speakers / headphones first, never the GRV6 (Serato has it)."""
    devs, _ = list_devices()
    default = default_output_name(sd)
    picks = [d for d in devs if d["outputs"] > 0 and d["name"] != default
             and "grv" not in d["name"].lower() and "ddj" not in d["name"].lower()
             and "mapper" not in d["name"].lower() and "primary sound" not in d["name"].lower()
             and d["api"] in ("Windows WASAPI", "MME", "Windows DirectSound")]
    picks.sort(key=lambda d: (default_api_rank(d["api"]),
                              0 if any(w in d["name"].lower() for w in ("speaker", "headphone")) else 1))
    return picks[:4]


def plain_audio_error(e, out, inp, sd):
    """Turn a PortAudio error into one plain sentence with the fix."""
    text = str(e)
    busy = "-9985" in text or "unavailable" in text.lower() or "-9996" in text
    if busy:
        name = (out or {}).get("name") or (inp or {}).get("name") or default_output_name(sd)
        if "grv" in name.lower() or "ddj" in name.lower():
            return (f"{name} is busy: Serato uses the GRV6's sound card while it's open. "
                    "In Audio setup, pick another output (like Speakers), or start fxbox "
                    "before Serato")
        return (f"{name} is busy: another app is using it. Close that app or pick another "
                "device in Audio setup")
    if "-9997" in text or "sample rate" in text.lower():
        return ("The audio device doesn't accept fxbox's sample rate. In Windows sound "
                "settings set it to 48000 Hz, or pick another device")
    return f"Couldn't start audio: {text}"


def default_api_rank(api):
    """Prefer the lowest-delay Windows audio system."""
    order = ["Windows WASAPI", "ASIO", "Windows WDM-KS", "Core Audio", "ALSA",
             "MME", "Windows DirectSound"]
    return order.index(api) if api in order else len(order)


def find_device(key, kind):
    devs, _ = list_devices()
    ch = "inputs" if kind == "input" else "outputs"
    for d in devs:
        if d["key"] == key and d[ch] > 0:
            return d
    return None


# --------------------------------------------------------------------------
# MIDI: finds the LPD8 and reconnects when it's plugged in later
# --------------------------------------------------------------------------

class Midi:
    def __init__(self, hub):
        self.hub = hub
        self.ports = {}          # name -> open port
        self.available = []
        self.error = None
        self.log = collections.deque(maxlen=40)
        self.stop = threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def record(self, source, kind, **kw):
        if kind == "note_on" and kw.get("velocity", 0) == 0:
            kind = "note_off"
        if kind == "control_change":
            txt = f"CC {kw.get('control')} = {kw.get('value')}"
        elif kind == "program_change":
            txt = f"PROG CHANGE {kw.get('program')}"
        elif kind in ("note_on", "note_off"):
            txt = f"{'NOTE ON ' if kind == 'note_on' else 'NOTE OFF'} {kw.get('note')}"
            if kind == "note_on":
                txt += f"  vel {kw.get('velocity')}"
        else:
            txt = kind
        self.log.appendleft({"t": time.time(), "src": source, "msg": txt})

    def message(self, source, kind, note=None, velocity=0, control=None, value=0,
                program=None):
        self.record(source, kind, note=note, velocity=velocity, control=control, value=value,
                    program=program)
        # the LPD8's NOTE / CC buttons pick the layout in Serato mode
        # (NOTE = effects, CC = stems; PROG CHNG does nothing)
        mode = fx.pad_mode(kind, note=note, control=control, program=program)
        lay = {"note": "fx", "cc": "stems", "lit": "stems"}.get(mode)
        if lay and self.hub.serato_mode and not (self.hub.setup and self.hub.setup.active):
            self.hub.set_layout(lay)
        setup = self.hub.setup
        if setup is not None and setup.active and \
                fx.pad_mode(kind, note=note, control=control, program=program):
            # mapping Serato: pad 1 sends, pad 2 next, pad 3 back (any pad mode)
            i = fx.pad_hit(kind, note=note, velocity=velocity, control=control,
                           value=value, program=program)
            if i is not None:
                self.hub.setup_pad(i)
            return
        fx.handle_midi(self.hub.controls, kind, note=note, velocity=velocity,
                       control=control, value=value, source=source, program=program)
        brain = self.hub.brain
        if brain is not None:
            brain.poke()                 # act on it now, not at the next tick

    def _callback(self, msg):
        self.message("LPD8", msg.type, note=getattr(msg, "note", None),
                     velocity=getattr(msg, "velocity", 0),
                     control=getattr(msg, "control", None),
                     value=getattr(msg, "value", 0),
                     program=getattr(msg, "program", None))

    def scan(self):
        try:
            import mido
        except ImportError:
            self.error = "MIDI library missing. Run install.bat."
            return
        try:
            names = mido.get_input_names()
            self.error = None
        except Exception as e:
            self.error = f"Can't read MIDI devices: {e}"
            return
        self.available = names
        want = self.hub.settings["midi_name"].lower()
        # close ports that disappeared (unplugged)
        for n in list(self.ports):
            if n not in names:
                try:
                    self.ports.pop(n).close()
                except Exception:
                    pass
                log.info("MIDI disconnected: %s", n)
        for n in names:
            if want in n.lower() and n not in self.ports:
                try:
                    self.ports[n] = mido.open_input(n, callback=self._callback)
                    log.info("MIDI connected: %s", n)
                except Exception as e:
                    self.error = f"Couldn't open {n}: {e}"

    def _watch(self):
        while not self.stop.is_set():
            self.scan()
            self.stop.wait(2.0)


# --------------------------------------------------------------------------
# The hub: owns the audio stream, engine, Link and MIDI
# --------------------------------------------------------------------------

class Hub:
    def __init__(self):
        self.settings = load_settings()
        fx.VERTICAL = bool(self.settings.get("vertical"))
        self.controls = self._new_controls()
        self.link = None
        self.brain = None            # Serato mode: pads -> MIDI to Serato
        self.serato_out = None       # the open MIDI output to Serato
        self.setup = None
        self.serato_seen = None      # loopMIDI port found by the watchdog (for the hub)
        self.cable_driver = False    # loopMIDI's driver is installed (fxbox makes its own port)
        self.cable_installing = False
        self.cable_msg = None
        self.engine = None
        self.stream = None
        self.running = False
        self.want_running = False    # the person pressed Start (and not Stop)
        self.error = None
        self.info = ""
        self.xruns = 0
        self.audio_errors = 0
        self.update_available = None     # commit message of a newer version on GitHub
        self.update_failed = read_update_note()
        self.upd = None                  # Update button progress, for the hub page
        self.started_at = None
        self.sync_ms = 0
        self.detector = None
        self.notice = None
        self.lock = threading.RLock()
        self._start_link()
        self.setup = se.Setup(self._setup_send)
        self.midi = Midi(self)
        self.reconnecting = False
        threading.Thread(target=self._watchdog, daemon=True).start()

    def _watchdog(self):
        """If the audio drops out (interface unplugged, Windows audio reset),
        keep trying to start it again, about once a second."""
        while True:
            time.sleep(1.0)
            try:
                if self.serato_mode:
                    port, names, _ = self.find_serato_port()
                    import midicable
                    self.cable_driver = midicable.available()
                    self.serato_seen = port or ("fxbox" if self.cable_driver else None)
                    out = self.serato_out
                    if getattr(out, "virtual", False):
                        self.serato_seen = out.name
                    elif out is not None and getattr(out, "name", None) not in names:
                        # loopMIDI was closed: let go of the port, reconnect later
                        log.error("Serato MIDI port went away: %s", getattr(out, "name", "?"))
                        with self.lock:
                            self._close()
                            self.running = False
                with self.lock:
                    dead = self.want_running and not self._alive()
                    if not dead:
                        if self.reconnecting:
                            log.info("audio reconnected")
                        self.reconnecting = False
                        continue
                    if not self.reconnecting:
                        log.error("%s dropped out, reconnecting",
                                  "Serato MIDI" if self.serato_mode else "audio")
                    self.reconnecting = True
                    if not self.serato_mode:
                        refresh_audio_devices()
                    self.start()
            except Exception:
                log.error("watchdog: %s", traceback.format_exc())

    @property
    def serato_mode(self):
        return self.settings.get("engine") == "serato"

    def _new_controls(self):
        if self.settings.get("engine") == "serato":
            pads = se.STEM_PADS if self.settings.get("layout", "fx") != "fx" else se.PADS
            return fx.Controls(pads, se.KNOB_NAMES, se.KNOB_DEFAULTS)
        return fx.Controls()

    def layout(self):
        """Pad and knob names for the page: Serato mode or built-in sound."""
        if self.serato_mode:
            return {"engine": "serato", "layout": self.settings.get("layout", "fx"),
                    "pads": self.controls.pad_names, "knobs": se.KNOB_NAMES,
                    "defaults": se.KNOB_DEFAULTS, "release": [],
                    "padHelp": se.PAD_HELP, "knobHelp": se.KNOB_HELP}
        return {"engine": "audio", "pads": fx.ALL_PADS, "knobs": fx.KNOB_NAMES,
                "defaults": fx.KNOB_DEFAULTS, "release": fx.RELEASE_FX}

    def _alive(self):
        if self.serato_mode:
            return self.brain is not None and self.serato_out is not None \
                and not self.brain.stop.is_set()
        return self.stream is not None and self.stream.active

    # ---- Serato mode --------------------------------------------------------------
    def serato_ports(self):
        try:
            import mido
            return mido.get_output_names(), None
        except Exception as e:
            return [], str(e)

    def find_serato_port(self):
        names, err = self.serato_ports()
        want = (self.settings.get("serato_port") or "").lower()
        for n in names:
            if want and want in n.lower():
                return n, names, err
        if not want:
            for w in se.PORT_NAMES:
                for n in names:
                    if w in n.lower():
                        return n, names, err
        return None, names, err

    def _send(self, m):
        """Send one message to Serato. A failure closes the port, and the
        watchdog opens it again when it's back."""
        out = self.serato_out
        if out is None:
            return
        t, ch, num, val = m
        try:
            if hasattr(out, "send_raw"):
                out.send_raw(m)
                return
            import mido
            if t == "control_change":
                out.send(mido.Message(t, channel=ch, control=num, value=val))
            else:
                out.send(mido.Message(t, channel=ch, note=num, velocity=val))
        except Exception as e:
            log.error("MIDI to Serato failed: %s", e)
            self.serato_out = None
            if self.brain is not None:
                self.brain.stop.set()
            try:
                out.close()
            except Exception:
                pass

    def _open_out(self):
        """The cable to Serato: fxbox's own "fxbox" port (loopMIDI's driver),
        else a loopMIDI port or Windows' built-in loopback. Sets self.error
        in plain words if there's none."""
        if self.serato_out is not None:
            return True
        import midicable
        kept = getattr(self, "kept_cable", None)
        if kept is not None and kept.port:
            self.serato_out, self.kept_cable = kept, None
            self.info = "LPD8 → fxbox → \"fxbox\" MIDI port → Serato"
            return True
        if midicable.available():
            try:
                self.serato_out = midicable.Cable(on_receive=self._from_serato)
                self.info = "LPD8 → fxbox → \"fxbox\" MIDI port → Serato"
                return True
            except Exception as e:
                if str(e) != getattr(self, "_cable_fail", None):     # don't flood the log
                    log.error("own MIDI port failed: %s", e)
                self._cable_fail = str(e)
        port, names, err = self.find_serato_port()
        if err:
            self.error = f"Can't read MIDI devices: {err}. Run install.bat."
            return False
        if port is None:
            self.error = ("No MIDI cable to Serato yet. Press Install MIDI cable in Serato "
                          "setup (one time, Windows asks for permission).")
            return False
        import mido
        try:
            self.serato_out = mido.open_output(port)
        except Exception as e:
            self.error = f"Couldn't open {port}: {e}"
            return False
        self.info = f"LPD8 → fxbox → {port} → Serato"
        return True

    def release_cable(self):
        """fxbox is closing: now the "fxbox" port really goes away."""
        for c in (getattr(self, "kept_cable", None), self.serato_out):
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        self.kept_cable = None

    def run_update(self, shutdown, resume=False):
        """The Update button: download, check, restart, in the background so
        the page can show each step."""
        def progress(step, text, frac=None):
            self.upd = {"step": step, "text": text, "frac": frac, "from": VERSION}

        def run():
            try:
                msg, restart = do_update(progress)
            except Exception as e:
                log.error("update: %s", traceback.format_exc())
                msg, restart = f"Couldn't update: {e}", False
            if restart:
                self.update_available = None
                progress("restart", "Restarting fxbox on the new version")
                shutdown(True)
            else:
                if resume:
                    self.start()         # no new version: carry on where it was
                self.upd = {"step": "error" if msg.startswith("Couldn't") else "uptodate",
                            "text": msg, "frac": None, "from": VERSION}
        progress("download", "Getting ready")
        threading.Thread(target=run, daemon=True, name="update").start()

    def _from_serato(self, data):
        """Serato lit or unlit a mapped button on fxbox's port."""
        self.heard_count = getattr(self, "heard_count", 0) + 1
        if self.heard_count <= 60:         # for fixing things: what Serato sends back
            log.info("from Serato: %s", " ".join(f"{b:02X}" for b in data))
        hit = se.heard_from_serato(data)
        b = self.brain
        if hit and b is not None:
            b.heard(*hit)

    def _learned_light(self, lit_means_out):
        self.settings["stem_light"] = "out" if lit_means_out else "in"
        log.info("Serato's stem lights: lit = stem %s", self.settings["stem_light"])
        try:
            save_settings(self.settings)
        except Exception as e:
            log.warning("couldn't save settings: %s", e)

    def say(self, level, text, seconds=30):
        """A one-off message in the status area (clears itself)."""
        self.cable_msg = {"level": level, "text": text, "until": time.time() + seconds}

    def install_cable(self):
        if self.cable_installing:
            return
        self.cable_installing = True
        self.cable_msg = None

        def run():
            import midicable
            try:
                ok, msg = midicable.install_loopmidi()
            except Exception as e:
                ok, msg = False, f"Couldn't install the MIDI cable: {e}"
            log.info("install MIDI cable: %s", msg)
            self.say("ok" if ok else "error", msg.split("\n")[0])
            self.cable_installing = False
            if ok and self.want_running:
                self.start()
        threading.Thread(target=run, daemon=True).start()

    def _setup_send(self, m):
        if self.serato_out is None and not self._open_out():
            return
        self._send(m)
        self.midi.log.appendleft({"t": time.time(), "src": "SERATO",
                                  "msg": "mapping: " + se.describe(m)})

    def set_layout(self, layout):
        """Switch the pads live (the LPD8's mode buttons). Stems switched off
        stay off, held effects are let go."""
        if self.settings.get("layout") == layout:
            return
        with self.lock:
            self.settings["layout"] = layout
            c = self.controls
            with c.lock:
                c.pad_names = list(se.STEM_PADS if layout != "fx" else se.PADS)
                c.owners.clear()
                c.held.clear()
            if self.brain is not None:
                self.brain.layout = layout
            log.info("pads switched to %s", layout)
        try:
            save_settings(self.settings)
        except Exception as e:
            log.warning("couldn't save settings: %s", e)

    def setup_pad(self, i):
        with self.lock:
            self.setup.pad(i)

    def setup_action(self, data):
        a = data.get("action")
        with self.lock:
            if a == "start":
                self.setup.start(int(data.get("deck", 1)) - 1)
            elif a == "send":
                self.setup.fire()
            elif a == "next":
                self.setup.pad(1)
            elif a == "back":
                self.setup.move(-1)
            elif a == "stop":
                self.setup.stop()

    def _start_serato(self):
        if not self._open_out():
            return False
        clock = se.Clock(self.link, self.settings.get("manual_bpm", fx.DEFAULT_BPM))
        self.brain = se.Brain(self.controls, self._send, clock,
                              layout=self.settings.get("layout", "fx"))
        light = self.settings.get("stem_light", "")
        self.brain.lit_means_out = {"out": True, "in": False}.get(light)
        self.brain.on_learn = self._learned_light
        self._apply_sync()
        self.brain.run()
        self.running = True
        self.started_at = time.time()
        self.notice = None
        log.info("started: %s", self.info)
        return True

    def _start_link(self):
        if self.settings["link"] and self.link is None:
            lk = fx.LinkClock(fx.DEFAULT_BPM)
            self.link = lk if lk.ok else None
            if not lk.ok:
                log.warning("Link unavailable: %s", lk.error)

    # ---- start / stop -------------------------------------------------------
    def start(self):
        with self.lock:
            self.want_running = True
            self._stop()
            self.error = None
            if self.settings["link"]:
                self._start_link()
            if self.serato_mode:
                return self._start_serato()
            sd, err = get_sd()
            if sd is None:
                self.error = f"Audio library missing ({err}). Run install.bat."
                return False
            s = self.settings
            demo = s["source"] == "demo"
            out = find_device(s["output"], "output") if s["output"] else None
            inp = None
            if not demo:
                inp = find_device(s["input"], "input") if s["input"] else None
                if inp is None and s["input"]:
                    self.error = (f"Audio device missing: {s['input'].split(' | ')[0]} "
                                  "– plug it in or pick another input")
                    return False
                if inp is None:
                    self.error = "Pick your audio interface as the input first."
                    return False
            if s["output"] and out is None:
                self.error = (f"Audio device missing: {s['output'].split(' | ')[0]} "
                              "– pick another output")
                return False
            if s["link"]:
                self._start_link()

            # Which outputs to try. A chosen output is used as is. With "Windows
            # default", fxbox falls back to another output if the default one is
            # busy: Serato keeps the GRV6's sound card to itself while it runs.
            outs = [out] if out else [None] + fallback_outputs(sd)
            last = None
            for o in outs:
                # 48 kHz first, then the device's own rate (Windows shared mode
                # only accepts the rate set in Windows sound settings)
                rates = [fx.SR]
                for d in (o, inp):
                    if d and int(d["rate"]) not in rates:
                        rates.append(int(d["rate"]))
                if o is None:
                    try:
                        r = int(sd.query_devices(kind="output")["default_samplerate"])
                        if r not in rates:
                            rates.append(r)
                    except Exception:
                        pass
                for sr in rates:
                    try:
                        self._open(sd, sr, demo, inp, o, int(s["block"]))
                        self.running = True
                        self.started_at = time.time()
                        where = "demo beat" if demo else inp["name"]
                        oname = o["name"] if o else default_output_name(sd)
                        self.info = f"{where} → {oname} @ {sr} Hz"
                        self.notice = None
                        if o is not None and out is None:
                            busy = default_output_name(sd)
                            self.notice = (f"{busy} is busy (Serato uses it while it's open), so "
                                           f"fxbox is playing through {o['name']} instead. "
                                           "Pick a different output in Audio setup if you like.")
                        log.info("started: %s", self.info)
                        return True
                    except Exception as e:
                        last = e
                        self._close()
            self.error = plain_audio_error(last, out, inp, sd)
            if str(last) != getattr(self, "_last_fail", None):   # don't flood the log
                log.error("start failed: %s", last)
            self._last_fail = str(last)
            return False

    def _open(self, sd, sr, demo, inp, out, block):
        eng = fx.Engine(self.controls, sr=sr, bpm=fx.DEFAULT_BPM,
                        link=self.link, demo=demo)
        self.xruns = 0
        self.audio_errors = 0
        hub = self

        def run(x, outdata, status):
            if status:
                hub.xruns += 1
            try:
                if x.shape[1] == 1:
                    x = np.repeat(x, 2, axis=1)
                y = eng.process(x[:, :2].astype(np.float32))
                outdata[:] = y[:, :outdata.shape[1]]
            except Exception:
                # never cut the music: if an effect fails, the mix goes
                # straight through untouched
                try:
                    dry = np.clip(np.nan_to_num(x[:, :2]), -1, 1)
                    outdata[:] = dry[:, :outdata.shape[1]]
                except Exception:
                    outdata[:] = 0
                hub.audio_errors += 1
                if hub.audio_errors == 1:      # log once, not hundreds of times a second
                    log.error("audio error: %s", traceback.format_exc())

        extra = {}
        try:
            wasapi = sd.WasapiSettings(exclusive=False)
        except Exception:
            wasapi = None

        if demo:
            def cb(outdata, frames, t, status):
                run(np.zeros((frames, 2), np.float32), outdata, status)
            if wasapi and out and out["api"] == "Windows WASAPI":
                extra["extra_settings"] = wasapi
            stream = sd.OutputStream(samplerate=sr, blocksize=block, channels=2,
                                     device=out["index"] if out else None,
                                     dtype="float32", callback=cb, latency="low", **extra)
        else:
            def cb(indata, outdata, frames, t, status):
                run(indata, outdata, status)
            in_ch = min(2, inp["inputs"])
            stream = sd.Stream(samplerate=sr, blocksize=block,
                               channels=(in_ch, 2),
                               device=(inp["index"], out["index"] if out else None),
                               dtype="float32", callback=cb, latency="low")
        stream.start()
        self.engine = eng
        self.stream = stream
        self._apply_sync()
        # no Link? find the beat by listening to the music coming in
        self.detector = fx.BeatDetector(eng).start() if not demo else None

    def _apply_sync(self):
        if self.serato_mode:
            if self.brain is not None:
                ck = self.brain.clock
                ck.link = self.link
                ck.nudge = self.settings.get("sync_nudge", 0) / 1000.0
                ck.pref = self.settings.get("tempo", "auto")
                ck.set_manual(self.settings.get("manual_bpm", fx.DEFAULT_BPM))
            return
        self._apply_audio_sync()

    def _apply_audio_sync(self):
        """Line Link's beat up with the music you hear. Serato's beat is right
        at its own output. Its audio reaches us through the interface input
        (so it's older than Link's 'now' by the input delay), while the demo
        beat we make ourselves comes out after the output delay."""
        st, eng = self.stream, self.engine
        if st is None or eng is None:
            return
        try:
            lat = st.latency
            if isinstance(lat, (tuple, list)):
                lat_in, lat_out = float(lat[0]), float(lat[1])
            else:
                lat_in, lat_out = 0.0, float(lat)
        except Exception:
            lat_in = lat_out = 0.0
        off = lat_out if self.settings["source"] == "demo" else -lat_in
        eng.sync_offset = off
        # the nudge moves the effects later (+) or earlier (-) against the music
        eng.nudge = self.settings.get("sync_nudge", 0) / 1000.0
        self.sync_ms = round(1000 * off)
        pref = self.settings.get("tempo", "auto")
        if pref == "manual" and eng.tempo_pref != "manual":
            eng.set_manual_bpm(self.settings.get("manual_bpm", fx.DEFAULT_BPM))
        elif pref == "manual" and abs(eng.bpm - self.settings.get("manual_bpm", 0)) > 0.05:
            eng.set_manual_bpm(self.settings["manual_bpm"])
        eng.tempo_pref = pref

    def tap(self):
        """TAP in the hub: switches to manual tempo, the tap lands on a beat."""
        self.controls.push("tap")
        if self.settings.get("tempo") != "manual":
            self.settings["tempo"] = "manual"
            if self.engine is not None:
                self.engine.tempo_pref = "manual"
        time.sleep(0.06)                       # let the audio thread take the tap
        if self.serato_mode and self.brain is not None:
            self.settings["manual_bpm"] = self.brain.clock.manual_bpm
        elif self.engine is not None:
            self.settings["manual_bpm"] = round(self.engine.bpm, 1)
        save_settings(self.settings)

    def _close(self):
        if self.brain is not None:
            self.brain.stop.set()
            self.brain.all_off()           # switch off whatever fxbox switched on
            self.brain = None
        if self.serato_out is not None:
            if getattr(self.serato_out, "virtual", False) and self.serato_out.port:
                # keep fxbox's own port while fxbox runs: Serato only finds
                # MIDI ports when it starts, so a port that comes and goes
                # (Stop / Start) would vanish from Serato
                self.kept_cable = self.serato_out
            else:
                try:
                    self.serato_out.close()
                except Exception:
                    pass
            self.serato_out = None
        if getattr(self, "detector", None) is not None:
            self.detector.stop.set()
            self.detector = None
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
        self.stream = None

    def stop(self):
        """Stop pressed by the person."""
        with self.lock:
            self.want_running = False
            self._stop()

    def _stop(self):
        with self.lock:
            was = self.running
            self._close()
            self.running = False
            if was:
                log.info("stopped")

    # ---- status ----------------------------------------------------------------
    def status(self):
        st = {
            "version": VERSION,
            "running": self.running,
            "want_running": self.want_running,
            "error": self.error,
            "info": self.info,
            "settings": self.settings,
            "xruns": self.xruns,
            "link_available": self.link is not None,
            "link_peers": self.link.peers() if self.link else 0,
            "midi": {"connected": list(self.midi.ports), "available": self.midi.available,
                     "error": self.midi.error, "log": list(self.midi.log)[:14]},
            "pads": self.controls.pad_names, "knob_names": self.controls.knob_names,
            "engine": self.settings.get("engine"),
            "layout": self.settings.get("layout", "fx"),
            "vertical": bool(self.settings.get("vertical")),
            "setup": self.setup.status() if self.setup else None,
            "update": self.upd,
            "serato_port": self.serato_seen,
            "cable": {"driver": self.cable_driver, "installing": self.cable_installing},
            "panic_at": self.controls.panic_at, "panic_text": fx.PANIC_TEXT,
            "bypass": sorted(self.controls.bypass), "sync_ms": self.sync_ms,
            "detect_conf": round(self.detector.confidence, 1) if getattr(self, "detector", None) else None,
        }
        # a stream that died (e.g. interface unplugged) shows as an error
        if self.running and self.stream is not None and not self.stream.active:
            self.running = False
            log.error("audio stream stopped unexpectedly (device unplugged?)")
        if self.running and self.serato_mode and not self._alive():
            self.running = False
        if self.serato_mode:
            st["midi"]["log"] = sorted(
                list(self.midi.log) + (list(self.brain.out_log) if self.brain else []),
                key=lambda e: -e["t"])[:14]
        st["problems"] = self.problems()
        if self.serato_mode and self.brain is not None:
            st.update(self.brain.status())
            st["mode"] = st["mode"] if self.running else "OFF"
        elif self.engine is not None and not self.serato_mode:
            e = self.engine.status()
            st.update({k: e[k] for k in ("bpm", "mode", "beat", "level", "active", "knobs", "labels", "held")})
            st["mode"] = e["mode"] if self.running else "OFF"
        else:
            st.update({"bpm": fx.DEFAULT_BPM, "mode": "OFF", "beat": 0, "level": 0,
                       "active": [], "knobs": list(self.controls.knobs), "labels": [""] * 8,
                       "held": list(self.controls.snapshot())})
        try:
            st["cpu"] = round(100 * self.stream.cpu_load) if self.stream else 0
            st["latency_ms"] = round(1000 * (self.stream.latency if isinstance(self.stream.latency, float)
                                             else sum(self.stream.latency)), 1) if self.stream else None
        except Exception:
            st["cpu"], st["latency_ms"] = 0, None
        st["uptime"] = int(time.time() - self.started_at) if self.running and self.started_at else 0
        return st

    def problems(self):
        """Plain one-line messages for the status area at the top of the hub.
        Empty list = all good."""
        out = []
        if self.serato_mode:
            return self._serato_problems()
        if self.want_running and not self.running:
            out.append({"level": "error",
                        "text": "Audio dropped out – reconnecting by itself… ("
                                + (self.error or "waiting for the audio device") + ")"})
        elif self.error:
            out.append({"level": "error", "text": self.error})
        elif self.running and self.audio_errors:
            out.append({"level": "error",
                        "text": "An effect hit an error, so the music is passing straight "
                                "through – see Error log"})
        if self.running and self.notice:
            out.append({"level": "info", "text": self.notice})
        if self.midi.error:
            out.append({"level": "warn", "text": self.midi.error})
        elif not self.midi.ports:
            out.append({"level": "warn",
                        "text": "LPD8 not found – plug it in (it connects by itself)"})
        if not self.settings["link"]:
            out.append({"level": "warn",
                        "text": "Serato sync is turned off in fxbox (using demo tempo)"})
        elif self.link is None:
            out.append({"level": "warn",
                        "text": "Serato sync unavailable: Link package (aalink) missing "
                                "– run install.bat (using demo tempo)"})
        elif self.link.peers() == 0 and self.settings.get("tempo") != "manual":
            if self.settings["source"] == "input":
                out.append({"level": "info",
                            "text": "Serato Link is off, so fxbox finds the beat by listening "
                                    "to the music. For the tightest sync turn on Link "
                                    "(see Cheat sheet)."})
            else:
                out.append({"level": "warn",
                            "text": "Serato BPM not detected – in Serato: Setup > DJ Preferences, "
                                    "turn on Sync and Snap to Beatgrid, then click Link at the "
                                    "top left (using demo tempo)"})
        if self.update_failed:
            out.append({"level": "warn", "text": self.update_failed})
        if self.update_available:
            out.append({"level": "info",
                        "text": f"Update available: {self.update_available} – press Update"})
        return out

    def _serato_problems(self):
        out = []
        if not self.want_running and not (self.upd and self.upd["step"] in ("download", "check", "restart")):
            out.append({"level": "warn", "text": "fxbox is stopped, so the pads don't reach Serato. "
                        "Press Start."})
        if self.cable_installing:
            out.append({"level": "info", "text": "Installing the MIDI cable… click Yes if "
                        "Windows asks for permission (about a minute)."})
        elif self.cable_msg and time.time() < self.cable_msg.get("until", 0):
            out.append({"level": self.cable_msg["level"], "text": self.cable_msg["text"]})
        if self.error:
            out.append({"level": "error", "text": self.error})
        elif self.want_running and not self.running:
            out.append({"level": "error",
                        "text": "Lost the MIDI link to Serato – reconnecting by itself "
                                "(is loopMIDI still running?)"})
        if self.midi.error:
            out.append({"level": "warn", "text": self.midi.error})
        elif not self.midi.ports:
            out.append({"level": "warn",
                        "text": "LPD8 not found – plug it in (it connects by itself)"})
        if self.setup and self.setup.active:
            out.append({"level": "info",
                        "text": "Mapping Serato by hand: follow the steps in Setup. "
                                "The pads send mapping messages until you press Done."})
        elif not self.settings.get("serato_mapped"):
            out.append({"level": "info",
                        "text": "First time? Map fxbox in Serato once: Serato setup > "
                                "Start mapping (about 5 minutes)."})
        if self.settings.get("tempo") != "manual":
            if not self.settings["link"] or self.link is None:
                out.append({"level": "warn",
                            "text": "Serato Link unavailable – use TAP or type the BPM "
                                    "(BUILD and ECHO OUT use it)"})
            elif self.link.peers() == 0:
                out.append({"level": "warn",
                            "text": "Serato BPM not detected – click Link at the top left of "
                                    "Serato, or use TAP / type the BPM (BUILD and ECHO OUT use it)"})
        if self.update_failed:
            out.append({"level": "warn", "text": self.update_failed})
        if self.update_available:
            out.append({"level": "info",
                        "text": f"Update available: {self.update_available} – press Update"})
        return out

    def pad_state(self):
        """What the virtual LPD8 page polls (same shape as fxbox's own)."""
        if self.serato_mode and self.brain is not None and self.running:
            return self.brain.status()
        if self.engine is not None and self.running and not self.serato_mode:
            return self.engine.status()
        return {"bpm": fx.DEFAULT_BPM, "mode": "OFF", "beat": 0, "page": 0,
                "held": list(self.controls.snapshot()), "armed": None,
                "knobs": list(self.controls.knobs), "level": 0, "active": [],
                "labels": [""] * 8}

    def update_settings(self, new):
        changed_audio = False
        for k, v in new.items():
            if k not in DEFAULTS:
                continue
            if k == "layout":
                if v in ("fx", "stems") and self.serato_mode:
                    self.set_layout(v)
                continue
            if k == "engine":
                if v not in ("serato", "audio"):
                    continue
                if self.settings.get(k) != v:
                    # a different layout: stop, swap the pads and knobs over
                    with self.lock:
                        self._stop()
                        self.engine = None
                        self.settings[k] = v
                        self.controls = self._new_controls()
                        self.setup.stop()
                    changed_audio = True
                continue
            if k == "serato_mapped":
                v = bool(v)
            if k == "serato_port":
                changed_audio = True
            if k == "block":
                v = int(v)
                if v not in (128, 256, 512, 1024):
                    continue
            if k in ("link", "autostart", "vertical"):
                v = bool(v)
            if k == "vertical":
                fx.VERTICAL = v
            if k == "sync_nudge":
                v = int(max(-80, min(80, int(v))))
            if k == "stem_light" and v not in ("", "in", "out"):
                continue
            if k == "tempo" and v not in ("auto", "manual"):
                continue
            if k == "manual_bpm":
                v = round(float(v), 1)
                if not 50 <= v <= 220:
                    continue
            if k == "source" and v not in ("demo", "input"):
                continue
            if k == "serato_port":
                v = str(v)
            if self.settings.get(k) != v:
                self.settings[k] = v
                if k in ("source", "input", "output", "block"):
                    changed_audio = True
                if k in ("sync_nudge", "tempo", "manual_bpm"):
                    self._apply_sync()
                if k == "midi_name":
                    for p in list(self.midi.ports.values()):
                        p.close()
                    self.midi.ports.clear()
        save_settings(self.settings)
        if changed_audio and self.want_running:
            self.start()            # apply straight away
        self.midi.scan()


# --------------------------------------------------------------------------
# Web server: hub page, virtual LPD8, and the JSON they use
# --------------------------------------------------------------------------

ICON_PATH = os.path.join(HERE, "fxbox.ico")
STATIC = ("/favicon.ico", "/icon.png", "/manifest.json")


def static_file(p):
    """The fxbox icon for the window and taskbar, and the app manifest."""
    if p == "/favicon.ico":
        with open(ICON_PATH, "rb") as f:
            return f.read(), "image/x-icon"
    if p == "/icon.png":
        png = os.path.join(HERE, "icon.png")
        with open(png, "rb") as f:
            return f.read(), "image/png"
    return json.dumps({
        "name": "fxbox", "short_name": "fxbox", "start_url": "/", "display": "standalone",
        "background_color": "#0e0f12", "theme_color": "#0e0f12",
        "icons": [{"src": "/icon.png", "sizes": "256x256", "type": "image/png"}]}), "application/manifest+json"


SPLASH = """<!doctype html><html><head><meta charset="utf-8"><title>fxbox</title>
<link rel="icon" href="/favicon.ico"><style>html,body{margin:0;height:100%;background:#0c0d10;color:#eef0f3;
font:15px 'Segoe UI',system-ui,sans-serif}body{display:flex;align-items:center;justify-content:center}
.c{text-align:center}.l{font-weight:800;letter-spacing:.14em;font-size:22px;margin:18px 0 6px}.l span{color:#ff3d5a}
.d{color:#8d939e}.p{display:grid;grid-template-columns:repeat(4,34px);gap:8px;justify-content:center}
.p i{height:26px;border-radius:7px;background:#1d2025;border:1px solid #2f333b;animation:g 1.6s ease-in-out infinite}
@keyframes g{0%,100%{background:#1d2025;box-shadow:none}12%{background:var(--c);box-shadow:0 0 16px var(--c)}35%{background:#1d2025;box-shadow:none}}
</style></head><body><div class="c"><div class="p" id="p"></div><div class="l">FX<span>BOX</span></div>
<div class="d" id="d">Starting&hellip;</div></div><script>
var C=['#2f7bff','#19c98a','#ff9a1f','#b04dff'],O=[0,1,2,3,7,6,5,4],p=document.getElementById('p');
for(var i=0;i<8;i++){var e=document.createElement('i');e.style.setProperty('--c',C[i%4]);e.style.animationDelay=(O[i]*0.2)+'s';p.appendChild(e)}
try{if(sessionStorage.getItem('fxbox.upd'))document.getElementById('d').textContent='Restarting on the new version\u2026'}catch(e){}
setInterval(async()=>{try{const r=await fetch('/api/status',{cache:'no-store'});const j=await r.json();
if(!j.starting)location.reload()}catch(e){}},400)</script></body></html>"""


class SplashHandler(BaseHTTPRequestHandler):
    """Answers while fxbox is still loading, so the window can open at once."""

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        try:
            if p in STATIC:
                body, ctype = static_file(p)
            elif p == "/api/status":
                body, ctype = '{"starting": true}', "application/json"
            else:
                body, ctype = SPLASH, "text/html; charset=utf-8"
        except Exception:
            body, ctype = "", "text/plain"
        if isinstance(body, str):
            body = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.send_response(503)
        self.end_headers()


def make_handler(hub, shutdown):
    pad_path = os.path.join(HERE, "pad.html")
    hub_path = os.path.join(HERE, "hub.html")
    changelog_path = os.path.join(HERE, "CHANGELOG.txt")
    cheat_path = os.path.join(HERE, "cheatsheet.html")
    def cheat_config():
        lay = hub.layout()
        return json.dumps({
            "version": VERSION, "engine": lay["engine"], "pads": lay["pads"],
            "knobs": lay["knobs"], "padHelp": lay.get("padHelp"),
            "knobHelp": lay.get("knobHelp"), "panic": fx.PANIC_TEXT,
            "padNotes": fx.PADS, "knobCCs": fx.KNOBS}).encode()

    def pad_config():
        # the hub's test pad and /pad get the current layout's names
        lay = hub.layout()
        return json.dumps({"pages": [["FX", lay["pads"]]], "engine": lay["engine"],
                           "layout": lay.get("layout", ""),
                           "release": lay["release"], "knobs": lay["knobs"],
                           "padNotes": fx.PADS, "knobCCs": fx.KNOBS,
                           "padCCs": fx.PAD_CCS, "padProgs": fx.PAD_PROGS,
                           "defaults": lay["defaults"]}).encode()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _local_only(self):
            # settings and start/stop only from this computer
            return self.client_address[0] in ("127.0.0.1", "::1")

        def do_GET(self):
            p = self.path.split("?")[0]
            try:
                if p in STATIC:
                    self._send(200, *static_file(p))
                elif p == "/cheatsheet":
                    with open(cheat_path, "rb") as f:
                        page = f.read()
                    self._send(200, page.replace(b"/*CONFIG*/null", cheat_config()),
                               "text/html; charset=utf-8")
                elif p in ("/", "/hub", "/pad"):
                    # the hub's test pad and the /pad page (for phones) get the
                    # same pad names, notes and knob CCs as the real LPD8
                    with open(pad_path if p == "/pad" else hub_path, "rb") as f:
                        page = f.read()
                    self._send(200, page.replace(b"/*CONFIG*/null", pad_config()),
                               "text/html; charset=utf-8")
                elif p == "/state":
                    self._send(200, hub.pad_state())
                elif p == "/api/status":
                    self._send(200, hub.status())
                elif p == "/api/midi_outputs":
                    names, err = hub.serato_ports()
                    self._send(200, {"ports": names, "error": err})
                elif p == "/api/devices":
                    devs, err = list_devices()
                    devs.sort(key=lambda d: (default_api_rank(d["api"]), d["name"]))
                    self._send(200, {"devices": devs, "error": err})
                elif p == "/api/changelog":
                    try:
                        with open(changelog_path, encoding="utf-8", errors="replace") as f:
                            self._send(200, f.read(), "text/plain; charset=utf-8")
                    except FileNotFoundError:
                        self._send(200, "No changelog found.", "text/plain; charset=utf-8")
                elif p == "/api/log":
                    try:
                        with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
                            self._send(200, "".join(f.readlines()[-60:]), "text/plain; charset=utf-8")
                    except FileNotFoundError:
                        self._send(200, "", "text/plain; charset=utf-8")
                else:
                    self._send(404, {"error": "not found"})
            except Exception as e:
                log.error("GET %s: %s", p, traceback.format_exc())
                self._send(500, {"error": str(e)})

        def do_POST(self):
            p = self.path.split("?")[0]
            try:
                ln = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(ln) or b"{}")
                if p == "/midi":
                    # the virtual LPD8 sends the same MIDI as the real one
                    n, cc = data.get("note"), data.get("control")
                    hub.midi.message("VIRTUAL", str(data["type"]),
                                     note=int(n) if n is not None else None,
                                     velocity=int(data.get("velocity", 0)),
                                     control=int(cc) if cc is not None else None,
                                     value=int(data.get("value", 0)),
                                     program=int(data["program"]) if data.get("program") is not None else None)
                    self._send(200, {})
                    return
                if not self._local_only():
                    self._send(403, {"error": "only from this computer"})
                    return
                if p == "/api/start":
                    hub.start()
                elif p == "/api/stop":
                    hub.stop()
                elif p == "/api/settings":
                    hub.update_settings(data)
                elif p == "/api/tap":
                    hub.tap()
                elif p == "/api/install_cable":
                    hub.install_cable()
                elif p == "/api/lpd8_lights":
                    import lpd8
                    ok, msg = lpd8.write_programs(hub.settings["midi_name"])
                    log.info("LPD8 lights: %s", msg)
                    hub.say("ok" if ok else "error", msg)
                    if ok and hub.settings.get("lights_done") != 2:
                        hub.settings["lights_done"] = 2    # 2 = colours the right way round (4.6)
                        save_settings(hub.settings)
                elif p == "/api/serato_preset":
                    import serato_preset
                    ok, msg = serato_preset.install()
                    log.info("Serato preset: %s", msg)
                    hub.say("ok" if ok else "error", msg, seconds=60)
                    if ok and not hub.settings.get("serato_mapped"):
                        hub.settings["serato_mapped"] = True
                        save_settings(hub.settings)
                elif p == "/api/panic":
                    hub.controls.panic()
                    if hub.brain is not None:
                        hub.brain.poke()
                elif p == "/api/setup":
                    hub.setup_action(data)
                elif p == "/api/rescan":
                    hub.midi.scan()
                elif p == "/api/quit":
                    self._send(200, {"ok": True})
                    threading.Thread(target=shutdown, daemon=True).start()
                    return
                elif p == "/api/update":
                    resume = hub.running and hub.serato_mode
                    if resume:
                        hub.stop()       # Serato makes the sound: just let go, fxbox starts again after
                    if hub.running:
                        self._send(200, {"ok": False, "restart": False, "message":
                                         "Couldn't update: press Stop first – updating restarts "
                                         "fxbox, which would cut the music"})
                        return
                    if hub.upd and hub.upd["step"] in ("download", "check", "restart"):
                        self._send(200, {"ok": True, "started": True, "update": hub.upd})
                        return
                    hub.run_update(shutdown, resume)
                    self._send(200, {"ok": True, "started": True, "update": hub.upd})
                    return
                else:
                    self._send(404, {"error": "not found"})
                    return
                self._send(200, hub.status())
            except Exception as e:
                log.error("POST %s: %s", p, traceback.format_exc())
                self._send(500, {"error": str(e)})

    return H


# --------------------------------------------------------------------------
# Updates from GitHub: only when the person presses Update
# --------------------------------------------------------------------------

def git(*args, timeout=60):
    """Run git in the fxbox folder without flashing a console window."""
    import subprocess
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=HERE, env=env, timeout=timeout,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, r.stdout.decode(errors="replace").strip()


def check_for_update(hub):
    """Once at hub start: git fetch, and note if GitHub has something newer."""
    try:
        if not os.path.isdir(os.path.join(HERE, ".git")):
            return
        code, out = git("fetch", "--quiet")
        if code != 0:
            log.info("update check skipped: %s", out[-300:])
            return
        code, n = git("rev-list", "--count", "HEAD..@{u}")
        if code == 0 and n.isdigit() and int(n) > 0:
            _, msg = git("log", "-1", "--format=%s", "@{u}")
            hub.update_available = msg or "a newer version"
            log.info("update available: %s", hub.update_available)
    except Exception as e:
        log.info("update check failed: %s", e)


def do_update(progress=lambda step, text, frac=None: None):
    """git pull --ff-only, then pip install if requirements.txt changed.
    Returns (message, restart_needed). settings.json is never in git.
    progress(step, text, fraction) tells the hub page how far it got."""
    progress("download", "Downloading the update from GitHub")
    if not os.path.isdir(os.path.join(HERE, ".git")):
        return "Couldn't update: this fxbox folder isn't linked to GitHub", False
    try:
        code, old = git("rev-parse", "HEAD")
    except FileNotFoundError:
        return "Couldn't update: Git isn't installed on this computer", False
    code, out = git("pull", "--ff-only", timeout=180)
    log.info("git pull (exit %s): %s", code, out[-1000:])
    if code != 0:
        low = out.lower()
        if "local changes" in low or "would be overwritten" in low:
            why = "files in the fxbox folder were changed here, so it won't overwrite them"
        elif "could not resolve host" in low or "unable to access" in low:
            why = "no internet connection to GitHub"
        elif "not possible to fast-forward" in low or "diverg" in low:
            why = "this copy has its own changes that aren't on GitHub"
        elif "no tracking information" in low or "no remote" in low:
            why = "fxbox isn't linked to a GitHub repository yet"
        else:
            why = (out.splitlines() or ["unknown error"])[-1]
        return f"Couldn't update: {why}", False
    _, new = git("rev-parse", "HEAD")
    if new == old:
        return "Up to date", False
    _, changed = git("diff", "--name-only", old, new)
    if "requirements.txt" in changed.split():
        progress("download", "Installing what the new version needs")
        if not install_requirements("listed in the updated requirements.txt"):
            log.error("pip install after update failed")
    # test the new version before switching to it; undo the update if it fails
    progress("check", "Checking the new version works", 0.0)
    ok, out = self_test(lambda f: progress("check", "Checking the new version works", f))
    if not ok:
        log.error("update self-test failed, going back to %s:\n%s", old, out[-3000:])
        git("reset", "--hard", old)
        return ("Couldn't update: the new version failed its self-test, so fxbox "
                "stayed on the version you had (details in the Error log)"), False
    with open(ROLLBACK_PATH, "w") as f:
        f.write(old)
    _, msg = git("log", "-1", "--format=%s", "HEAD")
    return f"Updated to: {msg}", True


ROLLBACK_PATH = os.path.join(HERE, "update_rollback.txt")
NOTE_PATH = os.path.join(HERE, "update_note.txt")


def self_test(on_progress=lambda frac: None):
    """Run tests.py's quick tests (no sound card needed) with the code now in
    the folder. on_progress(0..1) as each test passes."""
    import subprocess
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        exe = alt if os.path.isfile(alt) else exe
    try:
        p = subprocess.Popen([exe, "-u", os.path.join(HERE, "tests.py")], cwd=HERE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        timer = threading.Timer(240, p.kill)
        timer.start()
        lines, total, done = [], 0, 0
        for raw in p.stdout:
            line = raw.decode(errors="replace")
            lines.append(line)
            if line.startswith("running ") and line.split()[1].isdigit():
                total = int(line.split()[1])
            elif line.startswith(("  ok", "  FAIL")) and total:
                done += 1
                on_progress(min(1.0, done / total))
        code = p.wait()
        timer.cancel()
        out = "".join(lines)
        log.info("self-test (exit %s): %s", code, out[-600:])
        return code == 0, out
    except Exception as e:
        return False, str(e)


def read_update_note():
    """A message left by a rolled-back update, shown once in the status line."""
    try:
        with open(NOTE_PATH, encoding="utf-8") as f:
            note = f.read().strip()
        os.remove(NOTE_PATH)
        return note or None
    except FileNotFoundError:
        return None
    except Exception:
        return None


def start_new_hub(port, phone):
    import subprocess
    args = [sys.executable, os.path.join(HERE, "hub.py"), "--no-browser",
            "--port", str(port)] + (["--phone"] if phone else [])
    kw = {}
    if sys.platform == "win32":
        # no "app starting" spinner on the mouse: the hub has no window of
        # its own, so Windows would otherwise keep waiting for one
        si = subprocess.STARTUPINFO()
        si.dwFlags |= 0x80          # STARTF_FORCEOFFFEEDBACK
        kw["startupinfo"] = si
    return subprocess.Popen(args, cwd=HERE, close_fds=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kw)


def restart_after_update(port, phone):
    """Start the updated hub and watch it. If it doesn't come up, go back to
    the version before the update and start that instead."""
    import urllib.request
    proc = start_new_hub(port, phone)
    log.info("restarting after update")
    old = None
    try:
        with open(ROLLBACK_PATH) as f:
            old = f.read().strip()
    except Exception:
        pass
    t0, answered = time.time(), False
    while True:
        time.sleep(1.0)
        try:
            st = json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/status", timeout=2).read())
            answered = True
            if "version" in st:
                log.info("updated hub %s is up", st["version"])
                try:
                    os.remove(ROLLBACK_PATH)
                except Exception:
                    pass
                return
        except Exception:
            pass
        waited = time.time() - t0
        if proc.poll() is not None or (not answered and waited > 90) or waited > 300:
            break
    log.error("updated hub didn't start (exit %s) – going back to %s", proc.poll(), old)
    try:
        proc.kill()
    except Exception:
        pass
    if old:
        git("reset", "--hard", old)
        with open(NOTE_PATH, "w", encoding="utf-8") as f:
            f.write("The last update didn't start, so fxbox went back to the version "
                    "before it. Your settings are kept. Tell Claude.")
    try:
        os.remove(ROLLBACK_PATH)
    except Exception:
        pass
    time.sleep(1.0)
    start_new_hub(port, phone)


def open_app(url):
    """Open fxbox in its own app window (no tabs or address bar): Edge's app
    mode, then Chrome's, then the normal browser. The window then gets the
    fxbox icon and name in the taskbar."""
    import subprocess
    pf = [os.environ.get(v, "") for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    candidates = [os.path.join(b, r"Microsoft\Edge\Application\msedge.exe") for b in pf] + \
                 [os.path.join(b, r"Google\Chrome\Application\chrome.exe") for b in pf]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1180,940"],
                                 close_fds=True)
                log.info("opened app window with %s", os.path.basename(exe))
                threading.Thread(target=brand_taskbar, daemon=True).start()
                return
            except Exception as e:
                log.warning("couldn't open %s: %s", exe, e)
    webbrowser.open(url)


APP_ID = "fxbox.app"


def brand_taskbar(seconds=25):
    """Windows only: give the fxbox window its own taskbar button with the
    fxbox icon and name, instead of grouping it under Edge or Chrome. Pinning
    that button ("Pin to taskbar") then starts fxbox itself, not the browser.
    Works by setting the window's AppUserModel properties, the same way an
    installed app does. Any failure just leaves the normal browser button."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32, shell32, ole32 = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.ole32

        class GUID(ctypes.Structure):
            _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                        ("d", ctypes.c_ubyte * 8)]

        class PROPERTYKEY(ctypes.Structure):
            _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

        class PROPVARIANT(ctypes.Structure):
            _fields_ = [("vt", wintypes.USHORT), ("r1", wintypes.USHORT), ("r2", wintypes.USHORT),
                        ("r3", wintypes.USHORT), ("p", ctypes.c_void_p), ("p2", ctypes.c_void_p)]

        def guid(text):
            g = GUID()
            ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
            return g

        ole32.CoInitialize(None)
        iid_store = guid("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
        fmt = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"        # PKEY_AppUserModel_*
        pythonw = sys.executable
        alt = os.path.join(os.path.dirname(pythonw), "pythonw.exe")
        if os.path.isfile(alt):
            pythonw = alt
        props = [  # relaunch details first, the ID last (Windows reads them together)
            (2, f'"{pythonw}" "{os.path.join(HERE, "hub.py")}"'),   # RelaunchCommand
            (3, f"{ICON_PATH},0"),                                  # RelaunchIconResource
            (4, "fxbox"),                                           # RelaunchDisplayNameResource
            (5, APP_ID),                                            # ID
        ]
        SetValue = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p,
                                      ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))
        Commit = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)
        Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

        def tag(hwnd):
            store = ctypes.c_void_p()
            shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(iid_store),
                                                ctypes.byref(store))
            if not store:
                return False
            vt = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            keep = []
            for pid, text in props:
                buf = ctypes.create_unicode_buffer(text)
                keep.append(buf)
                key = PROPERTYKEY(guid(fmt), pid)
                val = PROPVARIANT(31, 0, 0, 0, ctypes.cast(buf, ctypes.c_void_p), None)  # VT_LPWSTR
                SetValue(vt[6])(store, ctypes.byref(key), ctypes.byref(val))
            Commit(vt[7])(store)
            Release(vt[2])(store)
            return True

        done = set()
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def each(hwnd, _):
            if hwnd in done or not user32.IsWindowVisible(hwnd):
                return True
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            if title.value.lower().startswith("fxbox"):
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hwnd, cls, 64)
                if cls.value.startswith("Chrome_WidgetWin"):
                    try:
                        if tag(hwnd):
                            done.add(hwnd)
                            log.info("taskbar: fxbox window tagged")
                    except Exception as e:
                        log.info("taskbar tag failed: %s", e)
                        done.add(hwnd)
            return True

        cb = EnumProc(each)
        end = time.time() + seconds
        while time.time() < end:
            user32.EnumWindows(cb, 0)
            time.sleep(0.5)
    except Exception as e:
        log.info("taskbar branding skipped: %s", e)


def already_running(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def main():
    import argparse
    ap = argparse.ArgumentParser(description="fxbox hub")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--phone", action="store_true",
                    help="let a phone on your Wi-Fi open the virtual LPD8")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()

    url = f"http://127.0.0.1:{a.port}/"
    if already_running(a.port):
        try:
            import urllib.request
            urllib.request.urlopen(url + "api/status", timeout=1).read()
            # hub is already open in the background: just show it
            print("fxbox hub is already running:", url)
            if not a.no_browser:
                open_app(url)
        except Exception:
            msg = (f"Something else is using port {a.port}, probably an old fxbox "
                   "window. Close it and start the hub again.")
            print(msg)
            log.error(msg)
            popup(msg)
        return

    # Open the window straight away with a "Starting…" screen, then load the
    # heavy audio libraries (the first start after a reboot can take a while).
    srv = ThreadingHTTPServer(("0.0.0.0" if a.phone else "127.0.0.1", a.port), SplashHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not a.no_browser:
        open_app(url)
    t0 = time.time()
    load_engine()
    # audio gets the CPU quickly: switch threads more often, and keep Python's
    # garbage collector from pausing in the middle of an audio block
    sys.setswitchinterval(0.001)
    import gc
    gc.collect()
    gc.freeze()
    hub = Hub()
    done = threading.Event()
    restart = []

    def shutdown(and_restart=False):
        time.sleep(0.8 if and_restart else 0.2)    # let the page see "Restarting"
        if and_restart:
            restart.append(True)
        hub.stop()
        hub.release_cable()
        hub.midi.stop.set()
        srv.shutdown()
        done.set()

    srv.RequestHandlerClass = make_handler(hub, shutdown)
    log.info("hub %s running at %s (ready in %.1f s)", VERSION, url, time.time() - t0)
    print(f"fxbox hub running at {url}  (close it from the hub's Quit button)")
    if a.phone:
        print(f"Virtual LPD8 on your phone: http://{fx.lan_ip()}:{a.port}/pad")
    # Serato mode only sends MIDI (no sound card to grab), so it starts by
    # itself and connects as soon as the MIDI cable is there
    if hub.settings["autostart"] or hub.serato_mode:
        hub.start()
    threading.Thread(target=check_for_update, args=(hub,), daemon=True).start()
    try:
        while not done.is_set():
            done.wait(0.5)
    except KeyboardInterrupt:
        shutdown()
    if restart:
        # after an update: free the port, start the new hub and check it comes
        # up (rolls back if not); the open window reloads by itself
        srv.server_close()
        restart_after_update(a.port, a.phone)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.error("hub crashed: %s", traceback.format_exc())
        popup(f"fxbox hub couldn't start:\n\n{e}\n\nDetails are in fxbox.log.")
        raise
