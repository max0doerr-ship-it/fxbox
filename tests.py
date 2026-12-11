#!/usr/bin/env python3
"""
fxbox self-test. Runs without a sound card, MIDI or Serato.

    python tests.py          the quick tests (a few seconds, what Update runs)
    python tests.py --full   everything, including rendering the demo sound

The Update button runs the quick tests on the new version before switching to it. If a
test fails, the update is undone and fxbox stays on the version that worked.
Exit code 0 = all passed.
"""

import math
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["FXBOX_TEST"] = "1"      # hub.py: don't write test noise into the real fxbox.log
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


LOOP_LAYOUT = ["ECHO", "REVERB", "ROLL", "SNARE 1/16", "LOOP 1", "LOOP 2", "LOOP 4", "LOOP 8"]


def test_loop_pads():
    """LOOP pads: one press turns the loop on, the next press turns it off,
    whether the pad is held or tapped, on hold or toggle (lit) pads. PANIC
    (pads 4 + 8) stops it and never starts one."""
    c, b, out = brain(LOOP_LAYOUT)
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
    # CC on program 1 works the same
    fx.handle_midi(c, "control_change", control=fx.PAD_CCS[6], value=127)   # LOOP 4 on
    fx.handle_midi(c, "control_change", control=fx.PAD_CCS[6], value=0)
    b.tick(time.perf_counter() + 0.06)
    assert b.loop_latched == "LOOP 4" and note("LOOP4")[-1][3] == 127, out
    fx.handle_midi(c, "control_change", control=fx.PAD_CCS[6], value=127)   # off
    b.tick(time.perf_counter() + 0.06)
    assert b.loop_latched is None and note("LOOP4")[-1][3] == 0, out
    # a loop keeps going on its deck while stem pads are used (program 2)
    c.pad(4, True, "lpd8"); c.pad(4, False, "lpd8")     # LOOP 1 on, deck 1
    b.tick(time.perf_counter() + 0.06)
    b.layout = "stems"
    fx.handle_midi(c, "control_change", control=fx.LIT_CCS[0], value=127)   # deck 2 vocals out
    b.tick(time.perf_counter() + 0.06)
    assert {(0, "LOOP1"), (1, "STEM VOCALS")} <= set(b.state), b.state
    b.layout = "fx"
    c.pad(4, True, "lpd8"); c.pad(4, False, "lpd8")     # LOOP 1 off
    b.tick(time.perf_counter() + 0.06)
    assert (0, "LOOP1") not in b.state, b.state
    out.clear()
    c.pad(3, True, "lpd8"); c.pad(7, True, "virtual")   # PANIC: stems back, no loop
    b.tick(time.perf_counter() + 0.2)
    assert not note("LOOP8") and not b.state, out


def drum_hits(presses, until, knobs=(("SNARE ROLLOUT", 0.0), ("KICK ROLLOUT", 0.0)), toggle=False):
    """Press / let go drum pads at beat times (120 BPM, beats at 100.0,
    100.5 ...): presses = [(beat, pad, down)]. -> {drum: [beats of hits]}.
    toggle: the pads tap on / tap off (4.29's default) instead of hold."""
    c, b, out = brain(se.PADS)
    if toggle:
        c.toggles, c.group_of = se.toggle_pads(se.PADS), se.pad_group
    for name, v in knobs:
        c.knob(se.KNOB_NAMES.index(name), v)
    b.clock.anchor = 100.0
    hits = {"SNARE": [], "KICK": []}
    notes = {se.TARGETS[d][1]: d for d in hits}
    presses = sorted(presses)
    t = 100.0
    while t < 100.0 + until / 2:
        beat = (t - 100.0) * 2
        while presses and presses[0][0] <= beat + 1e-9:
            _, pad, down = presses.pop(0)
            c.pad(se.PADS.index(pad), down, "lpd8")
            for k in c.stamps:             # fake times: the press, and anything it let go
                if k != "__panic__" and c.stamps[k] > 1000:
                    c.stamps[k] = t
            if down:
                c.stamps[pad] = t
        n = len(out)
        b.tick(t)
        for m in out[n:]:
            if m[0] == "note_on" and m[3] == 127 and m[2] in notes:
                hits[notes[m[2]]].append(round(beat, 2))
        t += 0.001
    return hits, out, b


