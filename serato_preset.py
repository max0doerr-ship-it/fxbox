"""
A ready-made Serato MIDI preset for fxbox, so nothing has to be mapped by hand.

fxbox writes it to Music\\_Serato_\\MIDI\\Xml\\fxbox.xml. In Serato you then
pick "fxbox" under Setup > MIDI and press Load. Done.

The format is Serato's own MIDI mapping XML (the file Serato writes when you
save a preset). Command names come from Serato DJ Pro 5.1's command list:
  codfather_st                     a stem on/off button (slot 0-3 = vocals,
                                   melody, bass, drums), as in a published
                                   Serato 5 stems mapping
  effect_level_1_slot_enable       an FX slot's on/off button
  effect_level_1_slot_parameter_1  an FX slot's amount knob
  auto_loop_roll_specific_length   a loop roll of one length
  censor                           censor
  auto_loop_specific_length        an auto loop of one length
  sample_player_slot_play          play a Sampler slot
  sample_player_slot_level         a Sampler slot's level (volume)
  key_shift                        the deck's key, a semitone Up / Down
Serato 5.1 has no MIDI command for stem levels, so the knobs aren't mapped.
"""

import os
from xml.sax.saxutils import quoteattr

import serato as se

APP = " 5.1.0.25"
STEM_SLOTS = {"STEM VOCALS": 0, "STEM MELODY": 1, "STEM BASS": 2, "STEM DRUMS": 3}
# Serato's roll lengths, in the order of its auto-loop sizes (1/32 beat first)
ROLL_SLOTS = {"ROLL0": 1, "ROLL1": 2, "ROLL2": 3, "ROLL3": 4, "ROLL4": 5}
FX_SLOTS = {"FX1": 0, "FX2": 1, "FX3": 2}
# Serato's auto-loop sizes, same order as the rolls (1/32 = 0): 1, 2, 4, 8 beats
SAMPLER_SLOTS = {"SNARE": 0, "KICK": 1}     # Sampler slot 1 = snare, slot 2 = kick
LOOP_SLOTS = {"LOOP1": 5, "LOOP2": 6, "LOOP4": 7, "LOOP8": 8}


def _cmd(name, deck, slot, translation, kind="click"):
    # the Sampler is its own "deck set": deck_id is the Sampler slot (from a
    # published, working Serato preset), slot_id is always 0
    deck_set = "Sample Player" if name.startswith("sample_player") else "Default"
    attrs = f'deck_set="{deck_set}" deck_id="{deck}" slot_id="{slot}"'
    return (f'    <userio event="{kind}">\n'
            f'      <{name} {attrs}>\n'
            f'        {translation}\n'
            f'      </{name}>\n'
            f'    </userio>\n')


LIGHT = ('<translation action_on="any">\n'
         '          <alias name="on" value="127"/>\n'
         '          <alias name="off" value="0"/>\n'
         '        </translation>')
TOGGLE = '<translation action_on="press" behaviour="toggle"/>'
HOLD = '<translation action_on="any" behaviour="explicit"/>'
PRESS = '<translation action_on="press"/>'
KNOB = '<translation action_on="any" behaviour="explicit"/>'


def entries():
    """(channel 1-16, event type, number, command, deck/unit, slot, how, light)"""
    out = []
    for deck in (0, 1):
        ch = se.CHANNELS[deck] + 1               # Serato counts channels from 1
        for key, (kind, num, _, _) in se.TARGETS.items():
            if key in STEM_SLOTS:
                out.append((ch, "Note On", num, "codfather_st", deck, STEM_SLOTS[key], TOGGLE, True))
            elif key in FX_SLOTS:
                out.append((ch, "Note On", num, "effect_level_1_slot_enable", deck,
                            FX_SLOTS[key], TOGGLE, False))
            elif key == "FX3D":
                out.append((ch, "Control Change", num, "effect_level_1_slot_parameter_1",
                            deck, FX_SLOTS["FX3"], KNOB, False))
            elif key in ROLL_SLOTS:
                out.append((ch, "Note On", num, "auto_loop_roll_specific_length", deck,
                            ROLL_SLOTS[key], HOLD, False))
            elif key in LOOP_SLOTS:
                out.append((ch, "Note On", num, "auto_loop_specific_length", deck,
                            LOOP_SLOTS[key], HOLD, False))
            elif key in SAMPLER_SLOTS:
                out.append((ch, "Note On", num, "sample_player_slot_play",
                            SAMPLER_SLOTS[key], 0, PRESS, False))
            elif key.endswith(" LVL") and key[:-4] in SAMPLER_SLOTS:
                out.append((ch, "Control Change", num, "sample_player_slot_level",
                            SAMPLER_SLOTS[key[:-4]], 0, KNOB, False))
            elif key in ("KEY UP", "KEY DOWN"):     # from a published Serato 3.1 preset
                way = "Up" if key == "KEY UP" else "Down"
                out.append((ch, "Note On", num, "key_shift", deck, 0,
                            f'<translation action_on="press" behaviour="static" static_value="{way}"/>', False))
            elif key == "CENSOR":
                out.append((ch, "Note On", num, "censor", deck, 0, HOLD, False))
    return out


def build_xml():
    parts = [f"<midi app={quoteattr(APP)}>\n"]
    for ch, ev, num, cmd, deck, slot, how, light in entries():
        parts.append(f'  <control channel="{ch}" event_type="{ev}" control="{num}">\n')
        parts.append(_cmd(cmd, deck, slot, how))
        if light:
            parts.append(_cmd(cmd, deck, slot, LIGHT, kind="output"))
        parts.append("  </control>\n")
    parts.append("</midi>\n")
    return "".join(parts)


VERSION = se.PRESET_VERSION


def preset_folder():
    return os.path.join(os.path.expanduser("~"), "Music", "_Serato_", "MIDI", "Xml")


def install(name="fxbox"):
    """Write the preset where Serato looks for it. Returns (ok, plain message)."""
    folder = preset_folder()
    serato = os.path.dirname(os.path.dirname(folder))
    if not os.path.isdir(serato):
        return False, ("Couldn't find Serato's folder (Music\\_Serato_). Open Serato once, "
                       "then try again.")
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name + ".xml")
        if os.path.exists(path):          # keep whatever was there
            try:
                os.replace(path, path + ".bak")
            except OSError:
                pass
        with open(path, "w", encoding="utf-8") as f:
            f.write(build_xml())
    except OSError as e:
        return False, f"Couldn't write the Serato preset: {e}"
    return True, ("Serato preset installed. In Serato: Setup > MIDI, turn on fxbox, "
                  "pick the \"fxbox\" preset and press Load.")


if __name__ == "__main__":
    print(build_xml())
