"""
Pad lights on the Akai LPD8 MK2.

The MK2 doesn't let a computer light single pads live. What it does have is
a "toggle" setting per program: each hit switches the pad on or off, and the
pad stays lit in its "on" colour while it's on. fxbox writes two programs to
the LPD8 (the same SysEx the Akai editor sends). NOTE / CC don't matter:

  PROGRAM 1  effects: hold pads (notes 36-43, CC 12-19)
  PROGRAM 2  stems:   toggle pads, a pad stays RED while its stem is out
                      (notes 48-55, CC 20-27, prog 8-15)

Switch between them on the LPD8 with PROGRAM + pad 1 or pad 2.

SysEx layout from the Akai editor (captured by github.com/stephensrmmartin/lpd8mk2):
  F0 47 7F 4C 01 01 29 <program 1-4>
     <global channel-1> <pressure 0> <full level: 0 = on, 1 = off> <toggle 0/1>
     8 x pad:  note, cc, program change, channel-1, off RGB, on RGB
               (off first, as in lpd8mk2's config: pad_off_color then
               pad_on_color. 4.6 swapped this by mistake.)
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
FX_REST = [(0, 40, 120), (0, 40, 120), (0, 40, 120), (120, 30, 0),      # echo, reverb, roll, snare
           (0, 110, 50), (0, 110, 50), (0, 110, 50), (0, 110, 50)]      # loops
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
        data += [notes[i], ccs[i], progs[i], PAD_CHANNEL - 1] + _rgb(rest[i]) + _rgb(hit[i])
    for cc in KNOB_CCS:
        data += [cc, 16, 0, 127]
    assert all(0 <= b <= 127 for b in data)
    return data


def hexc(c):
    return "#%02x%02x%02x" % tuple(c)


def unhex(h):
    h = str(h).lstrip("#")
    if len(h) != 6:
        raise ValueError(f"not a colour: {h!r}")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


# The pad colours, as the hub's Customize panel edits them (8 per list)
COLOUR_KEYS = ("fx_rest", "fx_hit", "stem_rest", "stem_out")


def default_colours():
    return {"fx_rest": [hexc(c) for c in FX_REST], "fx_hit": [hexc(c) for c in FX_HIT],
            "stem_rest": [hexc(c) for c in STEM_REST], "stem_out": [hexc(c) for c in STEM_OUT]}


def clean_colours(colours):
    """Fill in anything missing or broken with the defaults."""
    out = default_colours()
    for k in COLOUR_KEYS:
        got = (colours or {}).get(k)
        if isinstance(got, list) and len(got) == 8:
            try:
                out[k] = [hexc(unhex(h)) for h in got]
            except (ValueError, TypeError):
                pass
    return out


def fxbox_programs(colours=None, vertical=False):
    c = {k: [unhex(h) for h in v] for k, v in clean_colours(colours).items()}
    if vertical:      # pads at top: physical pad i does job (i + 4) % 8
        c = {k: [v[(i + 4) % 8] for i in range(8)] for k, v in c.items()}
    return [program_sysex(1, P1_NOTES, P1_CCS, P1_PROGS, c["fx_rest"], c["fx_hit"], toggle=False),
            program_sysex(2, P2_NOTES, P2_CCS, P2_PROGS, c["stem_rest"], c["stem_out"], toggle=True)]


def write_programs(name_filter="LPD8", colours=None, only=(1, 2), vertical=False):
    """Send fxbox's two programs to the LPD8. Returns (ok, plain message)."""
    try:
        import mido
        every = mido.get_output_names()
    except Exception as e:
        return False, f"Can't read MIDI devices: {e}"
    names = [n for n in every if name_filter.lower() in n.lower()] or \
            [n for n in every if "lpd8" in n.lower()]
    if not names:
        return False, ("LPD8 not found to send lights to. Plug it in and try again. "
                       f"(MIDI outputs seen: {', '.join(every) or 'none'})")
    errors = []
    for name in names:
        try:
            with mido.open_output(name) as out:
                for data in fxbox_programs(colours, vertical):
                    if data[6] not in only:
                        continue
                    out.send(mido.Message("sysex", data=data))
                    time.sleep(0.3)       # let it save before the next one
            break
        except Exception as e:
            errors.append(f"{name}: {e}")
    else:
        return False, ("Couldn't send to the LPD8: another app has it open. Close that "
                       "app (the Akai editor, say) and press Set up again. "
                       f"(Details: {'; '.join(errors)})")
    return True, ("LPD8 set up. To see new colours, press PROGRAM + pad 1 (effects) "
                  "or PROGRAM + pad 2 (stems) on the LPD8: it only reloads a program "
                  "when you pick it.")


# Light test: can the computer light a pad by itself? Each step tries one
# kind of message on pad 1 (program 2), then the matching "off".
PROBES = [
    ("note on, channel 10", lambda m: [m.Message("note_on", channel=9, note=P2_NOTES[0], velocity=127),
                                       m.Message("note_off", channel=9, note=P2_NOTES[0], velocity=0)]),
    ("CC, channel 10", lambda m: [m.Message("control_change", channel=9, control=P2_CCS[0], value=127),
                                  m.Message("control_change", channel=9, control=P2_CCS[0], value=0)]),
    ("note on, channel 1", lambda m: [m.Message("note_on", channel=0, note=P2_NOTES[0], velocity=127),
                                      m.Message("note_off", channel=0, note=P2_NOTES[0], velocity=0)]),
    ("CC, channel 1", lambda m: [m.Message("control_change", channel=0, control=P2_CCS[0], value=127),
                                 m.Message("control_change", channel=0, control=P2_CCS[0], value=0)]),
    ("note on, program 1 note", lambda m: [m.Message("note_on", channel=9, note=P1_NOTES[0], velocity=127),
                                           m.Message("note_off", channel=9, note=P1_NOTES[0], velocity=0)]),
]


def probe(name_filter="LPD8", say=lambda step, text: None, hold=2.5):
    """Send each probe to the LPD8: on, wait, off, wait. say(step, text)
    reports which test is running, so the person can tell which one lit
    pad 1. Returns (ok, message)."""
    try:
        import mido
        names = [n for n in mido.get_output_names() if name_filter.lower() in n.lower()] or \
                [n for n in mido.get_output_names() if "lpd8" in n.lower()]
    except Exception as e:
        return False, f"Can't read MIDI devices: {e}"
    if not names:
        return False, "LPD8 not found."
    try:
        with mido.open_output(names[0]) as out:
            for k, (label, make) in enumerate(PROBES, 1):
                on, off = make(mido)
                say(k, f"Light test {k} of {len(PROBES)} ({label}): is pad 1 lit?")
                out.send(on)
                time.sleep(hold)
                out.send(off)
                time.sleep(0.8)
    except Exception as e:
        return False, f"Couldn't send to the LPD8: {e}"
    return True, "Light test done. Tell Claude which test number lit pad 1 (or none)."