def test_drum_pads_rmx():
    """RMX style: hold SNARE 1/4 and slide to 1/8, 1/16, 1/32 by hand; the
    newest pad held sets the speed, on the beat grid, as long as you play."""
    gaps = lambda h: [round(y - x, 3) for x, y in zip(h, h[1:])]
    hits, out, b = drum_hits([(0, "SNARE 1/4", True), (2, "SNARE 1/8", True),
                              (3, "SNARE 1/16", True), (3.5, "SNARE 1/32", True),
                              (4.5, "SNARE 1/4", False), (4.5, "SNARE 1/8", False),
                              (4.5, "SNARE 1/16", False), (4.5, "SNARE 1/32", False)], 6)
    h = hits["SNARE"]
    assert h[:2] == [0.0, 1.0] and h[2:4] == [2.0, 2.5], h
    assert h[4:7] == [3.0, 3.25, 3.5] and all(abs(g - 0.125) < 0.011 for g in gaps(h)[6:]), h
    assert max(h) < 4.5 and not hits["KICK"], hits
    assert b.cc[(0, "SNARE LVL")] == round(127 * 0.8)
    # back to a slower pad still held: that one plays again
    hits, _, _ = drum_hits([(0, "KICK 1/4", True), (1, "KICK 1/8", True), (2, "KICK 1/8", False),
                            (4, "KICK 1/4", False)], 5)
    assert hits["KICK"] == [0.0, 1.0, 1.5, 2.0, 3.0], hits
    # pressed late: within a quarter step it's on the beat, else the next step
    hits, _, _ = drum_hits([(0.1, "KICK 1/4", True), (1.2, "KICK 1/4", False)], 2)
    assert hits["KICK"][0] == 0.1 and hits["KICK"][1:] == [1.0], hits
    hits, _, _ = drum_hits([(0.6, "KICK 1/4", True), (1.2, "KICK 1/4", False)], 2)
    assert hits["KICK"] == [1.0], hits
    # snare and kick together
    hits, _, _ = drum_hits([(0, "KICK 1/8", True), (0, "SNARE 1/4", True)], 2)
    assert hits["KICK"] == [0.0, 0.5, 1.0, 1.5] and hits["SNARE"] == [0.0, 1.0], hits


def test_toggle_pads():
    """4.29: effect pads tap on / tap off; a second pad of the same type
    switches the first one off; HOLD pads, LOOP pads and PANIC still work."""
    tap = lambda beat, pad: [(beat, pad, True), (beat + 0.05, pad, False)]
    # tap KICK 1/4, tap KICK 1/8 (1/4 goes off), tap KICK 1/8 again: off
    hits, _, _ = drum_hits(tap(0, "KICK 1/4") + tap(2, "KICK 1/8") + tap(4, "KICK 1/8"), 6, toggle=True)
    assert hits["KICK"] == [0.0, 1.0, 2.0, 2.5, 3.0, 3.5], hits
    # a snare is another type: it plays along with the kick
    hits, _, _ = drum_hits(tap(0, "KICK 1/4") + tap(0, "SNARE 1/8") + tap(2, "KICK 1/4"), 3, toggle=True)
    assert hits["KICK"] == [0.0, 1.0] and hits["SNARE"] == [0.0, 0.5, 1.0, 1.5, 2.0, 2.5], hits

    c = fx.Controls(["ECHO", "REVERB", "ROLL", "LOOP 1", "BUILD", "KICK 1/4", "BASS KILL", "DRUMS ONLY"])
    c.toggles = se.toggle_pads(c.pad_names, [True] * 7 + [False])
    c.group_of = se.pad_group
    assert 3 not in c.toggles and 7 not in c.toggles          # LOOP: its own toggle; pad 8: HOLD
    c.pad(0, True); c.pad(0, False)
    assert "ECHO" in c.snapshot()
    c.pad(2, True); c.pad(2, False)                           # ROLL on
    c.pad(4, True); c.pad(4, False)                           # BUILD is a roll too: ROLL off
    assert set(c.snapshot()) == {"ECHO", "BUILD"}, c.snapshot()
    c.pad(7, True)                                            # HOLD pad: only while held
    assert "DRUMS ONLY" in c.snapshot()
    c.pad(7, False)
    assert "DRUMS ONLY" not in c.snapshot()
    c.pad(0, True, "web"); c.pad(0, False, "web")             # the on-screen pad switches it off too
    assert set(c.snapshot()) == {"BUILD"}
    c.pad(3, True); c.pad(3, False)                           # LOOP pads: press counted, not held
    assert "LOOP 1" in c.presses and "LOOP 1" not in c.snapshot()
    c.pad(1, True); c.pad(1, False)
    c.pad(3, True); c.pad(7, True)                            # PANIC: pads 4 + 8 together
    assert not c.snapshot() and not c.latched
    c.pad(3, False); c.pad(7, False)
    c.pad(1, True); c.pad(1, False)                           # after PANIC a tap is "on" again
    assert set(c.snapshot()) == {"REVERB"}
    c.set_pads(c.pad_names, c.toggles)                        # Customize saved: all let go
    assert not c.snapshot()

    import hub
    h = hub.Hub.__new__(hub.Hub)
    h.settings = dict(hub.DEFAULTS)
    assert h.fx_toggles() == set(range(8))                    # default: every effect pad toggles
    h.settings["fx_toggle"] = [False] * 8
    assert h.fx_toggles() == set()
    h.settings["layout"] = "stems"
    assert h._pads_now() == (list(se.STEM_PADS), set())


