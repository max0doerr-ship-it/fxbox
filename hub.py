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
VERSION = "4.29"

# Logging comes first, so even a missing package ends up in fxbox.log.
# UTF-8 (arrows and names show right), and it never grows past ~1.5 MB: the
# oldest part moves to fxbox.log.1 / .2. The self-test (FXBOX_TEST) never
# writes to it, so the log only holds what really happened.
def _setup_log():
    root = logging.getLogger()
    if os.environ.get("FXBOX_TEST"):
        root.addHandler(logging.NullHandler())
        return
    from logging.handlers import RotatingFileHandler
    try:
        h = RotatingFileHandler(LOG_PATH, maxBytes=512_000, backupCount=2, encoding="utf-8")
    except OSError:
        h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root.addHandler(h)
    root.setLevel(logging.INFO)


_setup_log()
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
    out = []
    for mod, pip in NEEDED.items():
        try:
            if importlib.util.find_spec(mod) is None:
                out.append(pip)
        except (ImportError, ValueError):       # a broken install counts as missing
            out.append(pip)
    return out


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
    "serato_port": "",       # MIDI output to Serato; empty = fxbox's own port / loopMIDI
    "layout": "fx",          # pads: "fx" = effect pads, "stems" = deck stems
    "link": True,
    "midi_name": "LPD8",
    "sync_nudge": 0,         # ms: + moves the effects later, - earlier
    "tempo": "auto",         # "auto": Serato Link, else find the beat in the music
    "manual_bpm": 124.0,     # used when tempo is "manual" (tap or type)
    "serato_mapped": False,  # the one-time Serato mapping has been done
    "lights_done": False,    # the LPD8's pad-light programs have been written once
    "vertical": False,       # LPD8 turned with the pads at the top
    "keep_stems": True,      # new song on a deck: keep its out stems out (lights stay right), else reset them
    "fx_pads": None,         # the 8 effect pads (None = fxbox's default layout)
    "fx_toggle": None,       # per effect pad: True = tap on / tap off, False = hold (None = all toggle)
    "fx_knobs": None,        # the 8 knobs' jobs (None = fxbox's default: drum volume / speed)
    "colours": None,         # LPD8 pad colours (None = fxbox's defaults)
    "migrated": 0,           # settings brought up to this version (15 = 4.15)
}


_SKIP = object()          # a setting that's out of range: left as it was


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH) as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    except Exception as e:
        log.warning("settings.json unreadable, using defaults: %s", e)
    return migrate(s)


# 4.7-4.14's default effect pads and pad colours. Saving colours in
# Customize also saved these, which kept 4.15's new drum layout away.
OLD_DEFAULT_PADS = ["ECHO", "REVERB", "ROLL", "SNARE ROLL", "LOOP 1", "LOOP 2", "LOOP 4", "LOOP 8"]
OLD_DEFAULT_FX_REST = ["#002878"] * 3 + ["#781e00"] + ["#006e32"] * 4


def migrate(s):
    """Settings that are just an older version's defaults become the new
    defaults (once; anything changed by hand is kept)."""
    if s.get("migrated", 0) >= 15:
        return migrate22(s)
    if s.get("fx_pads") == OLD_DEFAULT_PADS:
        s["fx_pads"] = None
        log.info("old default pads -> 4.15 drum pads")
    cols = s.get("colours")
    if isinstance(cols, dict) and [str(c).lower() for c in cols.get("fx_rest") or []] == OLD_DEFAULT_FX_REST:
        import lpd8
        cols["fx_rest"] = lpd8.default_colours()["fx_rest"]
        s["lights_done"] = False          # sends the new colours to the LPD8
        log.info("old default pad colours -> 4.15 drum colours")
    s["migrated"] = 15
    return migrate22(s)


