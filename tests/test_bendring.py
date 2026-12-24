"""The 2D bend view: the whole-run sensor field (no Qt) and the panel (offscreen)."""
import os
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from vdt_studio.processing.bendfield import BendField, CLOSED, OPEN, STOP, Z

RING = [f"F{a}H{h}" for a in range(1, 13) for h in range(1, 5)]
NOT_USED = {f"F{a}H{h}" for a in (4, 8, 12) for h in range(1, 5)} | {f"F{a}H{h}" for a in (3, 7, 11) for h in (3, 4)}
USED = [s for s in RING if s not in NOT_USED]


def _run_data(seed=1, metres=800.0, per_m=100):
    """A pipe of `metres` m, `per_m` rows per metre, 30 working sensors; at 400 to 412 m half of the sensors close and half
    open; sensor 0 sits on its low end stop; the tool stands still for 40 s at 300 m."""
    rng = np.random.default_rng(seed)
    n = int(metres * per_m)
    m = np.arange(n) / per_m
    k = len(USED)
    X = 9000 + 300 * np.arange(k) + rng.normal(0, 60, (n, k)) + 400 * np.sin(m / 40.0)[:, None]
    bend = (m >= 400) & (m < 412)
    X[bend, : k // 2] += 700
    X[bend, k // 2:] -= 700
    X[:, 0] = 1300 + rng.normal(0, 2, n)                          # on the low end stop
    still = (m >= 300) & (m < 340)
    m = np.where(still, 300.0, m)
    return np.arange(n), m, X.astype(np.float32), n


def _field(**kw):
    counter, metres, X, n = _run_data(**kw)
    return BendField(counter, metres, X, [RING.index(s) for s in USED], 0.01, len(RING))


def test_a_half_and_half_bend_is_seen_and_ordinary_pipe_is_quiet():
    f = _field()
    i = f.bin_of(406)
    dev, st, thr = f.states(i)
    assert st[0] == STOP                                            # the sensor on its end stop is neither closed nor open
    assert (st[1:15] == CLOSED).sum() >= 12 and (st[15:] == OPEN).sum() >= 12
    nc, no = f.counts()
    assert f.is_half(nc[i], no[i]) and f.valid[i]
    for far in (150, 600, 700):
        j = f.bin_of(far)
        assert nc[j] <= 3 and no[j] <= 3
    assert f.half_share() < 5.0
    assert f.lean_percent(i) > 95
    m, c, o, half = f.best_near(398, span=10)
    assert 400 <= m <= 412 and half and c >= 12 and o >= 12
    assert any(400 <= pm <= 412 for pm, _ in f.lean_places(3))


def test_best_near_prefers_a_bin_that_is_half_and_half():
    f = _field()
    nc = np.zeros(f.nb, int)
    no = np.zeros(f.nb, int)
    nc[498], no[498] = 4, 7                  # more sensors moved here, but 4 of 11 is below 40 %: not half and half
    nc[502], no[502] = 4, 4
    f._cache[(True, Z)] = (nc, no)
    m, c, o, half = f.best_near(500.5, span=6)
    assert half and (c, o) == (4, 4) and abs(m - f.metres_of_bin(502)) < 1e-9
    nc[502] = 0                              # nothing half and half left: the bin with the most movers is named, as "not half"
    m, c, o, half = f.best_near(500.5, span=6)
    assert not half and (c, o) == (4, 7)


def test_ordinary_noise_does_not_colour_the_ring():
    f = _field(seed=3)
    nc, no = f.counts()
    ordinary = f.valid & (np.abs(np.arange(f.nb) - 406) > 30)
    assert (nc + no)[ordinary].mean() < 0.12 * len(USED)            # at 1.5 x scatter about 1 sensor in 15 by chance
    assert not (f.is_half(nc, no) & ordinary).any()


def test_the_direction_of_the_counts_can_be_flipped():
    f = _field()
    i = f.bin_of(406)
    _, st_up, _ = f.states(i, True)
    _, st_down, _ = f.states(i, False)
    assert ((st_up == CLOSED) == (st_down == OPEN)).all()
    nc_u, no_u = f.counts(True)
    nc_d, no_d = f.counts(False)
    assert (nc_u[i], no_u[i]) == (no_d[i], nc_d[i])
    assert np.allclose(f.lean_vector(i, True), -f.lean_vector(i, False))


def test_a_standing_tool_and_distance_mapping():
    f = _field()
    assert f.still[f.bin_of(300.0)] and not f.valid[f.bin_of(300.0)]
    assert not f.still[f.bin_of(500)]
    assert abs(f.metres_at(f.counter_at(123.4)) - 123.4) < 0.05


def test_the_field_needs_a_distance():
    counter, metres, X, n = _run_data()
    with pytest.raises(ValueError):
        BendField(counter, np.full(n, np.nan), X, [RING.index(s) for s in USED], 0.01, len(RING))


def _model(f):
    from vdt_studio.gui.bendring import RingModel
    ev = [SimpleNamespace(metres=406.0, verdict="bend", angle=-12.0, plane="yaw", log=7),
          SimpleNamespace(metres=100.0, verdict="jolt", angle=5.0, plane="pitch", log=2)]
    return RingModel(f, USED, RING, ev, [], "", lambda m: 7)


def test_the_panel_follows_the_pointer_and_lists_places():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from vdt_studio.gui.bendring import BendRing
    r = BendRing()
    r.show()
    r.set_model(_model(_field()))
    r.show_metres(406.0)
    assert r.last["half"] and r.last["closed"] >= 12 and r.last["open"] >= 12 and r.last["stop"] >= 1
    assert "Half closed, half open here" in r.lbl.text() and "IMU: bend, 12 deg sideways" in r.lbl.text()
    r.show_metres(600.0)
    assert not r.last["half"] and "IMU: no turn found" in r.lbl.text()
    assert r.cmb_imu.count() == 2 and "half and half at 1" in r.cmb_imu.itemText(0)            # the jolt is not listed as a bend
    assert r.cmb_imu.itemText(0).startswith("IMU bends (1)") and r.cmb_lean.itemText(0).startswith("Strongest lean")
    assert r.cmb_lean.count() >= 2
    got = []
    r.jump.connect(got.append)
    r.cmb_imu.activated.emit(1)
    assert len(got) == 1 and 400 <= got[0] <= 412
    r.show_metres(406.0)
    r.chk.setChecked(False)                                           # the other way round: closed and open swap
    assert r.last["half"] and r.last["closed"] >= 12
    r.clear("nothing")
    assert r.lbl.text() == "nothing" and not r.cmb_imu.isVisible()


def test_the_dots_share_one_pen_and_brush_per_state_and_say_their_state_when_hovered():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from vdt_studio.gui.bendring import BendRing, STATE_WORDS
    r = BendRing()
    r.show()
    r.set_model(_model(_field()))
    r.show_metres(406.0)
    pens, brushes = r.dots.data["pen"], r.dots.data["brush"]
    assert len(pens) == len(r.model.used)
    assert len({id(p) for p in pens}) <= 5 and len({id(b) for b in brushes}) <= 5      # not one new pen and brush per dot
    st, dev, noise, slot = r._tipinfo
    k_closed = int(np.nonzero(st == CLOSED)[0][0])
    tip = r._tip(0, 0, k_closed)
    assert tip.startswith(f"{r.model.used[k_closed]}  (ring slot {slot[k_closed]})") and STATE_WORDS[CLOSED] in tip
    assert f"deviation {dev[k_closed]:+,.0f} counts" in tip
    assert r._tip(0, 0, "F1H1  (ring slot 0)") == "F1H1  (ring slot 0)"             # the resting picture keeps its own texts
    assert r._tip(0, 0, None) == "" and r._tip(0, 0, 999) == ""                      # never an error from a hover
    r.clear("nothing")
    assert r._tip(0, 0, 0) == ""


@pytest.mark.parametrize("with_nan", [False, True])
def test_the_bin_medians_are_the_same_numbers_as_the_pandas_groupby_median(with_nan):
    import pandas as pd
    from vdt_studio.processing.bendfield import bin_medians
    rng = np.random.default_rng(8)
    n, k, nb = 4000, 7, 60
    b = np.sort(rng.integers(0, nb, n))
    b = b[(b != 5) & (b != 17) & (b != 59)]                                   # bins without a row stay NaN
    X = rng.integers(1000, 4000, (len(b), k)).astype(np.float32)
    X[::3] += 0.5                                                              # halves: the mean of two middle values is exact
    if with_nan:
        X[rng.random(X.shape) < 0.05] = np.nan
        X[b == 9, 2] = np.nan                                                  # a whole bin of one sensor without a value
    old = pd.DataFrame(X).groupby(b).median().reindex(range(nb)).to_numpy()
    new = bin_medians(X, b, nb)
    assert new.dtype == np.float32 and old.dtype == np.float32
    assert np.array_equal(new, old, equal_nan=True) and np.isnan(new[5]).all() and np.isnan(new[17]).all()


def test_the_panel_says_why_it_cannot_be_built():
    from vdt_studio.gui.bendring import RingUnavailable, build_model
    import pandas as pd
    prof = SimpleNamespace(sensors=RING, not_used=NOT_USED, raw={}, run_opts={})
    run = SimpleNamespace(profile=prof, columns=RING, overview=lambda cols: pd.DataFrame({"COUNTER": [0, 1]}))
    with pytest.raises(RingUnavailable) as e:
        build_model(run, None, None)
    assert "distance" in str(e.value)


def test_safe_build_never_raises():
    from vdt_studio.gui.bendring import safe_build
    import pandas as pd
    prof = SimpleNamespace(sensors=RING, not_used=NOT_USED, raw={}, run_opts={})
    run = SimpleNamespace(profile=prof, columns=RING, overview=lambda cols: pd.DataFrame({"COUNTER": [0, 1]}))
    model, text = safe_build(run, None, None)
    assert model is None and "distance" in text
    model, text = safe_build(SimpleNamespace(profile=None), None, None)       # something unexpected: a sentence, not a crash
    assert model is None and "could not be prepared" in text


def _pump(until, seconds=8.0):
    import time
    from PySide6.QtCore import QCoreApplication
    end = time.time() + seconds
    while time.time() < end and not until():
        QCoreApplication.processEvents()
        time.sleep(0.01)


def test_the_model_is_built_on_a_helper_thread_and_a_late_one_is_dropped(tmp_path, monkeypatch):
    import threading
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from vdt_studio.gui import viewer as vmod
    (tmp_path / "overview.parquet").write_bytes(b"")                  # only its presence is checked here
    model = _model(_field())
    seen = {}

    def fake(run, odo, dist):
        seen["thread"] = threading.current_thread().name
        return model, ""
    monkeypatch.setattr(vmod, "safe_build", fake)
    v = vmod.Viewer()
    v.run = SimpleNamespace(dir=str(tmp_path))
    v._ring_prepare()
    _pump(lambda: v._ring_model is not None)
    assert v._ring_model is model and v.ring.model is model
    assert seen["thread"] == "bend-ring-model"                       # not the window's own thread
    v._ring_finish(v._ring_token - 1, None, "an older build")         # arrives late: ignored
    assert v._ring_model is model
    v._ring_reset()                                                  # a new state: the old model is gone ...
    assert v._ring_model is None
    v._ring_finish(v._ring_token - 1, model, "")                      # ... and a build started before it is dropped
    assert v._ring_model is None
    v.run = None                                                     # the delayed prepare of the reset does nothing