def test_drum_rollout_and_rate():
    """Let go: the drum keeps rolling at its speed and fades out over the
    ROLLOUT knob (2 beats here). RATE doubles or halves the pad's speed.
    PANIC stops a roll-out dead."""
    hits, out, b = drum_hits([(0, "KICK 1/8", True), (1, "KICK 1/8", False)], 5,
                             knobs=[("KICK ROLLOUT", 0.6)])
    h = hits["KICK"]
    assert h[:3] == [0.0, 0.5, 1.0] and 2.5 <= h[-1] < 3.0, h      # rolls out for 2 beats
    lv = [m[3] for m in out if m[0] == "control_change" and m[2] == 51]
    assert lv[-1] == round(127 * 0.8) and min(lv) < 20, lv       # faded down, then back
    hits, _, _ = drum_hits([(0, "SNARE 1/4", True), (2, "SNARE 1/4", False)], 3,
                           knobs=[("SNARE RATE", 1.0), ("SNARE ROLLOUT", 0.0)])
    assert hits["SNARE"] == [0.0, 1.0], hits     # 4.21: the pad's own speed, RATE not touched
    hits, _, _ = drum_hits([(0, "SNARE 1/8", True), (2, "SNARE 1/8", False)], 3,
                           knobs=[("SNARE RATE", 0.0), ("SNARE ROLLOUT", 0.0)])
    assert hits["SNARE"] == [0.0, 0.5, 1.0, 1.5], hits           # same: RATE wasn't moved
    # 4.28: turning RATE steps between locked speeds, always on the grid
    c, b, out = brain(se.PADS)
    for n, v in (("SNARE ROLLOUT", 0.0), ("SNARE RATE", 0.5)):
        c.knob(se.KNOB_NAMES.index(n), v)
    b.clock.anchor = 100.0
    c.pad(5, True, "lpd8"); c.stamps["SNARE 1/8"] = 100.0      # 1/8 = every 0.5 beat
    hits, t = [], 100.0
    while t < 104.0:                                            # 8 beats at 120
        beat = (t - 100.0) * 2
        if 1.0 <= beat < 1.6:                                   # turning the knob up one step
            c.knob(se.KNOB_NAMES.index("SNARE RATE"), 0.5 + (beat - 1.0) * 0.4)
        n = len(out); b.tick(t)
        hits += [round(beat, 3) for m in out[n:] if m == ("note_on", 13, 50, 127)]
        t += 0.001
    late = [h for h in hits if h >= 4.0]
    assert all(abs(h * 4 - round(h * 4)) < 0.01 for h in hits), hits    # never off the grid
    assert all(abs((y - x) - 0.25) < 0.01 for x, y in zip(late, late[1:])), late   # one step up: x2 = 1/16
    # PANIC during a roll-out: no more hits
    c, b, out = brain(se.PADS)
    b.clock.anchor = 100.0
    c.pad(0, True, "lpd8"); c.stamps["KICK 1/4"] = 100.0
    b.tick(100.0); c.pad(0, False, "lpd8"); b.tick(100.01)
    assert b.rollout
    c.panic(); b.tick(100.02); out.clear()
    for k in range(200):
        b.tick(100.02 + k * 0.01)
    assert not [m for m in out if m[2] == 51 and m[0] == "note_on"], out


def test_volume_glides():
    """A fast volume knob move glides: many small steps, never one jump."""
    c, b, out = brain(se.PADS)
    i = se.KNOB_NAMES.index("SNARE VOLUME")
    c.knob(i, 1.0)
    c.pad(4, True, "lpd8")                      # play the snare once
    c.stamps[se.PADS[4]] = 100.0                # on the test's clock (Windows' perf_counter is big)
    b.tick(100.0)
    c.pad(4, False, "lpd8")
    b.tick(100.001)
    out.clear()
    c.knob(i, 0.0)
    for k in range(60):
        b.tick(100.0 + k * 0.005)
    lv = [m[3] for m in out if m[0] == "control_change" and m[2] == 50]
    assert lv[-1] == 0 and len(lv) >= 5, lv
    assert max(abs(x - y) for x, y in zip([127] + lv, lv)) < 40, lv


def test_drum_volume_knobs():
    c, b, out = brain(se.PADS)
    c.knob(se.KNOB_NAMES.index("KICK VOLUME"), 0.5)
    c.pad(0, True, "lpd8")
    b.tick(time.perf_counter() + 0.01)
    assert b.cc[(0, "KICK LVL")] == round(127 * 0.5)
    assert ("control_change", 13, 51, 64) in out, out


def test_panic_only_together():
    """PANIC needs pads 4 + 8 hit together; holding pad 8 (SNARE 1/32) and
    hitting pad 4 (KICK 1/32) later is just playing. PANIC never fires a snare."""
    c, b, out = brain(se.PADS)
    t = time.perf_counter()
    c.pad(3, True, "lpd8"); c.pad(7, True, "virtual")
    for k in range(40):
        b.tick(t + k * 0.005)
    assert not [m for m in out if m[2] == se.TARGETS["SNARE"][1]], out
    assert c.panic_at
    c.pad(3, False, "lpd8"); c.pad(7, False, "virtual")
    c2, b2, out2 = brain(se.PADS)
    c2.pad(7, True, "lpd8")
    time.sleep(fx.PANIC_WINDOW + 0.05)
    c2.pad(3, True, "lpd8")
    assert not c2.panic_at and {"SNARE 1/32", "KICK 1/32"} <= set(c2.snapshot())