def migrate22(s):
    """4.22: pad 4 is KICK 1/32 (ECHO OUT went: the GRV6 has echo out).
    Pads saved as 4.15's default and pad 4's old blue colour move on."""
    if s.get("migrated", 0) >= 22:
        return s
    old_pads = ["KICK 1/4", "KICK 1/8", "KICK 1/16", "ECHO OUT",
                "SNARE 1/4", "SNARE 1/8", "SNARE 1/16", "SNARE 1/32"]
    if s.get("fx_pads") == old_pads:
        s["fx_pads"] = None
    cols = s.get("colours")
    if isinstance(cols, dict) and isinstance(cols.get("fx_rest"), list) and len(cols["fx_rest"]) == 8 \
            and str(cols["fx_rest"][3]).lower() == "#002878":
        import lpd8
        cols["fx_rest"][3] = lpd8.default_colours()["fx_rest"][3]
    s["migrated"] = 22
    log.info("settings: pad 4 is KICK 1/32 now")
    return s


_save_lock = threading.Lock()


def save_settings(s):
    """Write settings.json safely: one writer at a time, through a temp file,
    and a few tries if Windows (antivirus, OneDrive) holds the file a moment."""
    with _save_lock:
        tmp = SETTINGS_PATH + ".tmp"
        data = json.dumps(s, indent=2)
        for attempt in range(5):
            try:
                with open(tmp, "w") as f:
                    f.write(data)
                os.replace(tmp, SETTINGS_PATH)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1 * (attempt + 1))


# --------------------------------------------------------------------------
# MIDI: finds the LPD8 and reconnects when it's plugged in later
# --------------------------------------------------------------------------

LIGHTS_VERSION = 7     # settings "lights_done": 5 = program 1 effects, 2 stems (4.10), 6 = drum colours (4.15), 7 = pad 4 KICK 1/32 red (4.22)


class Midi:
    def __init__(self, hub):
        self.hub = hub
        self.ports = {}          # name -> open port
        self.available = []
        self.error = None
        self.stop = threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def message(self, source, kind, note=None, velocity=0, control=None, value=0,
                program=None):
        # 4.10: the LPD8 program picks the screen (1 = effects, 2 = stems) on
        # a pad hit; NOTE / CC don't matter. Program 1 releases never switch
        # (fast playing), but on program 2 a light going off is a hit too.
        try:
            self._message(source, kind, note, velocity, control, value, program)
        except Exception:
            # a bad message must never break the LPD8's connection
            log.error("MIDI in (%s %s): %s", source, kind, traceback.format_exc())

    def _message(self, source, kind, note, velocity, control, value, program):
        mode = fx.pad_mode(kind, note=note, control=control, program=program)
        pressed = (kind == "note_on" and velocity > 0) or (kind == "control_change" and value > 0)
        if mode and pressed:
            self.hub.wake_on_pad()
        if mode == "note" and pressed:
            self.hub.set_layout("fx")
        elif mode == "cc":
            self.hub.set_layout("stems")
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
                    self.hub.auto_setup()
                except Exception as e:
                    self.error = f"Couldn't open {n}: {e}"

    def _watch(self):
        while not self.stop.is_set():
            self.scan()
            self.stop.wait(2.0)


# --------------------------------------------------------------------------
# The hub: owns Link, the LPD8 and the MIDI to Serato
# --------------------------------------------------------------------------

