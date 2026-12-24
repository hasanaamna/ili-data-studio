"""Run model: events found on the whole run by odometer distance, the odometer-table distance method, the pipe book tally."""
import json
import os

import numpy as np
import pandas as pd
import pytest

from vdt_studio.features.pipebook import Pipebook, parse_degrees
from vdt_studio.model import events as ev
from vdt_studio.model.runmodel import NotBuilt, RunModel
from vdt_studio.motion import builder
from vdt_studio.processing.distance import DistanceModel
from vdt_studio.profiles import profile as prof
from vdt_studio.stitch.stitcher import stitch_run
import make_sample_run

BUILTIN = prof.BUILTIN_DIR
rng = np.random.default_rng(7)


def line(turns, length=300.0, step=0.1, noise=0.25):
    """Metres and heading (deg) of a tool that moves 1 m/s along a line; turns = [(metres, degrees, over metres)]."""
    m = np.arange(0.0, length, step)
    h = np.zeros_like(m)
    for at, deg, over in turns:
        h += deg * np.clip((m - (at - over / 2)) / over, 0, 1)
    return m, h + rng.normal(0, noise, len(m))


def bends_of(m, yaw, pitch=None, stops=()):
    pitch = np.zeros_like(yaw) if pitch is None else pitch
    c = (m * 1000).astype(int)
    return ev.find_bends(m, yaw, pitch, c, np.full(len(m), 7), stops)


# ------------------------------------------------------------------------------------------------ heading events
def test_a_bend_is_found_where_it_is_with_its_angle():
    m, yaw = line([(120.0, 10.0, 6.0)])
    found = [b for b in bends_of(m, yaw) if b.verdict == "bend"]
    assert len(found) == 1
    assert found[0].metres == pytest.approx(120.0, abs=3.0) and found[0].angle == pytest.approx(10.0, abs=1.5)
    assert found[0].plane == "yaw" and found[0].log == 7


def test_up_and_down_turns_are_found_in_pitch_and_a_straight_pipe_has_none():
    m, yaw = line([])
    assert bends_of(m, yaw) == []
    m, pitch = line([(80.0, -8.0, 5.0)])
    b = bends_of(m, np.zeros_like(m), pitch)
    assert [(x.plane, x.verdict) for x in b] == [("pitch", "bend")] and b[0].angle < 0


def test_a_jolt_that_comes_back_is_not_a_bend():
    m, yaw = line([(100.0, 9.0, 3.0), (112.0, -9.0, 3.0)])
    verdicts = {x.verdict for x in bends_of(m, yaw)}
    assert "bend" not in verdicts and "jolt" in verdicts
    m, yaw = line([(100.0, 9.0, 3.0), (115.0, -9.0, 3.0)], length=300)
    assert all(x.verdict == "jolt" for x in bends_of(m, yaw))


def test_a_small_turn_is_only_a_possible_bend_and_a_tiny_one_is_not_listed():
    m, yaw = line([(100.0, 4.8, 4.0)], noise=0.1)
    assert [x.verdict for x in bends_of(m, yaw)] == ["possible bend"]
    m, yaw = line([(100.0, 1.5, 4.0)], noise=0.1)
    assert bends_of(m, yaw) == []


def test_a_slow_turn_over_24_m_is_measured_with_the_wide_window():
    m, yaw = line([(150.0, 14.0, 24.0)], length=320)
    b = [x for x in bends_of(m, yaw) if x.verdict == "bend"]
    assert len(b) == 1 and b[0].angle == pytest.approx(14.0, abs=2.5) and b[0].width >= 12


def test_the_launch_and_turns_after_a_long_stop_are_not_counted_as_bends():
    m, yaw = line([(8.0, -20.0, 2.0), (100.0, 8.0, 3.0)])
    stop = ev.Stop(metres=99.0, counter=99000, counter_end=99500, log=7, seconds=300.0, longest=200.0, pieces=1)
    verdicts = {round(x.metres): x.verdict for x in bends_of(m, yaw, stops=[stop])}
    assert verdicts[round(min(verdicts))] == "run start" and list(verdicts.values()).count("after a long stop") == 1
    short = ev.Stop(99.0, 99000, 99500, 7, 60.0, 60.0, 1)
    assert "bend" in {x.verdict for x in bends_of(m, yaw, stops=[short])}