def test_settings_migrate():
    """4.14's saved defaults (pads + colours saved by Customize) become 4.15's drums."""
    import hub
    s = dict(hub.DEFAULTS, fx_pads=list(hub.OLD_DEFAULT_PADS), lights_done=6,
             colours={"fx_rest": list(hub.OLD_DEFAULT_FX_REST), "stem_rest": ["#123456"] * 8})
    s = hub.migrate(s)
    assert s["fx_pads"] is None and s["lights_done"] is False and s["migrated"] == 22
    assert s["colours"]["fx_rest"][4] != "#006e32" and s["colours"]["stem_rest"] == ["#123456"] * 8
    mine = dict(hub.DEFAULTS, fx_pads=["ECHO"] * 8)
    assert hub.migrate(mine)["fx_pads"] == ["ECHO"] * 8          # changed by hand: kept
    s["fx_pads"] = list(hub.OLD_DEFAULT_PADS)
    assert hub.migrate(s)["fx_pads"] == hub.OLD_DEFAULT_PADS      # only once
    # 4.22: 4.15's default pads and pad 4's blue move to KICK 1/32
    old = dict(hub.DEFAULTS, migrated=15, colours={"fx_rest": ["#460000"] * 3 + ["#002878"] + ["#3c2300"] * 4},
               fx_pads=["KICK 1/4", "KICK 1/8", "KICK 1/16", "ECHO OUT",
                        "SNARE 1/4", "SNARE 1/8", "SNARE 1/16", "SNARE 1/32"])
    old = hub.migrate(old)
    assert old["fx_pads"] is None and old["colours"]["fx_rest"][3] != "#002878" and old["migrated"] == 22
    assert se.PADS[3] == "KICK 1/32"


def test_old_pads_carry_over():
    assert all(se.OLD_PADS[n] in se.ACTIONS for n in se.OLD_PADS)
    assert all(n in se.ACTIONS for n in se.PADS)


def test_knob_labels():
    c, b, out = brain(se.PADS)
    c.knob(3, 0.9)
    lab = b.labels()
    assert lab[0] == "80%" and lab[3] == "deck 2" and lab[7] == "original", lab
    assert lab[1] == "x1" and lab[2] == "2 beats", lab
    c.knob(1, 1.0); c.knob(2, 0.0)
    assert b.labels()[1:3] == ["x4", "off"], b.labels()
    c.knob(1, 0.7)
    assert b.labels()[1] == "x2", b.labels()                  # 4.28: locked steps
    assert [se.drum_mult(v) for v in (0.0, 0.25, 0.45, 0.5, 0.55, 0.75, 1.0)] == \
        [0.25, 0.5, 1.0, 1.0, 1.0, 2.0, 4.0]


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
    c.knob(3, 0.9)                                 # FX DECK (K4) to deck 2 while holding:
    b.tick()                                       # the effects stay on deck 1
    assert b.state and all(d == 0 for d, _ in b.state), b.state
    for i in (0, 1, 2, 6, 7):
        c.pad(i, False, "lpd8")
    b.tick()
    assert not b.state
    c.knob(3, 0.8)                                 # nothing held: effects follow deck 2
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
    """Program 2 (toggle pads): top row = deck 1 stems, bottom row = deck 2.
    A pad lit = that stem out, NOTE or CC. Program 1 = the FX pads."""
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    out = []
    b = se.Brain(c, out.append, se.Clock(), layout="stems")
    assert fx.pad_mode("program_change", program=6) is None       # PROG CHNG does nothing
    assert fx.pad_mode("control_change", control=fx.LIT_CCS[0]) == "cc"
    assert fx.pad_mode("note_on", note=36) == "note"
    assert fx.pad_mode("control_change", control=70) is None     # a knob
    lit = {}
    def hit(i):                                    # the LPD8 toggles the pad's light
        lit[i] = not lit.get(i)
        fx.handle_midi(c, "control_change", control=fx.LIT_CCS[i], value=127 if lit[i] else 0)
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
    time.sleep(se.STEM_WAIT + 0.02); b.tick()
    assert set(b.state) == {(1, "STEM VOCALS")}, b.state
    b.layout = "fx"                                # program 1: FX pads,
    c.pad_names = list(LOOP_LAYOUT)                # the stem stays off
    c.pad(0, True, "lpd8")
    b.tick()
    assert set(b.state) == {(1, "STEM VOCALS"), (0, "FX1")}, b.state
    c.pad(0, False, "lpd8")
    hit(0)                                         # a program 2 pad on the FX screen still works
    time.sleep(se.STEM_WAIT + 0.02); b.tick()
    assert (1, "STEM VOCALS") not in b.state, b.state
    # releases are Note On velocity 0, so Serato's Note On mappings see them
    assert se.message_for(0, "ROLL2", False) == [("note_on", 13, 12, 0)]
    assert se.heard_from_serato(bytes([0x9D, 32, 127])) == (0, "STEM BASS", True)
    assert se.heard_from_serato(bytes([0x8E, 30, 0])) == (1, "STEM VOCALS", False)
    assert se.heard_from_serato(bytes([0x9D, 0, 127])) is None      # an FX button
    assert se.heard_from_serato(bytes([0x93, 32, 127])) is None     # another channel