class Hub:
    def __init__(self):
        self.settings = load_settings()
        fx.VERTICAL = bool(self.settings.get("vertical"))
        self.controls = self._new_controls()
        self.link = None
        self.brain = None            # Serato mode: pads -> MIDI to Serato
        self.serato_out = None       # the open MIDI output to Serato
        self.serato_seen = None      # loopMIDI port found by the watchdog (for the hub)
        self.cable_driver = False    # loopMIDI's driver is installed (fxbox makes its own port)
        self.cable_installing = False
        self.cable_msg = None
        self.running = False
        self.want_running = False    # the person pressed Start (and not Stop)
        self.error = None
        self.info = ""
        self.update_available = None     # commit message of a newer version on GitHub
        self.update_failed = read_update_note()
        self.upd = None                  # Update button progress, for the hub page
        self.started_at = None
        self.notice = None
        self.lock = threading.RLock()
        self._start_link()
        self.midi = Midi(self)
        self.reconnecting = False
        threading.Thread(target=self._watchdog, daemon=True).start()

    def _watchdog(self):
        """If the MIDI link to Serato drops out (loopMIDI closed), keep trying
        to start it again, about once a second."""
        while True:
            time.sleep(1.0)
            try:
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
                peers = self.link.peers() if self.link else 0
                if peers != getattr(self, "_peers_seen", None):
                    self._peers_seen = peers
                    log.info("Link: %s", f"locked to Serato ({peers} app(s) linked)" if peers
                             else "not linked (drums use the typed / tapped BPM)")
                with self.lock:
                    dead = self.want_running and not self._alive()
                    if not dead:
                        if self.reconnecting:
                            log.info("Serato MIDI reconnected")
                        self.reconnecting = False
                        continue
                    if not self.reconnecting:
                        log.error("Serato MIDI dropped out, reconnecting")
                    self.reconnecting = True
                    self.start()
            except Exception:
                log.error("watchdog: %s", traceback.format_exc())

    def updating(self):
        return bool(self.upd and self.upd["step"] in ("download", "check", "restart"))

    def wake_on_pad(self):
        """A pad was hit while fxbox was stopped: the person is playing, so
        start again by itself (stopping by mistake left the pads dead twice).
        Not while an update is restarting fxbox."""
        if self.want_running or self.updating():
            return
        log.info("pad hit while stopped: starting again by itself")
        self.say("ok", "fxbox was stopped, so your pad started it again.", seconds=20)
        threading.Thread(target=self.start, daemon=True, name="wake").start()

    def fx_pads(self):
        p = self.settings.get("fx_pads")
        if isinstance(p, list):          # pads from older versions
            p = [se.OLD_PADS.get(n, n) for n in p]
        ok = isinstance(p, list) and len(p) == 8 and all(n in se.ACTIONS for n in p)
        return list(p) if ok else list(se.PADS)

    def fx_toggles(self):
        """Which effect pads (by index) tap on / tap off."""
        return se.toggle_pads(self.fx_pads(), self.settings.get("fx_toggle"))

    def _pads_now(self):
        """(pad names, toggle pads) for the layout the pads are on now."""
        if self.settings.get("layout", "fx") != "fx":
            return list(se.STEM_PADS), set()
        return self.fx_pads(), self.fx_toggles()

    def fx_knobs(self):
        k = self.settings.get("fx_knobs")
        ok = isinstance(k, list) and len(k) == 8 and all(n in se.KNOB_ACTIONS for n in k)
        return list(k) if ok else list(se.KNOB_NAMES)

    def _new_controls(self):
        pads, toggles = self._pads_now()
        knobs = self.fx_knobs()
        c = fx.Controls(pads, knobs, [se.KNOB_START.get(n, 1.0) for n in knobs])
        c.toggles = toggles
        c.group_of = se.pad_group
        return c

    def layout(self):
        """Pad and knob names for the pages."""
        return {"engine": "serato", "layout": self.settings.get("layout", "fx"),
                "pads": self.controls.pad_names, "knobs": list(self.controls.knob_names),
                "defaults": [se.KNOB_START.get(n, 1.0) for n in self.controls.knob_names],
                "release": [],
                "padHelp": se.PAD_HELP, "knobHelp": se.KNOB_HELP}

    def _alive(self):
        return self.brain is not None and self.serato_out is not None \
            and not self.brain.stop.is_set()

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
                self.upd = {"step": "error" if msg.startswith("Couldn't") else "uptodate",
                            "text": msg, "frac": None, "from": VERSION}
                if resume:
                    try:
                        self.start()     # no new version: carry on where it was
                    except Exception:
                        log.error("starting again after update: %s", traceback.format_exc())
                    log.info("update didn't restart fxbox: carrying on (%s)", msg)
        progress("download", "Getting ready")
        threading.Thread(target=run, daemon=True, name="update").start()

    def _from_serato(self, data):
        """Serato lit or unlit a mapped button on fxbox's port."""
        self.load_seen = getattr(self, "load_seen", {})
        self.heard_count = getattr(self, "heard_count", 0) + 1
        if self.heard_count <= 12:         # for fixing things: what Serato sends back
            log.info("from Serato: %s", " ".join(f"{b:02X}" for b in data))
        # 4.8: fxbox no longer follows Serato's stem lights one by one (it
        # could learn them the wrong way round). It only uses them to spot a
        # new track: Serato lights all four stems of a deck at once then.
        hit = se.heard_from_serato(data)
        if not hit or not hit[2]:
            return
        deck, key, _ = hit
        now = time.monotonic()
        seen = self.load_seen.setdefault(deck, {})
        seen[key] = now
        if sum(now - t < 0.05 for t in seen.values()) >= 4:
            seen.clear()
            self._track_loaded(deck)

    def _track_loaded(self, deck):
        """New song on a deck: Serato plays all its stems again, so fxbox
        forgets that deck's stems, and re-sends the LPD8's stem program so
        its lit pads go dark (only if any were out)."""
        b = self.brain
        keep = bool(self.settings.get("keep_stems", True))
        if b is None or not b.track_loaded(deck, keep):
            return
        if keep:
            log.info("new track on deck %d: its out stems switched out again", deck + 1)
            return
        log.info("new track on deck %d: its stems reset", deck + 1)
        import lpd8
        threading.Thread(target=lpd8.write_programs, daemon=True, name="lights",
                         args=(self.settings["midi_name"], self.settings.get("colours"), (2,), bool(self.settings.get("vertical")))).start()

    def auto_setup(self):
        """Do the one-time setup steps by itself: write the LPD8's two
        programs when they're missing or old, and install the Serato preset
        when it's missing or old. Runs in the background."""
        def run():
            import lpd8
            import serato_preset
            if self.settings.get("lights_done") != LIGHTS_VERSION:
                ok, msg = lpd8.write_programs(self.settings["midi_name"], self.settings.get("colours"), vertical=bool(self.settings.get("vertical")))
                log.info("auto LPD8 setup: %s", msg)
                if ok:
                    self.settings["lights_done"] = LIGHTS_VERSION
                    self.say("ok", "LPD8 set up by itself: PROGRAM + pad 1 = effects, "
                                   "PROGRAM + pad 2 = stems.", seconds=20)
            if self.settings.get("serato_mapped") != se.PRESET_VERSION:
                had = self.settings.get("serato_mapped")
                ok, msg = serato_preset.install()
                log.info("auto Serato preset: %s", msg)
                if ok:
                    self.settings["serato_mapped"] = se.PRESET_VERSION
                    if had:
                        self.say("ok", "fxbox updated its Serato preset (new: KEY knob). "
                                       "In Serato: Setup > MIDI, pick fxbox and press Load once.",
                                 seconds=120)
            try:
                save_settings(self.settings)
            except Exception as e:
                log.warning("couldn't save settings: %s", e)
        threading.Thread(target=run, daemon=True, name="auto-setup").start()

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

    def set_layout(self, layout):
        """Switch the pads live (the LPD8's mode buttons). Stems switched off
        stay off, held effects are let go."""
        if self.settings.get("layout") == layout:
            return
        with self.lock:
            self.settings["layout"] = layout
            self.controls.set_pads(*self._pads_now())
            if self.brain is not None:
                self.brain.layout = layout
            log.info("pads switched to %s", layout)
        try:
            save_settings(self.settings)
        except Exception as e:
            log.warning("couldn't save settings: %s", e)

    def _start_serato(self):
        if not self._open_out():
            return False
        clock = se.Clock(self.link, self.settings.get("manual_bpm", fx.DEFAULT_BPM))
        self.brain = se.Brain(self.controls, self._send, clock,
                              layout=self.settings.get("layout", "fx"))
        self._apply_sync()
        self.brain.run()
        self.running = True
        self.started_at = time.time()
        self.notice = None
        log.info("started: %s", self.info)
        return True

    def _start_link(self):
        """Serato Link. If it can't start, try again at most every 30 s (the
        watchdog calls start() every second while the cable is missing) and
        only write it in the log once."""
        if self.settings["link"] and self.link is None:
            if time.time() - getattr(self, "_link_tried", 0) < 30:
                return
            self._link_tried = time.time()
            lk = fx.LinkClock(fx.DEFAULT_BPM)
            self.link = lk if lk.ok else None
            if not lk.ok and getattr(self, "_link_err", None) != str(lk.error):
                self._link_err = str(lk.error)
                log.warning("Link unavailable: %s", lk.error)

    # ---- start / stop -------------------------------------------------------
    def start(self):
        with self.lock:
            self.want_running = True
            self._stop()
            self.error = None
            if self.settings["link"]:
                self._start_link()
            return self._start_serato()

    def _apply_sync(self):
        if self.brain is not None:
            ck = self.brain.clock
            ck.link = self.link
            ck.nudge = self.settings.get("sync_nudge", 0) / 1000.0
            ck.pref = self.settings.get("tempo", "auto")
            ck.set_manual(self.settings.get("manual_bpm", fx.DEFAULT_BPM))

    def tap(self):
        """TAP in the hub: switches to manual tempo, the tap lands on a beat."""
        self.controls.push("tap")
        self.settings["tempo"] = "manual"
        time.sleep(0.06)                       # let the brain take the tap
        if self.brain is not None:
            self.settings["manual_bpm"] = self.brain.clock.manual_bpm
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
            "link_available": self.link is not None,
            "link_peers": self.link.peers() if self.link else 0,
            "midi": {"connected": list(self.midi.ports), "available": self.midi.available,
                     "error": self.midi.error},
            "pads": self.controls.pad_names, "knob_names": self.controls.knob_names,
            "engine": "serato",
            "layout": self.settings.get("layout", "fx"),
            "vertical": bool(self.settings.get("vertical")),
            "update": self.upd,
            "update_available": self.update_available,
            "serato_port": self.serato_seen,
            "cable": {"driver": self.cable_driver, "installing": self.cable_installing},
            "panic_at": self.controls.panic_at, "panic_text": fx.PANIC_TEXT,
            "bypass": sorted(self.controls.bypass),
        }
        if self.running and not self._alive():
            self.running = False
        st["problems"] = self.problems()
        if self.brain is not None:
            st.update(self.brain.status())
            st["mode"] = st["mode"] if self.running else "OFF"
        else:
            st.update({"bpm": fx.DEFAULT_BPM, "mode": "OFF", "beat": 0, "level": 0,
                       "active": [], "knobs": list(self.controls.knobs), "labels": [""] * 8,
                       "held": list(self.controls.snapshot())})
        st["uptime"] = int(time.time() - self.started_at) if self.running and self.started_at else 0
        return st

    def problems(self):
        """Plain one-line messages for the status area at the top of the hub.
        Empty list = all good."""
        out = []
        if not self.want_running and not self.updating():
            out.append({"level": "error", "text": "fxbox is stopped, so the pads don't reach Serato. "
                        "Press Start, or just hit a pad and it starts by itself."})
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
            if not self.error or self.midi.error not in self.error:
                out.append({"level": "warn", "text": self.midi.error})
        elif not self.midi.ports:
            out.append({"level": "warn",
                        "text": "LPD8 not found – plug it in (it connects by itself)"})
        if not self.settings.get("serato_mapped"):
            out.append({"level": "info",
                        "text": "First time? Press Install next to Serato preset in Setup."})
        if self.settings.get("tempo") != "manual":
            if not self.settings["link"] or self.link is None:
                out.append({"level": "warn",
                            "text": "Serato Link unavailable – use TAP or type the BPM "
                                    "(BUILD and ECHO OUT use it)"})
            elif self.link.peers() == 0:
                out.append({"level": "warn",
                            "text": "Not linked to Serato, so the drums won't land on Serato's beat. "
                                    "In Serato click Link (top left), then press LINK on the playing "
                                    "deck. Or press TAP on the beat a few times."})
        b = self.brain
        if b is not None and b.last_error and time.time() - b.last_error[0] < 10:
            out.append({"level": "error", "text": "Something went wrong inside fxbox, it keeps "
                        "going by itself. If pads act strange, press Error log and tell Claude."})
        if self.update_failed:
            out.append({"level": "warn", "text": self.update_failed})
        if self.update_available:
            out.append({"level": "info",
                        "text": f"Update available: {self.update_available} – press Update"})
        return out

    def pad_state(self):
        """What the virtual LPD8 page polls (same shape as fxbox's own)."""
        if self.brain is not None and self.running:
            return self.brain.status()
        return {"bpm": fx.DEFAULT_BPM, "mode": "OFF", "beat": 0, "page": 0,
                "held": list(self.controls.snapshot()), "armed": None,
                "knobs": list(self.controls.knobs), "level": 0, "active": [],
                "labels": [""] * 8}

    @staticmethod
    def _clean(k, v):
        """One setting from the page, checked: the clean value, or _SKIP."""
        if k == "sync_nudge":
            return int(max(-80, min(80, int(float(v)))))
        if k == "tempo":
            return v if v in ("auto", "manual") else _SKIP
        if k == "manual_bpm":
            v = round(float(v), 1)
            return v if 50 <= v <= 220 else _SKIP
        if k in ("serato_port", "midi_name"):
            return str(v)
        if k == "keep_stems":
            return bool(v)
        return v

    def update_settings(self, new):
        changed_port = False
        for k, v in new.items():
            if k not in DEFAULTS:
                continue
            if k == "layout":
                if v in ("fx", "stems"):
                    self.set_layout(v)
                continue
            if k == "serato_mapped":
                v = v if isinstance(v, int) and not isinstance(v, bool) and v > 1 else bool(v)
            if k == "serato_port":
                changed_port = True
            if k in ("link", "vertical"):
                v = bool(v)
            if k == "vertical":
                fx.VERTICAL = v
                if v != bool(self.settings.get("vertical")):   # colours follow the pads
                    import lpd8
                    threading.Thread(target=lpd8.write_programs, daemon=True, name="lights",
                                     args=(self.settings["midi_name"], self.settings.get("colours"),
                                           (1, 2), v)).start()
            if k == "fx_pads":
                if isinstance(v, list):
                    v = [se.OLD_PADS.get(n, n) for n in v]
                if v is not None and not (isinstance(v, list) and len(v) == 8
                                          and all(n in se.ACTIONS for n in v)):
                    continue
                self.settings[k] = v
                if self.settings.get("layout", "fx") == "fx":
                    with self.lock:
                        self.controls.set_pads(*self._pads_now())
                continue
            if k == "fx_toggle":
                if v is not None and not (isinstance(v, list) and len(v) == 8):
                    continue
                v = None if v is None else [bool(x) for x in v]
                self.settings[k] = v
                if self.settings.get("layout", "fx") == "fx":
                    with self.lock:
                        self.controls.set_pads(*self._pads_now())
                continue
            if k == "fx_knobs":
                if v is not None and not (isinstance(v, list) and len(v) == 8
                                          and all(n in se.KNOB_ACTIONS for n in v)):
                    continue
                self.settings[k] = v
                with self.lock:
                    c = self.controls
                    with c.lock:
                        jobs = self.fx_knobs()
                        for i, n in enumerate(jobs):
                            if n != c.knob_names[i]:      # a new job starts at its own value
                                c.knobs[i] = se.KNOB_START.get(n, 1.0)
                        c.knob_names = jobs
                continue
            if k == "colours":
                import lpd8
                v = None if v is None else lpd8.clean_colours(v)
            try:
                v = self._clean(k, v)
            except (TypeError, ValueError):
                log.warning("ignored a bad %s setting: %r", k, v)
                continue
            if v is _SKIP:
                continue
            if self.settings.get(k) != v:
                self.settings[k] = v
                if k in ("sync_nudge", "tempo", "manual_bpm"):
                    self._apply_sync()
                if k == "midi_name":
                    for p in list(self.midi.ports.values()):
                        p.close()
                    self.midi.ports.clear()
        save_settings(self.settings)
        if changed_port and self.want_running:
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
            "version": VERSION, "engine": lay["engine"], "pads": hub.fx_pads(),   # always program 1
            "vertical": bool(hub.settings.get("vertical")),
            "knobs": lay["knobs"], "padHelp": lay.get("padHelp"),
            "knobHelp": lay.get("knobHelp"), "panic": fx.PANIC_TEXT,
            "padNotes": fx.PADS, "knobCCs": fx.KNOBS}).encode()

    def pad_config():
        # the hub's test pad and /pad get the current layout's names
        import lpd8
        lay = hub.layout()
        return json.dumps({"pages": [["FX", lay["pads"]]], "engine": lay["engine"],
                           "layout": lay.get("layout", ""),
                           "release": lay["release"], "knobs": lay["knobs"],
                           "padNotes": fx.PADS, "knobCCs": fx.KNOBS,
                           "padCCs": fx.PAD_CCS, "padProgs": fx.PAD_PROGS, "litCCs": fx.LIT_CCS,
                           "defaults": lay["defaults"], "actions": se.ACTIONS,
                           "padHelp": se.PAD_HELP, "defaultPads": se.PADS, "loopPads": list(se.LOOPS),
                           "knobActions": se.KNOB_ACTIONS, "knobHelp": se.KNOB_HELP,
                           "defaultKnobs": se.KNOB_NAMES, "presetVersion": se.PRESET_VERSION,
                           "defaultColours": lpd8.default_colours()}).encode()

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
                    ok, msg = lpd8.write_programs(hub.settings["midi_name"],
                                                  hub.settings.get("colours"),
                                                  vertical=bool(hub.settings.get("vertical")))
                    log.info("LPD8 lights: %s", msg)
                    hub.say("ok" if ok else "error", msg, seconds=60)
                    if ok and hub.settings.get("lights_done") != LIGHTS_VERSION:
                        hub.settings["lights_done"] = LIGHTS_VERSION
                        save_settings(hub.settings)
                elif p == "/api/drum_files":
                    folder = os.path.join(HERE, "samples")
                    try:
                        os.startfile(folder)          # Windows: opens it in Explorer
                        hub.say("ok", "Drag fxbox snare.wav onto Serato's Sampler slot 1 and "
                                      "fxbox kick.wav onto slot 2.", seconds=60)
                    except Exception as e:
                        hub.say("error", f"Couldn't open the drum folder ({folder}): {e}", seconds=60)
                elif p == "/api/serato_preset":
                    import serato_preset
                    ok, msg = serato_preset.install()
                    log.info("Serato preset: %s", msg)
                    hub.say("ok" if ok else "error", msg, seconds=60)
                    if ok and hub.settings.get("serato_mapped") != se.PRESET_VERSION:
                        hub.settings["serato_mapped"] = se.PRESET_VERSION
                        save_settings(hub.settings)
                elif p == "/api/panic":
                    hub.controls.panic()
                    if hub.brain is not None:
                        hub.brain.poke()
                elif p == "/api/quit":
                    self._send(200, {"ok": True})
                    threading.Thread(target=shutdown, daemon=True).start()
                    return
                elif p == "/api/update":
                    resume = hub.running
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
    free_samples()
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
        # the files may already be newer than what's running (put there
        # some other way): restart onto them
        try:
            with open(os.path.join(HERE, "hub.py"), encoding="utf-8") as f:
                disk = next((l.split('"')[1] for l in f if l.startswith("VERSION = ")), VERSION)
        except Exception:
            disk = VERSION
        if disk != VERSION:
            return f"Restarting onto v{disk}", True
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