def test_yaw_is_unwrapped_and_a_wrap_is_no_turn():
    wrapped = (np.linspace(170, 190, 50) + 180) % 360 - 180
    assert np.ptp(ev.unwrap_deg(wrapped)) == pytest.approx(20 * 49 / 50, abs=0.5)


def test_heading_change_over_a_window():
    m, yaw = line([(100.0, 10.0, 2.0)], noise=0.0)
    s, d = ev.heading_change(m, yaw, window=12.0)
    assert np.nanmax(d) == pytest.approx(10.0, abs=0.3) and s[np.nanargmax(d)] == pytest.approx(100.0, abs=7.0)
    assert np.isnan(d[0]) and np.isnan(d[-1])


# ------------------------------------------------------------------------------------------------ stops, welds, pipe book
def test_standstills_join_pieces_and_ignore_short_pauses():
    dt, n = 0.05, 12000
    t = np.arange(n) * dt
    moving = np.ones(n, bool)
    moving[1000:1800] = False                                               # 40 s still: kept
    moving[2000:2100] = False                                               # a 5 s pause: ignored
    moving[3000:3400] = False                                               # 20 s still: under the 30 s asked for
    moving[5000:5400] = False                                               # 20 s still, a 1 m move, 20 s still: one stop
    moving[5420:5820] = False
    metres = np.cumsum(np.where(moving, 0.05, 0.0))                         # 1 m/s while moving
    log = np.full(n, 3)
    stops = ev.standstills(t, metres, (t * 1500).astype(int), log)
    assert len(stops) == 2
    assert stops[0].seconds == pytest.approx(40.0, abs=0.3) and stops[0].pieces == 1 and stops[0].log == 3
    assert stops[0].metres == pytest.approx(metres[999]) and stops[0].counter < stops[0].counter_end
    assert stops[1].pieces == 2 and stops[1].seconds == pytest.approx(41.0, abs=0.3) and stops[1].longest == pytest.approx(20.0, abs=0.3)
    assert len(ev.standstills(t, metres, t, log, min_s=15.0)) == 3


def test_weld_gaps_are_sorted_into_classes():
    g = ev.weld_gaps([0.0, 5.0, 17.0, 29.0, 52.0])
    assert np.isnan(g[0]) and g[1:].tolist() == [5.0, 12.0, 12.0, 23.0]
    assert [ev.joint_class(x) for x in (None, 5.0, 9.0, 12.0, 16.0, 23.0)] == ["first", "close", "short", "pipe", "long", "gap"]


def test_expected_bends_are_matched_to_found_bends_within_reach():
    out = ev.match_pipebook([100.0, 400.0, 1000.0], [95.0, 640.0])
    assert out == [(0, 0, -5.0), (1, None, None)] or out[0][1] == 0 and out[1][1] is None


def test_the_pipe_book_scale_is_recovered_from_the_turns_found():
    expected = np.array([1558.0, 2668.0, 2680.0, 2788.0, 2800.0])
    found = expected * 0.955 + np.array([3.0, -2.0, 4.0, 1.0, -3.0])
    sc, mean_d, hit, n = ev.fit_scale(expected, found)
    assert sc == pytest.approx(0.955, abs=0.004) and hit == n == 5 and mean_d < 5
    assert ev.fit_scale([], found) is None and ev.fit_scale(expected, []) is None


def test_degrees_as_a_pipe_book_writes_them():
    assert [parse_degrees(x) for x in ("10°", "7°30", "07°", "10°30¨", "37", None, "bend")] == [10.0, 7.5, 7.0, 10.5, 37.0, None, None]


def test_the_team_pipe_tally_is_read(tmp_path):
    df = pd.DataFrame({"Features": [None, None, "bend", None, "bend"], "Datalogs": [1, None, None, None, 2],
                       "width": [0.0, 12.0, 12.5, 11.5, 12.0], "Oddo": [0.0, 12.0, 24.5, 36.0, 48.0],
                       "degree": [None, None, "10°", None, "7°30"]})
    p = tmp_path / "tally.csv"
    df.to_csv(p, index=False, encoding="utf-8-sig")
    pb = Pipebook.load(str(p))
    bends = pb.bends()
    assert [(b.ref, b.start_m, b.end_m, b.text) for b in bends] == [("PIPE 2", 12.0, 24.5, "10 deg bend"), ("PIPE 4", 36.0, 48.0, "7.5 deg bend")]
    assert sum(1 for i in pb.items if i.kind == "WELD") == 4                 # one upstream weld per pipe with a length
    pb.scale = 0.96
    assert pb.odo_rel(bends[0]) == pytest.approx((12.0 * 0.96, 24.5 * 0.96)) and pb.rel(bends[0]) == (12.0, 24.5)
    assert pb.next_bend(0.0)[0].ref == "PIPE 2"