def test_serato_preset():
    """The ready-made Serato preset is valid XML and maps exactly what fxbox
    sends: both decks, every FX / roll / censor / stem button."""
    import xml.dom.minidom
    import serato_preset as sp
    doc = xml.dom.minidom.parseString(sp.build_xml())
    controls = doc.getElementsByTagName("control")
    assert len(controls) == 48, len(controls)      # 4.22: + key up / down on both decks
    seen = {(c.getAttribute("channel"), c.getAttribute("event_type"), c.getAttribute("control"))
            for c in controls}
    for deck in (0, 1):
        for key, (kind, num, _, _) in se.TARGETS.items():
            if key.startswith("LVL "):
                continue                  # Serato has no MIDI command for stem levels
            ev = "Control Change" if kind == "knob" else "Note On"
            assert (str(se.CHANNELS[deck] + 1), ev, str(num)) in seen, (deck, key)
    for tag, slot in (("sample_player_slot_play", "1"), ("sample_player_slot_level", "1")):
        el = [e for e in doc.getElementsByTagName(tag) if e.getAttribute("deck_id") == slot][0]
        assert el.getAttribute("deck_set") == "Sample Player" and el.getAttribute("slot_id") == "0"
    stems = doc.getElementsByTagName("codfather_st")
    assert len(stems) == 16               # 8 buttons, each with a light
    # releases are Note On velocity 0, so Serato's Note On mappings see them
    assert se.message_for(0, "ROLL2", False) == [("note_on", 13, 12, 0)]