def free_samples():
    """Serato writes its own tags into a sample once it's in the Sampler, so
    git sees samples/*.wav as changed and refuses to update (4.22 hit this).
    Keep a copy of each changed sample in samples/before update/, then put
    the shipped one back so the update can go through."""
    try:
        code, out = git("-c", "core.quotepath=off", "diff", "--name-only", "--", "samples")
        changed = [l.strip() for l in out.splitlines() if code == 0 and l.strip()]
        if not changed:
            return
        import shutil
        keep = os.path.join(HERE, "samples", "before update")
        os.makedirs(keep, exist_ok=True)
        for rel in changed:
            src = os.path.join(HERE, rel)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(keep, os.path.basename(rel)))
            git("checkout", "--", rel)
        log.info("update: put back the shipped samples Serato had tagged: %s", ", ".join(changed))
    except Exception as e:
        log.warning("update: couldn't free the samples: %s", e)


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


def is_app_window(title, cls):
    """An fxbox app window (Edge/Chrome --app), not a normal browser window
    that happens to show fxbox in a tab: those carry the browser's name."""
    t = (title or "").strip().lower()
    return (cls or "").startswith("Chrome_WidgetWin") and t.startswith("fxbox") and \
        not any(b in t for b in ("microsoft edge", "google chrome", "chrome", " - "))