# ------------------------------------------------------------------------------------------------ the run model on a built run
@pytest.fixture(scope="module")
def built(tmp_path_factory):
    src = tmp_path_factory.mktemp("rawrm")
    make_sample_run.make(str(src), "egp26", nfiles=3, rows=6000)
    run = stitch_run(prof.load(BUILTIN / "egp26_raw.json"), str(src), str(tmp_path_factory.mktemp("runrm")), workers=2)
    d = tmp_path_factory.mktemp("wheelsrm")
    for f in run.files:
        step = np.where(np.arange(f["rows"]) % 3000 < 2000, 0.4, 0.0)
        cum = np.cumsum(step) + 5000.0 * f["n"]
        pd.DataFrame({"ODDO1": cum, "ODDO2": cum, "ODDO3": cum, "ODDO4": cum}).to_csv(d / f"DataLogs-{f['n']}.csv", index=False)
    return run, str(d)


def test_model_needs_the_motion_build_first(built):
    run, wheels = built
    with pytest.raises(NotBuilt):
        RunModel.from_motion(run)


def test_model_from_the_motion_build_and_the_odometer_table_as_distance(built):
    run, wheels = built
    assert DistanceModel(run).method == "none" and not DistanceModel(run).available      # nothing built yet
    builder.build(run.dir, wheel_dir=wheels)
    m = RunModel.from_motion(run)
    assert len(m.counter) == len(m.metres) == len(m.yaw) == len(m.bump) and np.all(np.diff(m.counter) > 0)
    assert m.total_m == pytest.approx(builder.load_odo(run.dir).total, rel=0.02) and sorted(set(m.log.tolist())) == [1, 2, 3]
    assert m.metres_at(m.counter[100]) == pytest.approx(m.metres[100]) and m.log_at(m.counter[-1]) == 3
    assert m.counter_at(m.total_m / 2) <= m.counter_at(m.total_m) and m.counter_at(-1) == m.counter[0]
    xs, secs, speed, bump = m.binned(1.0)
    assert len(xs) == len(secs) == len(speed) == len(bump) and secs.sum() == pytest.approx(len(m.counter) * m.dt, rel=0.01)
    s, dy, dp = m.heading12()
    assert len(s) == len(dy) == len(dp) and "m of line" in m.summary()
    d = DistanceModel(run)                                           # nothing was chosen: the odometer table is used
    assert d.method == "table" and d.available and "odometer table" in d.describe()
    c = int(m.counter[len(m.counter) // 2])
    assert d.at_counter(c) == pytest.approx(m.metres_at(c)) and d.distance_m(pd.DataFrame({"COUNTER": [c, c + 100]}))[1] >= d.at_counter(c)
    run.set("distance", {"method": "none", "odo_choice": None, "anchors": [], "extrapolate": True})
    assert DistanceModel(run).method == "none"                       # a choice made by the user is respected
    run.set("distance", {"method": "table", "odo_choice": None, "anchors": [], "extrapolate": True})
    assert DistanceModel(run).method == "table"


def test_the_model_is_read_once_and_again_only_when_the_motion_data_changes(built):
    import threading
    run, wheels = built
    builder.build(run.dir, wheel_dir=wheels)
    a = RunModel.from_motion(run)
    assert RunModel.from_motion(run) is a                              # the Run map, the bend view, the viewer and the report share it
    assert RunModel.from_motion(run, cache=False) is not a             # a fresh read when asked for
    got = []
    ts = [threading.Thread(target=lambda: got.append(RunModel.from_motion(run))) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(got) == 4 and all(g is a for g in got)                  # askers at the same time get the same one
    f = sorted(os.listdir(builder.data_dir(run.dir)))[0]
    p = os.path.join(builder.data_dir(run.dir), f)
    st = os.stat(p)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))   # the motion data was written again
    b = RunModel.from_motion(run)
    assert b is not a and np.array_equal(b.counter, a.counter) and np.array_equal(b.metres, a.metres)


# ------------------------------------------------------------------------------------------------ the Run map tab
def test_the_run_map_tab_draws_and_answers_the_mouse(built, tmp_path):
    """Smoke test: the tab draws the whole run, fills its lists, centres, and reports where a place is."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from types import SimpleNamespace
    from PySide6.QtCore import QPointF
    from vdt_studio.features.marks import Mark, MarkStore
    from vdt_studio.gui.runmap_tab import RunMapTab
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    run, wheels = built
    builder.build(run.dir, wheel_dir=wheels)
    opened = []
    main = SimpleNamespace(viewer=SimpleNamespace(redraw=lambda: None), open_in_viewer=opened.append, load_pipebook=lambda: None,
                           dist=SimpleNamespace(method="table"))
    store = MarkStore(str(tmp_path / "marks.json"))
    for c in (3000, 9000, 12000):
        store.add(Mark("GIRTH_WELD", c))
    store.add(Mark("BEND_FIELD", 6000, 6400))
    tab = RunMapTab(main)
    tab.resize(1200, 800)
    tab.set_run(run, store, None)
    tab.reload()
    assert tab.model is not None and len(tab.weld_rows) == 3 and tab.lbl_info.text().startswith("<b>")
    for i in range(3):                                           # turns, stops, weld spacing
        tab.cmb_list.setCurrentIndex(i)
        assert tab.tbl.columnCount() >= 5
    tab.centre(tab.model.total_m / 2, 5.0)
    assert tab._focus[0].value() == pytest.approx(tab.model.total_m / 2) and tab.sp_go.value() == pytest.approx(tab.model.total_m / 2, abs=0.1)
    tab.open_at(tab.model.total_m / 2)
    assert opened == [tab.model.counter_at(tab.model.total_m / 2)]
    tab.refresh_marks()
    # a pipe book with one bend inside the run is drawn and its scale can be fitted
    pb = Pipebook([], 0.0)
    from vdt_studio.features.pipebook import PBItem
    pb.items = [PBItem("PIPE 1", "BEND", 5.0, 17.0, "8 deg bend")]
    tab.set_pipebook(pb)
    assert tab.sp_scale.isEnabled() and "Pipe book" in tab.lbl_info.text()
    tab.hide()
    tab.close()


def test_the_pipe_book_scale_reaches_the_viewer_only_for_the_odometer_table(built, tmp_path):
    """With anchors (or an odometer column) as the Studio's distance the viewer's pipe book keeps its own metres; only the
    odometer table gets the odometer scale.  The map itself always draws with the scale."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from types import SimpleNamespace
    from vdt_studio.features.marks import MarkStore
    from vdt_studio.features.pipebook import PBItem
    from vdt_studio.gui.runmap_tab import RunMapTab
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    run, wheels = built
    builder.build(run.dir, wheel_dir=wheels)
    main = SimpleNamespace(viewer=SimpleNamespace(redraw=lambda: None), open_in_viewer=lambda c: None, load_pipebook=lambda: None,
                           dist=SimpleNamespace(method="anchors"))
    tab = RunMapTab(main)
    tab.resize(1000, 700)
    tab.set_run(run, MarkStore(str(tmp_path / "marks.json")), None)
    tab.reload()
    pb = Pipebook([], 0.0)
    pb.items = [PBItem("PIPE 1", "BEND", 5.0, 17.0, "8 deg bend")]
    tab.set_pipebook(pb)
    tab._scale_edited(0.9)
    assert tab._scale == pytest.approx(0.9) and pb.scale == 1.0              # anchors: the viewer's pipe book is untouched
    assert tab._expected_bends()[0][1] == pytest.approx(5.0 * 0.9)           # but the map draws it scaled
    main.dist.method = "table"
    tab.sync_scale()
    assert pb.scale == pytest.approx(0.9)
    tab._scale_edited(0.95)
    assert pb.scale == pytest.approx(0.95)
    assert run.get("pipebook")["scale"] == pytest.approx(0.95)               # saved for the next time
    main.dist.method = "none"
    tab.sync_scale()
    assert pb.scale == 1.0 and tab._scale == pytest.approx(0.95)
    tab.hide()
    tab.close()
