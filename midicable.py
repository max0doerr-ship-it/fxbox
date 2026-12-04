"""
fxbox's own MIDI cable to Serato (Windows).

Windows needs a signed driver for a virtual MIDI cable. loopMIDI ships one
(teVirtualMIDI). Once it's installed, fxbox uses that driver directly to make
its own port called "fxbox" while it runs, so you never have to open loopMIDI
or add a port by hand. Serato sees "fxbox" as a MIDI controller.

If the driver isn't installed, install_loopmidi() installs loopMIDI with
winget (Windows asks once for permission, because it's a driver).
"""

import ctypes
import os
import subprocess
import sys

PORT_NAME = "fxbox"
WINGET_ID = "TobiasErichsen.loopMIDI"

# teVirtualMIDI flags
_PARSE_RX = 1
_PARSE_TX = 2
_INSTANTIATE_BOTH = 12


def _dll():
    if sys.platform != "win32":
        return None, "only on Windows"
    names = ["teVirtualMIDI64.dll" if ctypes.sizeof(ctypes.c_void_p) == 8
             else "teVirtualMIDI32.dll", "teVirtualMIDI.dll"]
    last = None
    for n in names:
        try:
            return ctypes.WinDLL(n), None
        except OSError as e:
            last = e
    return None, f"loopMIDI's driver isn't installed ({last})"


STATUS = {"note_on": 0x90, "note_off": 0x80, "control_change": 0xB0}


def encode(m):
    """(type, channel, number, value) -> the 3 raw MIDI bytes."""
    t, ch, num, val = m
    return [STATUS[t] | (ch & 15), num & 127, val & 127]


def available():
    return _dll()[0] is not None


class Cable:
    """A virtual MIDI port that only exists while fxbox runs."""

    virtual = True

    def __init__(self, name=PORT_NAME, on_receive=None):
        dll, err = _dll()
        if dll is None:
            raise OSError(err)
        self.dll = dll
        self.name = name
        cb_type = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte),
                                     ctypes.c_uint32, ctypes.c_void_p)
        self.on_receive = on_receive

        def got(port, data, length, inst):
            # what Serato sends back to the port (its button lights)
            if self.on_receive and data and length:
                try:
                    self.on_receive(bytes(data[:min(length, 3)]))
                except Exception:
                    pass
        self._cb = cb_type(got)
        create = dll.virtualMIDICreatePortEx2
        create.restype = ctypes.c_void_p
        create.argtypes = [ctypes.c_wchar_p, cb_type, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        self.port = create(name, self._cb, None, 65535, _PARSE_RX | _PARSE_TX | _INSTANTIATE_BOTH)
        if not self.port:
            raise OSError(f"couldn't make the {name} MIDI port (error {ctypes.GetLastError()})")
        self._send = dll.virtualMIDISendData
        self._send.restype = ctypes.c_bool
        self._send.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_uint32]

    def send_raw(self, m):
        """m = (type, channel, number, value) as serato.py makes them."""
        data = (ctypes.c_ubyte * 3)(*encode(m))
        if not self._send(self.port, data, 3):
            raise OSError(f"sending to {self.name} failed (error {ctypes.GetLastError()})")

    def close(self):
        if self.port:
            try:
                self.dll.virtualMIDIClosePort.argtypes = [ctypes.c_void_p]
                self.dll.virtualMIDIClosePort(self.port)
            except Exception:
                pass
            self.port = None


def install_loopmidi():
    """Install loopMIDI (and with it the driver) with winget. Returns
    (ok, plain message). Windows shows its own permission prompt."""
    try:
        r = subprocess.run(
            ["winget", "install", "-e", "--id", WINGET_ID, "--silent",
             "--accept-package-agreements", "--accept-source-agreements"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return False, ("Windows' installer (winget) isn't on this PC. Download loopMIDI from "
                       "tobias-erichsen.de and install it, then press Start.")
    except subprocess.TimeoutExpired:
        return False, "Installing the MIDI cable took too long. Try again."
    out = r.stdout.decode(errors="replace")
    if available():
        return True, "MIDI cable installed. fxbox makes its own \"fxbox\" port now."
    if "already installed" in out.lower():
        return False, ("loopMIDI is installed but its driver didn't load. Restart the "
                       "laptop once, then press Start.")
    return False, ("Couldn't install the MIDI cable (winget exit "
                   f"{r.returncode}). Details are in fxbox.log.\n" + out[-600:])


if __name__ == "__main__":
    print("driver:", "found" if available() else _dll()[1])
    if available():
        c = Cable()
        print("made port", c.name)
        input("Port is open, press Enter to close it ")
        c.close()
    if os.environ.get("FXBOX_INSTALL"):
        print(install_loopmidi())