def close_app_windows():
    """4.26: Quit closes fxbox's own window too (Windows only). Asks each
    fxbox app window to close, the same as clicking its X."""
    if os.name != "nt":
        return 0
    closed = 0
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def each(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                title = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, title, 256)
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hwnd, cls, 64)
                if is_app_window(title.value, cls.value):
                    found.append(hwnd)
            return True

        user32.EnumWindows(EnumProc(each), 0)
        for hwnd in found:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)      # WM_CLOSE
            closed += 1
        if closed:
            log.info("quit: closed %d fxbox window(s)", closed)
    except Exception as e:
        log.info("quit: couldn't close the window: %s", e)
    return closed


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


def fine_timer():
    """Windows wakes sleeping threads only every 15.6 ms by default, so a drum
    hit could land up to 15 ms late (a 1/32 roll at 134 BPM is 56 ms apart:
    that's audibly off). Ask Windows for 1 ms timing while fxbox runs (the
    same thing DJ and audio apps do)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        if ctypes.windll.winmm.timeBeginPeriod(1) == 0:
            log.info("timer: 1 ms (drum hits land on time)")
    except Exception as e:
        log.info("timer: couldn't set 1 ms timing: %s", e)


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
    fine_timer()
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
        if not and_restart:
            close_app_windows()            # Quit: the fxbox window goes too
        srv.shutdown()
        done.set()

    srv.RequestHandlerClass = make_handler(hub, shutdown)
    log.info("hub %s running at %s (ready in %.1f s)", VERSION, url, time.time() - t0)
    print(f"fxbox hub running at {url}  (close it from the hub's Quit button)")
    if a.phone:
        print(f"Virtual LPD8 on your phone: http://{fx.lan_ip()}:{a.port}/pad")
    # fxbox only sends MIDI (no sound card to grab), so it starts by itself
    # and connects as soon as the MIDI cable is there
    hub.start()
    def keep_checking():                      # at start, then every 30 minutes
        while not done.is_set():
            check_for_update(hub)
            done.wait(1800)
    threading.Thread(target=keep_checking, daemon=True, name="update-check").start()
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
