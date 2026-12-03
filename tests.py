#!/usr/bin/env python3
"""
fxbox self-test. Runs without a sound card, MIDI or Serato.

    python tests.py

The Update button runs this on the new version before switching to it. If a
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


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def main():
    failed = 0
    t0 = time.time()
    for t in TESTS:
        try:
            t()
            print(f"  ok    {t.__name__}")
        except Exception:
            failed += 1
            print(f"  FAIL  {t.__name__}\n{traceback.format_exc()}")
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed in {time.time() - t0:.1f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