def test_serato_knobs_split():
    """Stem knobs (a knob job in Customize): L = deck 1, R = deck 2."""
    c = fx.Controls(se.CLASSIC_PADS, se.STEM_KNOBS, [1.0] * 8)
    out = []
    b = se.Brain(c, out.append, se.Clock(bpm=120.0))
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
    cols = lpd8.default_colours(); cols["stem_rest"][0] = "#123456"
    v = lpd8.fxbox_programs(cols, vertical=True)[1]   # pads at top: job 0 is physical pad 5
    assert v[11 + 4 * 16 + 4: 11 + 4 * 16 + 10] == lpd8._rgb((0x12, 0x34, 0x56))
    two = lpd8.fxbox_programs()                     # 1 = hold effects, 2 = toggle stems
    assert (two[0][6], two[0][10], two[1][6], two[1][10]) == (1, 0, 2, 1)
    for data in two:
        assert len(data) == 171 and all(0 <= b <= 127 for b in data)
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    b = se.Brain(c, [].append, se.Clock(), layout="stems")
    # program 1 = effects, program 2 = stems, NOTE or CC (the display follows)
    assert fx.pad_mode("note_on", note=lpd8.P1_NOTES[2]) == "note"
    assert fx.pad_mode("control_change", control=lpd8.P1_CCS[2]) == "note"
    assert fx.pad_mode("note_on", note=lpd8.P2_NOTES[2]) == "cc"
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
    assert b.track_loaded(0, keep=False) and set(b.state) == {(1, "STEM BASS")}, b.state
    assert b.track_loaded(1, keep=True) and not b.state     # keep: Serato reset it ...
    b.tick()
    assert set(b.state) == {(1, "STEM BASS")}     # ... fxbox switches it out again
    assert b.track_loaded(1, keep=False) and not b.state and not b.latched
    assert not b.track_loaded(0)                   # nothing out: nothing to do
    # NOTE on program 2: stems too (lit = out)
    fx.handle_midi(c, "note_on", note=lpd8.P2_NOTES[1], velocity=100)    # R MELODY lit
    b.tick()
    assert set(b.state) == {(1, "STEM MELODY")}, b.state
    # CC on program 1: effects, held like NOTE
    e = fx.Controls(se.PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    fx.handle_midi(e, "control_change", control=lpd8.P1_CCS[0], value=127)
    assert e.pad_names[0] in e.held, e.held
    fx.handle_midi(e, "control_change", control=lpd8.P1_CCS[0], value=0)
    assert not e.held


def test_fast_playing():
    """Hitting pads fast never flips the screen or sets off PANIC, and
    releases never switch anything: only a hit on the other program does."""
    import collections, types
    import hub
    hub.fx, hub.se = fx, se
    lays = []
    c = fx.Controls(se.PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    b = se.Brain(c, [].append, se.Clock(), layout="fx")
    m = hub.Midi.__new__(hub.Midi)
    m.hub = types.SimpleNamespace(controls=c, brain=b, set_layout=lays.append,
                                  wake_on_pad=lambda: None)
    m.log = collections.deque(maxlen=40)
    for notes in (fx.PADS, fx.PAD_CCS):
        for k in range(200):
            n = notes[[0, 1, 2, 4, 5, 6, 7][k % 7]]
            if notes is fx.PADS:
                m.message("LPD8", "note_on", note=n, velocity=100)
                m.message("LPD8", "note_off", note=n)
            else:
                m.message("LPD8", "control_change", control=n, value=127)
                m.message("LPD8", "control_change", control=n, value=0)
            b.tick()
    assert set(lays) == {"fx"} and not c.panic_at, (set(lays), c.panic_at)
    m.message("LPD8", "note_off", note=fx.PADS[0])   # a program 1 release: nothing
    assert lays[-1] == "fx"
    m.message("LPD8", "control_change", control=fx.LIT_CCS[0], value=0)   # any program 2 hit
    assert lays[-1] == "stems", lays[-3:]


def test_vertical_mode():
    """LPD8 turned with the pads at the top: pads 1-4 (left column) are
    deck 1's stems, K5-K8 (left) are deck 1's knobs."""
    c = fx.Controls(se.STEM_PADS, se.KNOB_NAMES, se.KNOB_DEFAULTS)
    b = se.Brain(c, [].append, se.Clock(), layout="stems")
    fx.VERTICAL = True
    try:
        fx.handle_midi(c, "control_change", control=fx.LIT_CCS[0], value=127)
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


def test_build_sweep_sounds_right():
    """4.19: BUILD's roll steps land on bar lines from the beat it started on,
    the riser climbs slowly then fast, and a second build starts quiet (its
    amount is set before the FX switches on, never the last build's 127)."""
    assert [se.build_roll(b) for b in (0, 15.9, 16, 24, 28, 30, 31.9)] == \
        [1.0, 1.0, 1/2, 1/4, 1/8, 1/16, 1/16]
    assert se.build_depth(0) < 0.1 and se.build_depth(0.5) < 0.3 and se.build_depth(1) == 1.0
    assert all(se.build_depth(a) < se.build_depth(a + 0.1) for a in (0, 0.3, 0.6, 0.85))
    assert se.rollout_gain(0) == 1.0 and se.rollout_gain(1) < 1e-9 and se.rollout_gain(0.2) > 0.85
    c, b, out = brain()
    b.clock.anchor = 50000.0                      # beats every 0.5 s from here (Windows-sized clock)
    c.pad(5, True, "lpd8")
    c.stamps["BUILD"] = 50000.05                  # a touch after a beat: counts as on it
    b.tick(50000.05)
    assert b.started["BUILD"][1] == 50000.0, b.started
    b.tick(50000.0 + 8.0)                         # 16 beats in: exactly the bar line
    assert (0, "ROLL3") in b.state, b.state       # 1/2 beat roll
    b.tick(50000.0 + 17.0)
    assert b.cc[(0, "FX3D")] == 127
    c.pad(5, False, "lpd8")
    out.clear()
    b.tick(50000.0 + 17.5)
    assert (0, "FX3") not in b.state and b.cc[(0, "FX3D")] == 0, out   # riser back down
    c.pad(5, True, "lpd8")
    c.stamps["BUILD"] = 50000.0 + 18.0
    out.clear()
    b.tick(50000.0 + 18.0)
    fx3_on = out.index(("note_on", 13, 2, 127))
    depth = [m for m in out if m[0] == "control_change" and m[2] == 2]
    assert not depth or out.index(depth[0]) < fx3_on, out
    assert b.cc[(0, "FX3D")] < 20


def test_brain_survives_errors():
    """A tick that fails is logged once and fxbox keeps going."""
    c, b, out = brain()
    calls = []

    def bad(now=None):
        calls.append(1)
        raise ValueError("boom")
    b.tick = bad
    b.run()
    time.sleep(0.3)
    b.stop.set()
    assert len(calls) >= 2 and b.last_error and "boom" in b.last_error[1] and b.fails >= 2


def test_hub_settings_are_checked():
    """Bad values from the page are ignored, never a crash."""
    import hub
    try:
        hub.Hub._clean("manual_bpm", "abc")
        raise AssertionError("bad BPM accepted")
    except ValueError:
        pass
    assert hub.Hub._clean("manual_bpm", 400) is hub._SKIP
    assert hub.Hub._clean("sync_nudge", "200") == 80
    assert hub.Hub._clean("tempo", "fast") is hub._SKIP
    assert hub.missing_packages() is not None


def test_pad_wakes_a_stopped_fxbox():
    """4.19: hitting a pad while fxbox is stopped starts it again (not while updating)."""
    import hub
    h = hub.Hub.__new__(hub.Hub)
    started = []
    h.want_running, h.upd, h.cable_msg = False, None, None
    h.start = lambda: started.append(1)
    h.wake_on_pad()
    time.sleep(0.05)
    assert started == [1] and "started it again" in h.cable_msg["text"]
    h.upd = {"step": "check"}
    h.wake_on_pad()
    h.want_running, h.upd = True, None
    h.wake_on_pad()
    time.sleep(0.05)
    assert started == [1]


def test_drum_keeps_rolling_while_riding_volume():
    """4.21: let go of a drum pad while turning its VOLUME knob: it keeps
    rolling for as long as the knob moves, then the roll-out (or a dead
    stop with ROLLOUT off) starts from there."""
    for rollout, last_hit in ((0.0, (3.9, 4.6)), (0.6, (5.4, 6.6))):
        c, b, out = brain(se.PADS)
        c.knob(se.KNOB_NAMES.index("KICK ROLLOUT"), rollout)
        b.clock.anchor = 100.0
        k = se.KNOB_NAMES.index("KICK VOLUME")
        hits, t = [], 100.0
        while t < 100.0 + 5.0:                          # 10 beats at 120
            beat = (t - 100.0) * 2
            if beat < 1 and "KICK 1/4" not in c.snapshot() and not hits:
                c.pad(se.PADS.index("KICK 1/4"), True, "lpd8"); c.stamps["KICK 1/4"] = t
            if 1 <= beat and "KICK 1/4" in c.snapshot():
                c.pad(se.PADS.index("KICK 1/4"), False, "lpd8")
            if 0.9 <= beat < 4.0:                       # riding the volume up and down
                c.knob(k, 0.5 + 0.3 * math.sin(beat * 3))
            n = len(out); b.tick(t)
            hits += [round(beat, 2) for m in out[n:] if m == ("note_on", 13, 51, 127)]
            t += 0.002
        assert hits[:4] == [0.0, 1.0, 2.0, 3.0], (rollout, hits)   # kept rolling while riding
        assert last_hit[0] <= hits[-1] < last_hit[1], (rollout, hits)


def test_rate_knob_only_counts_when_moved():
    """4.21: a pad plays its own speed even with RATE turned; moving RATE
    during the roll changes it; the next press is back to the pad's speed."""
    c, b, out = brain(se.PADS)
    k = se.KNOB_NAMES.index("SNARE RATE")
    c.knob(k, 0.0)                                  # left all the way down from before
    c.knob(se.KNOB_NAMES.index("SNARE ROLLOUT"), 0.0)
    b.clock.anchor = 100.0
    hits, t = [], 100.0
    pad = se.PADS.index("SNARE 1/4")
    while t < 100.0 + 6.0:                          # 12 beats at 120
        beat = (t - 100.0) * 2
        if beat < 4 and pad not in [i for (_, i) in c.owners]:
            c.pad(pad, True, "lpd8"); c.stamps["SNARE 1/4"] = t
        if 2.0 <= beat < 2.01:
            c.knob(k, 0.5)                          # turned up by half: now x2 (4.24: relative)
        if 6 <= beat < 7 and pad in [i for (_, i) in c.owners]:
            c.pad(pad, False, "lpd8")               # let go
        if 8 <= beat and pad not in [i for (_, i) in c.owners] and not any(h >= 8 for h in hits):
            c.pad(pad, True, "lpd8"); c.stamps["SNARE 1/4"] = t   # new press
        n = len(out); b.tick(t)
        hits += [round(beat, 2) for m in out[n:] if m == ("note_on", 13, 50, 127)]
        t += 0.002
    first, second = [h for h in hits if h < 6], [h for h in hits if h >= 8]
    assert first[:3] == [0.0, 1.0, 2.0] and 4.5 in first, hits          # x1, then x2 after the move
    assert second[:3] == [8.0, 9.0, 10.0], hits                         # new press: the pad's speed again


def test_key_knob():
    """4.22: K8 KEY shifts the effects deck's key a semitone per step, only
    when moved; PANIC and a new song put it back."""
    c, b, out = brain(se.PADS)
    k = se.KNOB_NAMES.index("KEY")
    b.tick()
    assert not out                                   # sitting there: nothing sent
    c.knob(k, 1.0); b.tick()                         # all the way up: +6
    ups = [m for m in out if m[2] == 61 and m[3] == 127]
    assert len(ups) == 6 and all(m[1] == 13 for m in ups) and b.labels()[k] == "+6", out
    out.clear(); c.knob(k, 64 / 127); b.tick()       # back to the middle
    assert len([m for m in out if m[2] == 60 and m[3] == 127]) == 6 and b.key_now[0] == 0
    assert se.key_steps(64 / 127) == 0 and se.key_steps(0.0) == -6 and se.key_steps(0.6) == 1
    c.knob(k, 0.7); b.tick(); out.clear()
    c.panic(); b.tick()
    assert b.key_now == {0: 0, 1: 0} and [m for m in out if m[2] == 60]
    import serato_preset
    assert 'static_value="Up"' in serato_preset.build_xml() and "key_shift" in serato_preset.build_xml()


def test_update_frees_tagged_samples():
    """4.23: Serato tags samples/*.wav; Update puts the shipped file back
    (keeping a copy) instead of refusing to update."""
    import shutil, subprocess, tempfile
    import hub
    if shutil.which("git") is None:
        return
    d = tempfile.mkdtemp()
    try:
        run = lambda *a: subprocess.run(["git", *a], cwd=d, capture_output=True, check=True)
        run("init", "-q"); run("config", "user.email", "t@t"); run("config", "user.name", "t")
        os.makedirs(os.path.join(d, "samples"))
        with open(os.path.join(d, "samples", "k.wav"), "wb") as f:
            f.write(b"RIFFshipped")
        run("add", "-A"); run("commit", "-qm", "x")
        with open(os.path.join(d, "samples", "k.wav"), "ab") as f:
            f.write(b"serato tags")
        old = hub.HERE
        hub.HERE = d
        try:
            hub.free_samples()
        finally:
            hub.HERE = old
        assert open(os.path.join(d, "samples", "k.wav"), "rb").read() == b"RIFFshipped"
        assert open(os.path.join(d, "samples", "before update", "k.wav"), "rb").read().endswith(b"serato tags")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_rate_knob_is_relative():
    """4.24: RATE counts from where the knob sat when the roll started:
    a knob left low still speeds the roll up when turned up a bit."""
    c, b, out = brain(se.PADS)
    k = se.KNOB_NAMES.index("SNARE RATE")
    c.knob(k, 0.1)                                  # left way down
    c.knob(se.KNOB_NAMES.index("SNARE ROLLOUT"), 0.0)
    b.clock.anchor = 100.0
    pad = se.PADS.index("SNARE 1/4")
    c.pad(pad, True, "lpd8"); c.stamps["SNARE 1/4"] = 100.0
    hits, t = [], 100.0
    while t < 103.0:                                # 6 beats at 120
        beat = (t - 100.0) * 2
        if 1.0 <= beat < 1.01:
            c.knob(k, 0.1 + 0.48)                   # turned UP by about half the knob
        n = len(out); b.tick(t)
        hits += [round(beat, 2) for m in out[n:] if m == ("note_on", 13, 50, 127)]
        t += 0.002
    late = [h for h in hits if h >= 3]
    assert hits[:2] == [0.0, 1.0] and len(late) >= 5, hits    # faster (x2), not slower


def test_knob_flicker_leaves_pads_alone():
    """4.25: a knob flickering by a step (a hand resting on it) neither
    changes a roll's speed nor keeps a let-go drum rolling."""
    c, b, out = brain(se.PADS)
    c.knob(se.KNOB_NAMES.index("KICK ROLLOUT"), 0.0)
    kv, kr = se.KNOB_NAMES.index("KICK VOLUME"), se.KNOB_NAMES.index("KICK RATE")
    b.clock.anchor = 100.0
    pad = se.PADS.index("KICK 1/4")
    c.pad(pad, True, "lpd8"); c.stamps["KICK 1/4"] = 100.0
    hits, t, step = [], 100.0, 0
    while t < 104.0:                                # 8 beats at 120
        beat = (t - 100.0) * 2
        step += 1
        flick = (step // 20) % 2 / 127              # +-1 step, all the time
        c.knob(kv, 0.8 + flick); c.knob(kr, 0.5 + flick)
        if beat >= 2 and pad in [i for (_, i) in c.owners]:
            c.pad(pad, False, "lpd8")
        n = len(out); b.tick(t)
        hits += [round(beat, 2) for m in out[n:] if m == ("note_on", 13, 51, 127)]
        t += 0.002
    assert hits == [0.0, 1.0, 2.0] or hits == [0.0, 1.0], hits     # on the beat, stops after letting go


def test_no_double_hits_when_turning_rate():
    """4.25: Max heard 1/4 and 1/8 rolls play twice ("samples playing
    twice"). Turning RATE and letting go made the roll snap back onto the
    beat with a hit right on top of the last one. Every turn of the knob,
    at any moment, must leave hits at least half a step apart."""
    for pad_name in ("SNARE 1/4", "SNARE 1/8"):
        step_len = se.DRUM_PADS[pad_name][1]
        for target in (0.0, 0.2, 0.6, 0.8, 1.0):
            for start in (1.0, 1.37, 1.88):
                c, b, out = brain(se.PADS)
                b.clock.anchor = 50000.0
                kr = se.KNOB_NAMES.index("SNARE RATE")
                c.knob(kr, 0.5)
                pad = se.PADS.index(pad_name)
                c.pad(pad, True, "lpd8"); c.stamps[pad_name] = 50000.0
                hits, t = [], 50000.0
                while t < 50004.0:                       # 8 beats at 120
                    beat = (t - 50000.0) * 2
                    if beat >= start:                    # a half-second turn
                        c.knob(kr, 0.5 + (target - 0.5) * min(1.0, (beat - start) / 0.9))
                    n = len(out); b.tick(t)
                    hits += [beat for m in out[n:] if m == ("note_on", 13, 50, 127)]
                    t += 0.002
                gaps = [y - x for x, y in zip(hits, hits[1:])]
                assert min(gaps) > 0.9 * step_len / 4, (pad_name, target, start, hits)
                assert all(abs(h * 8 - round(h * 8)) < 0.03 for h in hits), hits   # 4.28: on the grid


def test_quit_closes_only_fxbox_windows():
    """4.26: Quit closes fxbox's own app window, never a normal browser
    window that has fxbox open in a tab."""
    import hub
    ok = hub.is_app_window
    assert ok("fxbox", "Chrome_WidgetWin_1")
    assert ok("fxbox cheat sheet", "Chrome_WidgetWin_1")
    assert not ok("fxbox - Personal - Microsoft Edge", "Chrome_WidgetWin_1")
    assert not ok("fxbox and 3 more pages - Microsoft Edge", "Chrome_WidgetWin_1")
    assert not ok("fxbox - Google Chrome", "Chrome_WidgetWin_1")
    assert not ok("YouTube", "Chrome_WidgetWin_1")
    assert not ok("fxbox", "Notepad")
    assert hub.close_app_windows() == 0 or os.name == "nt"


def test_linked_hits_go_early_for_serato():
    """4.26: with Link, hits leave LINK_AHEAD early (Serato plays a Sampler
    hit an audio buffer after the note), so they land with the music."""
    class FakeLink:
        def peers(self): return 1
        def tempo_beat(self): return 120.0, 8.0
    ck = se.Clock(link=FakeLink(), bpm=120.0)
    ck.pref = "auto"
    if not ck.linked():
        return
    now = time.perf_counter()
    _, beat = ck.bpm_beat(now)
    assert abs(beat - (8.0 + se.LINK_AHEAD * 2)) < 0.01, beat


def test_late_press_isnt_a_late_hit():
    """4.26: a 1/4 pad pressed well after the beat waits for the next beat
    instead of firing a clearly late first hit."""
    for late, first in ((0.03, 0.06), (0.09, 1.0)):     # seconds late -> first hit (beats)
        c, b, out = brain(se.PADS)
        b.clock.anchor = 50000.0
        t0 = 50000.0 + late
        pad = se.PADS.index("KICK 1/4")
        c.pad(pad, True, "lpd8"); c.stamps["KICK 1/4"] = t0
        t, hits = t0, []
        while t < 50001.5:
            n = len(out); b.tick(t)
            hits += [(t - 50000.0) * 2 for m in out[n:] if m == ("note_on", 13, 51, 127)]
            t += 0.002
        assert hits and abs(hits[0] - first) < 0.02, (late, hits)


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
