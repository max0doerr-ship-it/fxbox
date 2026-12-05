#!/usr/bin/env python3
"""
fxbox self-test. Runs without a sound card, MIDI or Serato.

    python tests.py          the quick tests (a few seconds, what Update runs)
    python tests.py --full   everything, including rendering the demo sound

The Update button runs the quick tests on the new version before switching to it. If a
test fails, the update is undone and fxbox stays on the version that worked.
Exit code 0 = all passed.
"""

import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402

import fxbox as fx  # noqa: E402

SR = fx.SR
B = 256


def music(seconds, bpm=124.0, phase=0.0, level=1.0, seed=0):
    """The demo house beat at a given tempo, as a test 'input'."""
    db = fx.DemoBeat(SR)
    n = int(seconds * SR)
    spb = 60.0 / bpm
    beats = phase + np.arange(n) / SR / spb
    x = db.render(beats, spb) * level
    x += np.random.default_rng(seed).normal(0, 0.005, x.shape).astype(np.float32)
    return x.astype(np.float32)


def run(engine, x, each=None):
    out = []
    for i in range(0, len(x) - B + 1, B):
        if each:
            each(i // B, engine)
        out.append(engine.process(x[i:i + B]))
    return np.concatenate(out)


# ---------------------------------------------------------------------------

def test_bypass_is_untouched():
    """No pads held: the music comes out exactly as it went in."""
    x = music(3, level=0.8)
    e = fx.Engine(fx.Controls())
    y = run(e, x)
    assert np.array_equal(y, x[:len(y)]), f"max difference {np.max(np.abs(y - x[:len(y)]))}"


def test_limiter_never_clips():
    x = music(4, level=3.0)                       # far too loud on purpose
    c = fx.Controls()
    e = fx.Engine(c)
    c.hold("ECHO", True)
    y = run(e, x)
    assert np.max(np.abs(y)) <= 1.0
    assert not np.isnan(y).any()


def test_every_pad():
    """Each pad on its own: no errors, no NaN, no silence, nothing over 0 dBFS."""
    x = music(6)
    for name in fx.ALL_PADS:
        c = fx.Controls()
        e = fx.Engine(c)

        def each(i, eng, name=name):
            c.hold(name, 40 <= i < 700)
        y = run(e, x, each)
        assert not np.isnan(y).any(), name
        assert np.max(np.abs(y)) <= 1.0, name
        assert np.max(np.abs(y)) > 0.05, f"{name} went silent"


def test_knobs_extremes():
    x = music(3)
    for k in range(8):
        for v in (0.0, 1.0):
            c = fx.Controls()
            e = fx.Engine(c)
            c.knob(k, v)
            c.hold("ECHO", True)
            c.hold("ROLL", True)
            y = run(e, x)
            assert not np.isnan(y).any() and np.max(np.abs(y)) <= 1.0, (k, v)


def test_panic_combo():
    c = fx.Controls()
    c.pad(0, True, "lpd8")                      # ECHO held
    c.pad(3, True, "lpd8")                      # pad 4 ...
    c.pad(7, True, "virtual")                   # ... + pad 8 = PANIC
    assert c.snapshot() == {}, c.snapshot()
    assert c.bypass == {0, 7}
    c.pad(0, False, "lpd8")
    c.pad(0, True, "lpd8")
    assert "ECHO" in c.snapshot()
    c.knob(0, 0.2)
    assert 0 not in c.bypass


def test_panic_silences_tails():
    x = music(5)
    c = fx.Controls()
    e = fx.Engine(c)

    def each(i, eng):
        c.hold("ECHO", 20 <= i < 300)
        c.hold("REVERB", 20 <= i < 300)
        if i == 300:
            c.panic()
    y = run(e, x, each)
    after = y[310 * B:]
    dry = x[310 * B:len(y)]
    assert np.max(np.abs(after - dry)) < 1e-6, "tails still ringing after PANIC"


def test_beat_finder():
    for bpm, ph in ((124.0, 0.3), (128.0, 0.7), (120.5, 0.1)):
        e = fx.Engine(fx.Controls())
        d = fx.BeatDetector(e)
        x = music(10, bpm=bpm, phase=ph)
        run(e, x)
        d.step()
        d.step()
        assert e.detected is not None, f"{bpm}: no beat found"
        assert abs(e.detected["bpm"] - bpm) < 0.15, (bpm, e.detected["bpm"])
        run(e, music(1, bpm=bpm, phase=ph + 10 * bpm / 60, seed=3))
        true_beat = ph + e.abs / SR * bpm / 60
        err = ((e.beat - true_beat + 0.5) % 1.0 - 0.5) * 60 / bpm * 1000
        assert abs(err) < 8, f"{bpm}: {err:.1f} ms off the beat"


def test_pad_timing():
    """A hit lands at the same sample delay however late in a block it came."""
    c = fx.Controls()
    e = fx.Engine(c)
    x = np.full((B, 2), 0.5, np.float32)
    e.process(x)
    t0 = time.perf_counter()
    c.pad(3, True, "lpd8")                       # BASS KILL
    c.stamps["BASS KILL"] = t0 - 0.5 * (B / SR)  # hit half way through the block
    e.t_block = t0 - B / SR
    y = e.process(x)
    # untouched before the hit, changing after it
    assert np.allclose(y[:B // 2 - 4], 0.5, atol=1e-6)
    assert not np.allclose(y[B // 2 + 40:], 0.5, atol=1e-3)


def test_lpd8_mapping():
    """LPD8 MK2 defaults: pads notes 36-43, knobs CC 70-77 (MK1 CC 1-8 also work)."""
    c = fx.Controls()
    for i, note in enumerate(range(36, 44)):
        fx.handle_midi(c, "note_on", note=note, velocity=100, source="lpd8")
        assert fx.ALL_PADS[i] in c.snapshot(), note
        fx.handle_midi(c, "note_off", note=note, source="lpd8")
    assert c.snapshot() == {}
    for i, cc in enumerate(range(70, 78)):
        fx.handle_midi(c, "control_change", control=cc, value=127)
        assert c.knobs[i] == 1.0, cc
    for i, cc in enumerate(range(1, 9)):
        fx.handle_midi(c, "control_change", control=cc, value=0)
        assert c.knobs[i] == 0.0, cc


def test_render():
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "fxbox-selftest.wav")
    fx.render_test(path, 256)
    os.remove(path)


# ---------------------------------------------------------------------------
# Serato mode: the LPD8 drives Serato over MIDI
# ---------------------------------------------------------------------------

import serato as se  # noqa: E402


def brain(pads=None):
    c = fx.Controls(pads or se.CLASSIC_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    out = []
    b = se.Brain(c, out.append, se.Clock(bpm=120.0))
    return c, b, out


def test_serato_toggles_shared():
    """ECHO and ECHO OUT share Serato's echo: it goes off only when both are let go."""
    c, b, out = brain()
    c.pad(0, True, "lpd8")
    b.tick()
    assert out == [("note_on", 13, 0, 127), ("note_on", 13, 0, 0)], out
    out.clear()
    c.pad(4, True, "lpd8")
    c.pad(0, False, "lpd8")
    b.tick()
    assert not [m for m in out if m[2] == 0], "echo switched while ECHO OUT holds it"
    c.pad(4, False, "lpd8")
    b.tick(time.perf_counter() + 1)
    assert ("note_on", 13, 0, 127) in out and not b.state


def test_loop_pads():
    """LOOP pads: one press turns the loop on, the next press turns it off,
    whether the pad is held or tapped, on hold or toggle (lit) pads. PANIC
    (pads 4 + 8) stops it and never starts one."""
    c, b, out = brain(se.PADS)
    note = lambda n: [m for m in out if m[2] == se.TARGETS[n][1]]
    t = time.perf_counter()
    c.pad(5, True, "lpd8"); b.tick(t + 0.06)            # LOOP 2 pressed: on
    assert note("LOOP2") == [("note_on", 13, 41, 127)], out
    c.pad(5, False, "lpd8"); b.tick(t + 1.0)            # let go (even after a second): stays on
    assert len(note("LOOP2")) == 1 and b.loop_latched == "LOOP 2"
    c.pad(5, True, "lpd8"); b.tick(time.perf_counter() + 0.06)   # pressed again: off
    assert note("LOOP2")[-1] == ("note_on", 13, 41, 0), out
    c.pad(5, False, "lpd8"); b.tick()
    assert not b.state
    out.clear()
    # toggle (lit) pads: light on = press, light off = press
    fx.handle_midi(c, "note_on", note=fx.LIT_NOTES[6], velocity=100)   # LOOP 4 on
    b.tick(time.perf_counter() + 0.06)
    assert b.loop_latched == "LOOP 4" and note("LOOP4")[-1][3] == 127, out
    fx.handle_midi(c, "note_off", note=fx.LIT_NOTES[6])                 # off
    b.tick(time.perf_counter() + 0.06)
    assert b.loop_latched is None and note("LOOP4")[-1][3] == 0, out
    out.clear()
    c.pad(3, True, "lpd8"); c.pad(7, True, "virtual")   # PANIC
    b.tick(time.perf_counter() + 0.2)
    assert not out and not b.state, out


def test_snare_roll():
    """SNARE ROLL plays Sampler slot 1 on the grid at the speed its knob sets."""
    c, b, out = brain(se.PADS)
    c.knob(3, 0.5)                                       # 1/8
    c.pad(3, True, "lpd8")
    t = time.perf_counter() + 0.06
    for k in range(200):                                 # one beat at 120 = 0.5 s
        b.tick(t + k * 0.0025)
    hits = [m for m in out if m == ("note_on", 13, 50, 127)]
    assert 8 <= len(hits) <= 9, len(hits)
    assert b.labels()[3] == "snare 1/8"


def test_serato_build_rolls_shrink():
    c, b, out = brain()
    c.pad(5, True, "lpd8")                         # 8 bars = 32 beats = 16 s at 120
    t0 = c.stamp_snapshot()["BUILD"]
    rolls = []
    for i in range(0, 340):
        b.tick(t0 + i * 0.05)
        held = [k for (d, k) in b.state if k.startswith("ROLL")]
        assert len(held) == 1, held                # one roll at a time
        if not rolls or rolls[-1] != held[0]:
            rolls.append(held[0])
    assert rolls == ["ROLL4", "ROLL3", "ROLL2", "ROLL1", "ROLL0"], rolls
    assert b.cc[(0, "FX3D")] == 127
    c.pad(5, False, "lpd8")
    b.tick(t0 + 18)
    assert not b.state, b.state


def test_serato_echo_out_on_the_beat():
    c, b, out = brain()
    b.clock.anchor = 100.0                         # beats at 100.0, 100.5, 101.0 ...
    c.pad(4, True, "lpd8")
    c.stamps["ECHO OUT"] = 100.3                   # pressed 0.6 of a beat in
    b.tick(100.3)
    assert b.state == {(0, "FX1"): True}, b.state  # echo now, track still playing
    b.tick(100.49)
    assert (0, "STEM DRUMS") not in b.state
    b.tick(100.5)                                  # next beat: track cuts out
    assert all((0, "STEM " + s) in b.state for s in se.STEMS), b.state


def test_serato_panic_and_deck():
    c, b, out = brain()
    for i in (0, 1, 2, 6, 7):
        c.pad(i, True, "lpd8")
    b.tick()
    assert len(b.state) >= 5
    c.knob(5, 0.5)                                 # deck 2 knob while holding:
    b.tick()                                       # the effects stay on deck 1
    assert b.state and all(d == 0 for d, _ in b.state), b.state
    for i in (0, 1, 2, 6, 7):
        c.pad(i, False, "lpd8")
    b.tick()
    assert not b.state
    c.knob(5, 0.6)                                 # nothing held: effects follow deck 2
    b.tick()
    for i in (0, 1, 2, 6, 7):
        c.pad(i, True, "lpd8")
    b.tick()
    assert b.state and all(d == 1 for d, _ in b.state), b.state
    assert all(m[1] == 14 for m in out[-6:] if m[0] == "note_on")
    c.pad(3, True, "lpd8")
    c.pad(7, True, "virtual")                      # PANIC
    b.tick()
    assert not b.state, b.state


def test_serato_stems_layouts():
    """CC: top row = deck 1 stems, bottom row = deck 2, a hit flips
    one off and on, CC the same. NOTE: back to the FX pads."""
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    out = []
    b = se.Brain(c, out.append, se.Clock(), layout="stems")
    assert fx.pad_mode("program_change", program=6) is None       # PROG CHNG does nothing
    assert fx.pad_mode("control_change", control=fx.PAD_CCS[0]) == "cc"
    assert fx.pad_mode("note_on", note=36) == "note"
    assert fx.pad_mode("control_change", control=70) is None     # a knob
    hit = lambda i: fx.handle_midi(c, "control_change", control=fx.PAD_CCS[i], value=127)
    fx.handle_midi(c, "program_change", program=fx.PAD_PROGS[6])   # PROG CHNG: nothing
    b.tick()
    assert not b.state and not out
    hit(6)                                         # pad 7: L BASS
    b.tick()
    assert b.state == {(0, "STEM BASS"): True}, b.state
    assert out == [("note_on", 13, 32, 127), ("note_on", 13, 32, 0)], out
    b.tick()
    assert len(out) == 2
    hit(0)                                         # pad 1: R VOCALS
    b.tick()
    assert set(b.state) == {(0, "STEM BASS"), (1, "STEM VOCALS")}, b.state
    hit(6)                                         # L BASS again: back on
    b.tick()
    assert set(b.state) == {(1, "STEM VOCALS")}, b.state
    b.layout = "fx"                                # NOTE button: FX pads,
    c.pad_names = list(se.PADS)                    # the stem stays off
    c.pad(0, True, "lpd8")
    b.tick()
    assert set(b.state) == {(1, "STEM VOCALS"), (0, "FX1")}, b.state
    c.pad(0, False, "lpd8")
    b.layout = "stems"                             # CC button: a hit flips too
    c.pad_names = list(se.STEM_PADS)
    fx.handle_midi(c, "control_change", control=fx.PAD_CCS[4], value=127)
    fx.handle_midi(c, "control_change", control=fx.PAD_CCS[4], value=0)
    b.tick()
    assert (0, "STEM VOCALS") in b.state           # stays out after letting go
    fx.handle_midi(c, "control_change", control=fx.PAD_CCS[4], value=127)
    b.tick()
    assert (0, "STEM VOCALS") not in b.state
    c.panic()                                      # PANIC: every stem back
    b.tick()
    assert not b.state, b.state


def test_follows_serato_stems():
    """Serato lights the stem buttons back on fxbox's port. fxbox learns which
    way round from two of its own presses, then follows changes made in
    Serato or on the GRV6 without sending anything."""
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    out = []
    b = se.Brain(c, out.append, se.Clock(), layout="stems")
    learned = []
    b.on_learn = learned.append
    assert se.heard_from_serato(bytes([0x9D, 32, 127])) == (0, "STEM BASS", True)
    assert se.heard_from_serato(bytes([0x8E, 30, 0])) == (1, "STEM VOCALS", False)
    assert se.heard_from_serato(bytes([0x9D, 0, 127])) is None      # an FX button
    assert se.heard_from_serato(bytes([0x93, 32, 127])) is None     # another channel
    # before learning, Serato's lights change nothing
    assert not b.heard(0, "STEM DRUMS", True) and not b.state
    assert b.following() == "learning"
    hit = lambda i: fx.handle_midi(c, "control_change", control=fx.PAD_CCS[i], value=127)
    hit(6); b.tick()                               # L BASS out ...
    b.heard(0, "STEM BASS", False)                 # ... Serato's light goes off
    hit(6); b.tick()                               # back in ...
    b.heard(0, "STEM BASS", True)                  # ... light on: lit = playing
    assert learned == [False] and b.following() == "yes", learned
    out.clear()
    assert b.heard(1, "STEM DRUMS", False)         # GRV6: deck 2 drums out
    assert (1, "STEM DRUMS") in b.state and not out
    assert b.stems()[1]["DRUMS"] and not b.stems()[0]["DRUMS"]
    b.tick()
    assert not out, out                            # nothing echoed back
    hit(3); b.tick()                               # the pad brings them back
    assert out == [("note_on", 14, 33, 127), ("note_on", 14, 33, 0)], out
    assert b.heard(0, "STEM VOCALS", False)        # GRV6: deck 1 vocals out
    b.layout = "fx"                                # stays out on the effect pads
    c.pad_names = list(se.PADS)
    b.tick()
    assert (0, "STEM VOCALS") in b.state
    assert b.heard(0, "STEM VOCALS", True)         # GRV6: back in
    out.clear(); b.tick()
    assert (0, "STEM VOCALS") not in b.state and not out


def test_serato_preset():
    """The ready-made Serato preset is valid XML and maps exactly what fxbox
    sends: both decks, every FX / roll / censor / stem button."""
    import xml.dom.minidom
    import serato_preset as sp
    doc = xml.dom.minidom.parseString(sp.build_xml())
    controls = doc.getElementsByTagName("control")
    assert len(controls) == 38, len(controls)
    seen = {(c.getAttribute("channel"), c.getAttribute("event_type"), c.getAttribute("control"))
            for c in controls}
    for deck in (0, 1):
        for key, (kind, num, _, _) in se.TARGETS.items():
            if key.startswith("LVL "):
                continue                  # Serato has no MIDI command for stem levels
            ev = "Control Change" if kind == "knob" else "Note On"
            assert (str(se.CHANNELS[deck] + 1), ev, str(num)) in seen, (deck, key)
    stems = doc.getElementsByTagName("codfather_st")
    assert len(stems) == 16               # 8 buttons, each with a light
    # releases are Note On velocity 0, so Serato's Note On mappings see them
    assert se.message_for(0, "ROLL2", False) == [("note_on", 13, 12, 0)]


def test_stops_following_bad_lights():
    """If Serato's light doesn't track fxbox's own presses (e.g. it always
    sends the same value), fxbox stops following it instead of flipping."""
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    b = se.Brain(c, [].append, se.Clock(), layout="stems")
    hit = lambda i: fx.handle_midi(c, "control_change", control=fx.PAD_CCS[i], value=127)
    for _ in range(4):
        hit(6); b.tick()
        b.heard(0, "STEM BASS", True)              # always "lit", out or in
    assert b.following() == "off", b.following()
    assert not b.heard(1, "STEM DRUMS", False)     # ignored from now on
    assert (1, "STEM DRUMS") not in b.state


def test_serato_knobs_split():
    """K1-K4 = deck 1 stem levels, K5-K8 = deck 2, vocals/melody/bass/drums."""
    c, b, out = brain()
    c.knob(2, 0.2)                                 # K3: deck 1 bass
    c.knob(7, 0.6)                                 # K8: deck 2 drums
    b.tick()
    assert b.cc[(0, "LVL BASS")] == round(127 * 0.2)
    assert b.cc[(1, "LVL DRUMS")] == round(127 * 0.6)
    assert ("control_change", 13, 12, 25) in out and ("control_change", 14, 13, 76) in out, out
    assert b.deck == 1                             # last touched: deck 2

def test_lpd8_lights():
    """fxbox writes LPD8 programs in the Akai editor's exact format, and on
    program 2 (toggle pads) the stem follows the pad's light."""
    import lpd8
    factory = lpd8.program_sysex(1, lpd8.P1_NOTES, lpd8.P1_CCS, lpd8.P1_PROGS,
                                 [(255, 0, 0)] * 8, [(0, 0, 255)] * 8, False)
    assert factory[:15] == [0x47, 0x7F, 0x4C, 0x01, 0x01, 0x29, 1, 0, 0, 1, 0,
                            0x24, 0x0C, 0x00, 0x09] and len(factory) == 171
    assert factory[15:21] == [1, 127, 0, 0, 0, 0]      # "off" colour (red) comes first
    assert (lpd8.P2_NOTES, lpd8.P2_CCS, lpd8.P2_PROGS, lpd8.P1_CCS) == \
        (fx.LIT_NOTES, fx.LIT_CCS, fx.LIT_PROGS, fx.PAD_CCS)
    two = lpd8.fxbox_programs(style="programs")     # the old pair: 1 hold, 2 toggle
    assert (two[0][6], two[0][10], two[1][6], two[1][10]) == (1, 0, 2, 1)
    for style, notes, tog in (("toggle", lpd8.P2_NOTES, 1), ("hold", lpd8.P1_NOTES, 0)):
        progs = lpd8.fxbox_programs(style=style)        # the same program in slots 1 and 2
        assert [d[6] for d in progs] == [1, 2] and progs[0][7:] == progs[1][7:]
        assert progs[0][10] == tog and progs[0][11] == notes[0]
        for data in progs + lpd8.fxbox_programs(style="programs"):
            assert len(data) == 171 and all(0 <= b <= 127 for b in data)
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    b = se.Brain(c, [].append, se.Clock(), layout="stems")
    # program 2: NOTE shows effects, CC shows stems (the display follows)
    assert fx.pad_mode("note_on", note=lpd8.P2_NOTES[2]) == "note"
    assert fx.pad_mode("control_change", control=lpd8.P2_CCS[2]) == "cc"
    fx.handle_midi(c, "control_change", control=lpd8.P2_CCS[2], value=127)   # R BASS lit
    b.tick()
    assert set(b.state) == {(1, "STEM BASS")}, b.state
    c.panic()                                      # fxbox brings it back, pad still lit
    b.tick()
    fx.handle_midi(c, "control_change", control=lpd8.P2_CCS[2], value=0)     # hit: light off
    b.tick()
    assert not b.state                             # stays in, light and stem agree
    fx.handle_midi(c, "control_change", control=lpd8.P2_CCS[7], value=127)
    b.tick()
    assert set(b.state) == {(0, "STEM DRUMS")}, b.state
    # leaving CC mode: the LPD8 lets go of every pad at once -> stems untouched
    for cc in lpd8.P2_CCS:
        fx.handle_midi(c, "control_change", control=cc, value=0)
    b.tick(); time.sleep(se.STEM_WAIT + 0.02); b.tick()
    assert set(b.state) == {(0, "STEM DRUMS")}, b.state
    # one pad going dark brings its stem back (after a short wait)
    fx.handle_midi(c, "control_change", control=lpd8.P2_CCS[7], value=0)
    b.tick()
    assert set(b.state) == {(0, "STEM DRUMS")}
    time.sleep(se.STEM_WAIT + 0.02); b.tick()
    assert not b.state, b.state
    # a new song on deck 1: Serato plays all its stems again, fxbox forgets them
    fx.handle_midi(c, "control_change", control=lpd8.P2_CCS[7], value=127)  # drums out
    fx.handle_midi(c, "control_change", control=lpd8.P2_CCS[2], value=127)  # deck 2 bass out
    b.tick()
    assert b.track_loaded(0) and set(b.state) == {(1, "STEM BASS")}, b.state
    assert b.track_loaded(1) and not b.state and not b.latched
    assert not b.track_loaded(0)                   # nothing out: nothing to do
    # NOTE on program 2: an effect stays on while its pad is lit
    e = fx.Controls(se.PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    fx.handle_midi(e, "note_on", note=lpd8.P2_NOTES[0], velocity=100)
    assert e.pad_names[0] in e.held, e.held
    fx.handle_midi(e, "note_off", note=lpd8.P2_NOTES[0])
    assert not e.held
    # lit pads: 4 then 8 later = two effects; 4 and 8 hit together = PANIC
    fx.handle_midi(e, "note_on", note=lpd8.P2_NOTES[3], velocity=100)
    time.sleep(fx.LIT_PANIC + 0.05)
    fx.handle_midi(e, "note_on", note=lpd8.P2_NOTES[7], velocity=100)
    assert "SNARE ROLL" in e.held and not e.panic_at, e.held   # pad 8 = LOOP 8: a press
    fx.handle_midi(e, "note_off", note=lpd8.P2_NOTES[3])
    fx.handle_midi(e, "note_off", note=lpd8.P2_NOTES[7])
    fx.handle_midi(e, "note_on", note=lpd8.P2_NOTES[3], velocity=100)
    fx.handle_midi(e, "note_on", note=lpd8.P2_NOTES[7], velocity=100)
    assert e.panic_at and not e.held, e.held


def test_vertical_mode():
    """LPD8 turned with the pads at the top: pads 1-4 (left column) are
    deck 1's stems, K5-K8 (left) are deck 1's knobs."""
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    b = se.Brain(c, [].append, se.Clock(), layout="stems")
    fx.VERTICAL = True
    try:
        fx.handle_midi(c, "control_change", control=fx.PAD_CCS[0], value=127)
        b.tick()
        assert set(b.state) == {(0, "STEM VOCALS")}, b.state
        fx.handle_midi(c, "control_change", control=fx.KNOBS[4], value=0)
        assert c.knobs[0] == 0, c.knobs
    finally:
        fx.VERTICAL = False


def test_midi_cable():
    """fxbox's own MIDI port sends the right bytes."""
    import midicable
    assert midicable.encode(("note_on", 13, 30, 127)) == [0x9D, 30, 127]
    assert midicable.encode(("note_off", 14, 0, 0)) == [0x8E, 0, 0]
    assert midicable.encode(("control_change", 13, 12, 64)) == [0xBD, 12, 64]


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
# the slow ones: they render seconds of audio through the demo engine
SLOW = {"test_beat_finder", "test_every_pad", "test_knobs_extremes", "test_render"}


def main():
    failed = 0
    t0 = time.time()
    tests = TESTS if "--full" in sys.argv else [t for t in TESTS if t.__name__ not in SLOW]
    print(f"running {len(tests)} tests", flush=True)
    for t in tests:
        try:
            t()
            print(f"  ok    {t.__name__}", flush=True)
        except Exception:
            failed += 1
            print(f"  FAIL  {t.__name__}\n{traceback.format_exc()}", flush=True)
    print(f"{len(tests) - failed}/{len(tests)} passed in {time.time() - t0:.1f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
