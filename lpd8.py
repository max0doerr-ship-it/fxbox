"""
Pad lights on the Akai LPD8 MK2.

The MK2 doesn't let a computer light single pads live. What it does have is
a "toggle" setting per program: each hit switches the pad on or off, and the
pad stays lit in its "on" colour while it's on. fxbox writes two programs to
the LPD8 once (the same SysEx the Akai editor sends):

  PROGRAM 1  effect pads: hold to play, normal pads (notes 36-43)
  PROGRAM 2  stem pads:   toggles, so a pad stays RED while its stem is out
                          (notes 48-55, CC 20-27, prog 8-15)

Switch between them on the LPD8 with PROGRAM + pad 1 or pad 2.

SysEx layout from the Akai editor (captured by github.com/stephensrmmartin/lpd8mk2):
  F0 47 7F 4C 01 01 29 <program 1-4>
     <global channel-1> <pressure 0> <full level: 0 = on, 1 = off> <toggle 0/1>
     8 x pad:  note, cc, program change, channel-1, on RGB, off RGB
               (on before off: Max's LPD8 showed the colours the wrong way
               round with off first)
               (each colour value 0-255 as two bytes: value // 128, value % 128)
     8 x knob: cc, channel-1 (16 = global), min, max
  F7
"""

import time

# What the pads send in each program (program 1 = factory numbers)
P1_NOTES = [36, 37, 38, 39, 40, 41, 42, 43]
P1_CCS = [12, 13, 14, 15, 16, 17, 18, 19]
P1_PROGS = [0, 1, 2, 3, 4, 5, 6, 7]
P2_NOTES = [48, 49, 50, 51, 52, 53, 54, 55]
P2_CCS = [20, 21, 22, 23, 24, 25, 26, 27]
P2_PROGS = [8, 9, 10, 11, 12, 13, 14, 15]
KNOB_CCS = [70, 71, 72, 73, 74, 75, 76, 77]
PAD_CHANNEL = 10

RED = (255, 0, 0)
OFF = (0, 0, 0)
# program 1, effect pads: dim colour at rest, bright white while held
FX_REST = [(0, 40, 120), (0, 40, 120), (0, 40, 120), (120, 30, 0),      # pads 1-4
           (120, 0, 60), (120, 0, 60), (60, 0, 120), (120, 30, 0)]      # pads 5-8
FX_HIT = [(255, 255, 255)] * 8
# program 2, stem pads: stem colour while playing, red while it's out
STEM_COLOURS = [(0, 90, 255), (0, 200, 120), (255, 150, 0), (180, 0, 255)]  # vocals, melody, bass, drums
STEM_REST = STEM_COLOURS + STEM_COLOURS        # bottom row = deck 2, top row = deck 1
STEM_OUT = [RED] * 8


def _rgb(c):
    out = []
    for v in c:
        v = max(0, min(255, int(v)))
        out += [v // 128, v % 128]
    return out


def program_sysex(program, notes, ccs, progs, rest, hit, toggle):
    """The SysEx bytes (without F0/F7) that write one LPD8 MK2 program."""
    data = [0x47, 0x7F, 0x4C, 0x01, 0x01, 0x29, program,
            0, 0, 1, 1 if toggle else 0]
    for i in range(8):
        data += [notes[i], ccs[i], progs[i], PAD_CHANNEL - 1] + _rgb(hit[i]) + _rgb(rest[i])
    for cc in KNOB_CCS:
        data += [cc, 16, 0, 127]
    assert all(0 <= b <= 127 for b in data)
    return data


def fxbox_programs():
    return [program_sysex(1, P1_NOTES, P1_CCS, P1_PROGS, FX_REST, FX_HIT, toggle=False),
            program_sysex(2, P2_NOTES, P2_CCS, P2_PROGS, STEM_REST, STEM_OUT, toggle=True)]


def write_programs(name_filter="LPD8"):
    """Send fxbox's two programs to the LPD8. Returns (ok, plain message)."""
    try:
        import mido
        names = [n for n in mido.get_output_names() if name_filter.lower() in n.lower()]
    except Exception as e:
        return False, f"Can't read MIDI devices: {e}"
    if not names:
        return False, "LPD8 not found. Plug it in and try again."
    try:
        with mido.open_output(names[0]) as out:
            for data in fxbox_programs():
                out.send(mido.Message("sysex", data=data))
                time.sleep(0.3)           # let it save before the next one
    except Exception as e:
        return False, f"Couldn't write to the LPD8: {e}"
    return True, ("LPD8 lights set up. On the LPD8 press PROGRAM + pad 2 for the stem "
                  "pads (red while a stem is out) and PROGRAM + pad 1 for the effect pads.")
