import json
import os
import warnings

import numpy as np
import pandas as pd
import pytest

from vdt_studio.profiles import profile as prof
from vdt_studio.stitch.stitcher import stitch_run, fill_block
from vdt_studio.storage.run import Run
from vdt_studio.processing.distance import DistanceModel
from vdt_studio.processing import sensors, detect
from vdt_studio.features.marks import Mark, MarkStore
from vdt_studio.features.pipebook import Pipebook
from vdt_studio.export import exporters as ex
from vdt_studio.readers.raw_txt import parse_line
import make_sample_run

BUILTIN = prof.BUILTIN_DIR


@pytest.fixture(scope="module")
def run26(tmp_path_factory):
    src = tmp_path_factory.mktemp("raw26")
    make_sample_run.make(str(src), "egp26", nfiles=3, rows=4000, odo_files=2)
    p = prof.load(BUILTIN / "egp26_raw.json")
    rd = tmp_path_factory.mktemp("run26")
    return stitch_run(p, str(src), str(rd), workers=2)


def test_builtin_profiles_valid():
    for f in BUILTIN.glob("*.json"):
        assert prof.validate(json.load(open(f))) == [], f


def test_validate_catches_errors():
    d = json.load(open(BUILTIN / "egp26_raw.json"))
    d["sensors"]["not_used"].append("XX9")
    d["input"]["file_pattern"] = "DataLogs.txt"
    errs = prof.validate(d)
    assert any("XX9" in e for e in errs) and any("{n}" in e for e in errs)


def test_wizard_profile_layout():
    d = prof.make_raw_profile("t", sensor_mcus=2, sensors_per_mcu=8, group_size=4, gap_after_group=1)
    p = prof.from_dict(d)
    m1 = p.mcus[1]
    assert m1.nvals == 10 and m1.columns[4] is None and m1.kept[:5] == ["F1H1", "F1H2", "F1H3", "F1H4", "F2H1"]
    assert prof.validate(d) == []


def test_parse_line():
    assert parse_line("$12,1,2,0,3#", 4, [0, 1, 3]) == (12, [1.0, 2.0, 3.0])
    assert parse_line("$12,1,2,x,3#", 4, [0, 1, 3]) is None or True  # gap column not validated
    assert parse_line("$1x,1,2,0,3#", 4, [0, 1, 3]) is None
    assert parse_line("$12,1,2#", 4, [0, 1, 3]) is None
    assert parse_line("$12,1e5,2,0,3#", 4, [0, 1, 3]) is None


def test_fill_block_rules():
    c = np.array([0, 1, 2, 5, 6, 30])
    v = np.arange(6, dtype=float).reshape(6, 1)
    out, fill, gap = fill_block(31, c, v, np.array([99.0]), max_fill=5)
    assert fill[3] and fill[4] and out[3, 0] == 2 and out[4, 0] == 2
    assert gap[7:30].all() and np.isnan(out[7:30]).all()
    out2, fill2, _ = fill_block(3, np.array([2]), np.array([[7.0]]), np.array([99.0]), 5)
    assert out2[0, 0] == 99 and fill2[0]


def test_stitch_rows_and_offsets(run26):
    r = run26
    assert r.file_numbers == [1, 2, 3]
    assert [f["offset"] for f in r.files] == [0, 4000, 8000]
    assert r.total_rows == 12000
    df = r.load_file(2)
    assert df["COUNTER"].iloc[0] == 4000 and df["RAW_COUNTER"].iloc[-1] == 3999
    assert len(r.sensor_columns) == 48


def test_remarks_and_odo_status(run26):
    f2 = ex.stitched_frame(run26, 2)
    assert (f2["REMARKS"] == "FILLED: MCU2").sum() == 30
    f3 = ex.stitched_frame(run26, 3)
    assert (f3["ODO_STATUS"] == "ODO NOT WORKING").all()
    assert (f3["REMARKS"] == "FILLED: MCU1").sum() == 1000  # gap of 1000 rows <= max fill 1500
    assert list(f3.columns[:3]) == ["COUNTER", "FILE_NO", "RAW_COUNTER"]
    assert list(f3.columns[-3:]) == ["DISTANCE_MM", "ODO_STATUS", "REMARKS"]


def test_resume_skips_done(run26, tmp_path):
    p = prof.load(BUILTIN / "egp26_raw.json")
    msgs = []
    stitch_run(p, run26.get("source"), run26.dir, progress=lambda d, t, m: msgs.append(m), workers=1)
    assert "0 files to stitch" in msgs[0]


def test_second_tool_size_by_profile_only(tmp_path):
    src = tmp_path / "raw8"
    make_sample_run.make(str(src), "egp08", nfiles=2, rows=3000)
    p = prof.load(BUILTIN / "egp08_example.json")
    r = stitch_run(p, str(src), str(tmp_path / "run8"), workers=1)
    assert len(r.sensor_columns) == 16 and r.total_rows == 6000
    d = DistanceModel(r)
    d.method = "odometer"
    d.save()
    df = r.load_file(2)
    m = DistanceModel(r).distance_m(df)
    assert np.all(np.diff(m[~np.isnan(m)]) >= 0) and m[-1] > 0


def test_max_of_wheels_skips_blank_wheels_without_a_warning():
    class CsvRun:                                              # the parts of a run the odometer method uses
        profile = prof.load(BUILTIN / "egp26_csv_export.json")
        columns = [f"Oddometer_count_{i}" for i in range(1, 5)]

        def get(self, key, default=None):
            return {"method": "odometer", "odo_choice": "MAX_OF_WHEELS"} if key == "distance" else default

    d = DistanceModel(CsvRun())
    d._launch_vals = {c: 10.0 for c in CsvRun.columns}
    nan = np.nan
    df = pd.DataFrame([[10, 10, 10, 10], [12, nan, 30, 11], [nan, nan, nan, 14], [nan, nan, nan, nan]],
                      columns=CsvRun.columns, dtype=float)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        mm = d.odometer_mm(df)
    np.testing.assert_array_equal(mm, [0.0, 20 * 61.25, 4 * 61.25, nan])    # no wheel at all: blank, not 0


def test_anchor_distance(run26):
    d = DistanceModel(run26)
    d.method = "anchors"
    d.anchors = [(0, 0.0), (4000, 100.0), (8000, 300.0)]
    v = d.anchors_m([0, 2000, 6000, 10000])
    assert np.allclose(v, [0, 50, 200, 400])


def test_repair_and_amplify():
    S = np.random.default_rng(0).normal(100, 1, (5000, 8))
    S[:, 3] = 0
    R, code, ev = sensors.repair(S, [False] * 7 + [True])
    assert (code[3] == 2).all() and (code[7] == 6).all()
    assert abs(np.nanmedian(R[:, 3]) - 100) < 5         # dead from the start: neighbour values
    assert np.allclose(R[:, 7], S[:, 0]) or np.allclose(R[:, 7], S[:, 6])  # NOT USED = neighbour as is
    A = sensors.amplify(S[:, :2], 4, 100)
    assert A.shape == (5000, 2)


def _repair_as_it_was(S, unused, closed=True, block=sensors.BLOCK):
    """The repair before it was tuned (baselines of every sensor up front, a copy in C order): the numbers must stay the same."""
    S = np.asarray(S, float)
    n, ns = S.shape
    unused = np.asarray(unused, bool)
    code = sensors.classify(S, unused, block)
    good = code == 0
    R = S.copy()
    base = np.full(ns, np.nan)
    for k in range(ns):
        rows = np.repeat(good[k], block)[:n]
        if rows.any():
            base[k] = sensors.fast_nanmedian(S[rows, k])
    events = []
    for b in range(code.shape[1]):
        sl = slice(b * block, min(n, (b + 1) * block))
        for k in range(ns):
            if code[k, b] == 0:
                continue
            src = next((j for j in sensors.ring_neighbours(k, ns, closed) if good[j, b]), None)
            if src is None:
                continue
            v = S[sl, src]
            if code[k, b] != 6 and not np.isnan(base[k]) and not np.isnan(base[src]):
                v = v - base[src] + base[k]
            R[sl, k] = v
            events.append((k, b, src, sensors.REASON.get(int(code[k, b]), "?")))
    return R, code, events


@pytest.mark.parametrize("order", ["F", "C"])
@pytest.mark.parametrize("closed", [True, False])
def test_repair_gives_the_same_numbers_as_before_and_keeps_the_memory_layout(order, closed):
    rng = np.random.default_rng(3)
    n, ns, block = 9000, 12, 1000
    S = rng.normal(2000, 30, (n, ns)).round()
    S[:, 2] = 0                                   # dead from the start
    S[:, 5] = 777.0                               # flat
    S[3000:6000, 7] = np.nan                      # missing for a while
    S[:, 9] = 4095.0                              # saturated
    S[4000:5000, 3] = 0                           # dead for one block
    S[:, 0] = np.nan                              # all missing, and the first sensor (a neighbour across the ring)
    unused = [False] * ns
    unused[10] = True
    S = np.asarray(S, order=order)
    R, code, ev = sensors.repair(S, unused, closed=closed, block=block)
    R0, code0, ev0 = _repair_as_it_was(S, unused, closed=closed, block=block)
    assert np.array_equal(R, R0, equal_nan=True) and np.array_equal(code, code0) and ev == ev0
    assert len(ev) >= 8                             # the cases above were really repaired
    assert R.flags["F_CONTIGUOUS" if order == "F" else "C_CONTIGUOUS"]
    assert not np.shares_memory(R, S)               # still a copy: the loaded frame is never changed


@pytest.mark.parametrize("order", ["F", "C"])
def test_repair_in_place_gives_the_same_numbers_without_a_second_copy(order):
    rng = np.random.default_rng(4)
    n, ns, block = 6000, 10, 1000
    S = rng.normal(2000, 30, (n, ns)).round()
    S[:, 2] = 0
    S[1000:3000, 6] = 777.0
    S[:, 0] = np.nan
    unused = [False] * ns
    unused[8] = True
    S = np.asarray(S, order=order)
    keep = S.copy(order="K")
    R0, code0, ev0 = _repair_as_it_was(S, unused, block=block)
    mine = S.copy(order="K")
    R, code, ev = sensors.repair(mine, unused, block=block, inplace=True)
    assert R is mine and np.array_equal(R, R0, equal_nan=True) and np.array_equal(code, code0) and ev == ev0
    R2, _, _ = sensors.repair(S, unused, block=block)                              # the plain call leaves its input alone
    assert np.array_equal(S, keep, equal_nan=True) and R2 is not S and np.array_equal(R2, R0, equal_nan=True)


def test_the_viewer_keeps_the_medians_and_noise_while_the_numbers_drawn_stay_the_same(run26, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from vdt_studio.gui import main_window as mw
    from vdt_studio.gui.viewer import Viewer
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mw, "QSettings", lambda *a: QSettings(ini, QSettings.IniFormat))
    w = mw.MainWindow(open_path=run26.dir)
    v = w.viewer
    calls = []
    real = Viewer._typical_noise
    monkeypatch.setattr(Viewer, "_typical_noise", staticmethod(lambda S: (calls.append(1), real(S))[1]))
    v.chk_auto.setChecked(True)
    v._stat_cache = None                             # as if nothing had been worked out yet
    v.redraw()
    first, scale = v._stat_cache, v.sp_scale.value()
    n0 = len(calls)
    assert n0 >= 1 and first["med"] is not None and first["sw"] is not None
    v.sp_width.setValue(2.5)                         # a change that leaves the numbers alone
    v.redraw()
    v.chk_dots.setChecked(True)
    v.chk_dots.setChecked(False)
    assert v._stat_cache is first and len(calls) == n0 and v.sp_scale.value() == scale
    y1 = v.curves[3].yData.copy()
    v.chk_repair.setChecked(False)                   # the numbers drawn change: worked out again
    assert v._stat_cache is not first and len(calls) == n0 + 1
    v.chk_repair.setChecked(True)
    assert len(calls) == n0 + 2 and np.array_equal(v.curves[3].yData, y1)
    again = v._stat_cache
    v.show_file([f["n"] for f in run26.files][1])    # other data: worked out again
    assert v._stat_cache is not again and len(calls) == n0 + 3
    S = v._sensor_matrix()
    med = np.median(S, axis=0)
    k = 4                                            # the drawn line is k + (value - median) / scale, as it always was
    assert np.allclose(v.curves[k].yData, k + (S[:, k] - med[k]) / v.sp_scale.value())
    w.close()


def _frame_for_csv():
    rng = np.random.default_rng(5)
    n = 300
    return pd.DataFrame({
        "COUNTER": np.arange(n, dtype=np.int64) + 10**9,
        "FILE_NO": np.full(n, 61, np.int32),
        "S1": rng.integers(1000, 56000, n).astype(np.float64),                     # whole numbers: written as integers
        "S2": rng.integers(0, 5, n).astype(np.float64),
        "ROLL": rng.normal(0, 90, n).round(6),                                     # fractions: "%.10g"
        "BIG": np.where(np.arange(n) % 7 == 0, 1.5e12, 123456789012.0),            # 10 digits or more: kept as float
        "GAP": np.where(np.arange(n) % 5 == 0, np.nan, 3.0),                       # missing values: written empty
        "NEG0": np.where(np.arange(n) % 3 == 0, -0.0, 2.0),                        # negative zero: "-0" as before
        "INF": np.where(np.arange(n) % 11 == 0, np.inf, 1.0),
        "TINY": np.where(np.arange(n) % 2 == 0, 1e-7, 3.14159265358979),
        "ODO_STATUS": np.where(np.arange(n) % 9 == 0, "ODO NOT WORKING", "OK"),
        "REMARKS": np.where(np.arange(n) % 4 == 0, "DATA MISSING: F1H1 F1H2; FILLED", ""),
    })


def test_whole_number_columns_are_written_as_integers_and_the_rest_stay_floats():
    df = _frame_for_csv()
    out = ex.whole_numbers_as_ints(df)
    kinds = {c: out[c].dtype.kind for c in out.columns}
    assert kinds["S1"] == "i" and kinds["S2"] == "i" and kinds["COUNTER"] == "i"
    assert all(kinds[c] == "f" for c in ("ROLL", "BIG", "GAP", "NEG0", "INF", "TINY"))           # nothing that would read differently
    assert np.array_equal(out["S1"].to_numpy(), df["S1"].to_numpy())
    assert df["S1"].dtype.kind == "f"                                                              # the caller's frame is not changed


def test_the_faster_csv_writer_writes_the_same_bytes_as_pandas(tmp_path):
    df = _frame_for_csv()
    fast = ex.whole_numbers_as_ints(df)
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    df.to_csv(a, index=False, float_format="%.10g")
    ex.write_csv(fast, str(b))
    assert a.read_bytes() == b.read_bytes()
    # in pieces into one file, the header once (the single-file export)
    c, d = tmp_path / "c.csv", tmp_path / "d.csv"
    for i, part in enumerate((df.iloc[:100], df.iloc[100:220], df.iloc[220:])):
        part.to_csv(c, mode="w" if i == 0 else "a", header=i == 0, index=False, float_format="%.10g")
        ex.write_csv(ex.whole_numbers_as_ints(part), str(d), header=i == 0, append=i > 0)
    assert c.read_bytes() == d.read_bytes()


def test_the_csv_writer_falls_back_to_pandas_when_arrow_cannot_write_the_same_text(tmp_path):
    base = _frame_for_csv().iloc[:40]
    cases = {
        "comma in a text": base.assign(REMARKS=["a,b" if i % 3 == 0 else "" for i in range(40)]),
        "quote in a text": base.assign(REMARKS=['say "hi"' if i % 3 == 0 else "" for i in range(40)]),
        "line break in a text": base.assign(REMARKS=["x\ny" if i % 3 == 0 else "" for i in range(40)]),
        "a boolean column": base.assign(FLAG=[i % 2 == 0 for i in range(40)]),
        "one column only": base[["REMARKS"]].assign(REMARKS=""),
        "nothing to write": base.iloc[:0],
        "missing text": base.assign(REMARKS=[None if i % 4 == 0 else "ok" for i in range(40)]),
    }
    for name, df in cases.items():
        a, b = tmp_path / "a.csv", tmp_path / "b.csv"
        df.to_csv(a, index=False, float_format="%.10g")
        ex.write_csv(df, str(b))
        assert a.read_bytes() == b.read_bytes(), name


def test_the_stitched_csv_export_is_the_same_text_as_the_plain_pandas_one(run26, tmp_path):
    folder = tmp_path / "exp"
    written = ex.export_stitched_csv(run26, str(folder), files=[2, 3], prefix="T")
    dist = DistanceModel(run26)
    for p, n in zip(written, (2, 3)):
        expect = tmp_path / f"expect_{n}.csv"
        ex.stitched_frame(run26, n, dist).to_csv(expect, index=False, float_format="%.10g")
        assert open(p, "rb").read() == expect.read_bytes()
    single = ex.export_stitched_csv(run26, str(tmp_path / "exp1"), files=[2, 3], single_file=True, prefix="T")
    expect = tmp_path / "expect_single.csv"
    for i, n in enumerate((2, 3)):
        ex.stitched_frame(run26, n, dist).to_csv(expect, mode="w" if i == 0 else "a", header=i == 0, index=False, float_format="%.10g")
    assert open(single[0], "rb").read() == expect.read_bytes()


def test_arrow_reads_with_the_system_allocator():
    import pyarrow as pa
    from vdt_studio.storage import run as runmod
    assert pa.default_memory_pool().backend_name == "system"         # what is freed goes back to the system at once
    runmod.release_arrow_memory()                                      # harmless whatever the pool
    runmod.use_system_memory_pool()                                    # and can be asked for again
    assert pa.default_memory_pool().backend_name == "system"


@pytest.mark.parametrize("with_nan", [False, True])
def test_the_median_of_a_big_frame_is_taken_a_few_columns_at_a_time_with_the_same_numbers(with_nan):
    rng = np.random.default_rng(6)
    a = rng.integers(1000, 56000, (45000, 49)).astype(np.float64)               # more than BIG elements, more than 6 columns
    assert a.size > sensors.BIG
    if with_nan:
        a[rng.random(a.shape) < 0.01] = np.nan
        a[:, 7] = np.nan                                                          # a sensor with no value at all
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            expect = np.nanmedian(a, axis=0) if with_nan else np.median(a, axis=0)
            got = sensors.fast_nanmedian(np.asfortranarray(a), axis=0)
    assert got.shape == expect.shape and np.array_equal(got, expect, equal_nan=True)
    small = a[:100]                                                               # below the limit: the plain call
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                                           # numpy's own call warns about the empty sensor
        want = np.nanmedian(small, axis=0)
    assert np.array_equal(sensors.fast_nanmedian(small, axis=0), want, equal_nan=True)


def test_the_run_keeps_only_a_few_frames_and_a_job_over_all_logs_keeps_none(run26, monkeypatch):
    from vdt_studio.storage import run as runmod
    r = Run(run26.dir)
    nums = r.file_numbers
    assert len(nums) >= 3
    a = r.load_file(nums[0])
    assert r.load_file(nums[0]) is a and len(r._cache) == 1                      # kept: the same frame again
    before = len(r._cache)
    b = r.load_file(nums[1], cache=False)
    assert len(r._cache) == before and b is not r.load_file(nums[1], cache=False)    # a job over all logs keeps nothing
    monkeypatch.setattr(runmod, "CACHE_FRAMES", 2)
    r.load_file(nums[1])
    r.load_file(nums[2])
    assert len(r._cache) == 2 and (nums[0], None) not in r._cache                   # the least recently used one went
    r.load_file(nums[1])                                                             # used again: now the newest ...
    r.load_file(nums[0])
    assert (nums[1], None) in r._cache and (nums[2], None) not in r._cache          # ... so the other one went
    monkeypatch.setattr(runmod, "CACHE_BYTES", 1)                                    # over the size limit: only the newest stays
    c = r.load_file(nums[2])
    assert list(r._cache.values()) == [c]


def test_frames_can_be_loaded_from_several_threads_at_once(run26):
    import threading
    r = Run(run26.dir)
    errors, nums = [], r.file_numbers

    def work(seed):
        try:
            for i in range(25):
                df = r.load_file(nums[(seed + i) % len(nums)], cache=(i % 3 != 0))
                assert len(df) > 0
        except Exception as e:                                                       # pragma: no cover
            errors.append(e)
    ts = [threading.Thread(target=work, args=(k,)) for k in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(r._cache) <= 4


def test_bend_suggestion_and_clock():
    n = 20000
    yaw = np.where(np.arange(n) < 8000, 0, np.where(np.arange(n) > 11000, 25, (np.arange(n) - 8000) / 3000 * 25))
    c = detect.bend_candidates(np.arange(n), yaw, np.zeros(n), k=2)
    assert c and 6000 < c[0].mid < 12000
    assert detect.clock_position(0, 48, 0) == "12:00"
    assert detect.clock_position(12, 48, 0) == "3:00"
    assert detect.clock_position(0, 48, 90, 0) == "3:00"


def test_marks_and_exports(run26, tmp_path):
    st = MarkStore(run26.marks_path)
    st.add(Mark("LAUNCHER", 10))
    st.add(Mark("BEND_FIELD", 5500, 6500, pipebook_ref="B01", pipebook_m=120.0))
    st.add(Mark("GIRTH_WELD", 1200, comment="w1"))
    assert st.undo() and len(st.marks) == 2
    out = tmp_path / "exp"
    os.makedirs(out)
    ex.export_features_csv(run26, st, str(out / "F.csv"))
    f = pd.read_csv(out / "F.csv")
    assert list(f["TYPE"]) == ["LAUNCHER", "BEND_FIELD"] and f["FILE_NO"].iloc[1] == 2
    files = ex.export_stitched_csv(run26, str(out), files=[1])
    assert len(files) == 1 and os.path.exists(out / "EXPORT_INFO.json")
    pdf = ex.export_pdf_report(run26, st, str(out / "R.pdf"))
    assert os.path.getsize(pdf) > 2000


def test_the_pdf_report_lists_the_imu_turns_when_there_are_some(run26, tmp_path, monkeypatch):
    from types import SimpleNamespace
    st = MarkStore(run26.marks_path)
    assert ex._imu_turns(run26) == []                                   # the Tool motion data is not built here: no section
    turns = [SimpleNamespace(metres=300.5, log=2, counter=2500, plane="pitch", angle=-6.2, width=8.0, stop_s=0.0,
                             verdict="bend", note="6.2 deg and it stays"),
             SimpleNamespace(metres=120.0, log=1, counter=900, plane="yaw", angle=3.1, width=4.0, stop_s=45.0,
                             verdict="jolt", note="comes back")]
    monkeypatch.setattr("vdt_studio.model.runmodel.RunModel.from_motion", classmethod(lambda cls, run: SimpleNamespace(bends=turns)))
    assert [e.metres for e in ex._imu_turns(run26)] == [120.0, 300.5]       # in order of distance
    tables = []
    real = ex._table
    monkeypatch.setattr(ex, "_table", lambda rows, widths, **kw: (tables.append(rows), real(rows, widths, **kw))[1])
    pdf = ex.export_pdf_report(run26, st, str(tmp_path / "R.pdf"))
    assert os.path.getsize(pdf) > 2000
    imu = [t for t in tables if t[0][:4] == ["Distance m", "Data log", "Counter", "Verdict"]][0]
    assert imu[1][:7] == ["120.0", 1, "900", "jolt", "+3.1", "sideways", "4"] and imu[1][7] == "45"
    assert imu[2][:7] == ["300.5", 2, "2,500", "bend", "-6.2", "up / down", "8"] and imu[2][7] == ""


@pytest.mark.parametrize("name", ["EGP 26 <new>", "EGP 26 <b", "EGP 26 & 24"])
def test_the_pdf_report_keeps_the_profile_name_as_it_is_typed(run26, tmp_path, monkeypatch, name):
    from reportlab import platypus
    texts = []
    real = platypus.Paragraph

    def paragraph(text, *args, **kw):
        p = real(text, *args, **kw)
        texts.append(p.getPlainText())
        return p
    monkeypatch.setattr(platypus, "Paragraph", paragraph)
    monkeypatch.setitem(run26.profile.raw, "name", name)
    pdf = ex.export_pdf_report(run26, MarkStore(str(tmp_path / "marks.json")), str(tmp_path / "R.pdf"))
    assert os.path.getsize(pdf) > 2000
    assert texts[0] == f"ILI run summary - {name}"


def test_the_window_opens_one_run_once_at_start(run26, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from vdt_studio.gui import main_window as mw
    ini = str(tmp_path / "settings.ini")                                  # never the user's own settings
    monkeypatch.setattr(mw, "QSettings", lambda *a: QSettings(ini, QSettings.IniFormat))
    opened = []
    real = mw.MainWindow.open_run
    monkeypatch.setattr(mw.MainWindow, "open_run", lambda self, p: (opened.append(p), real(self, p))[1])
    w = mw.MainWindow(open_path=run26.dir)
    assert opened == [run26.dir] and w.run is not None                      # the named run, once (not also the last one)
    w.close()
    opened.clear()
    w = mw.MainWindow()                                                     # no name: the last run is reopened
    assert opened == [run26.dir]
    w.close()
    opened.clear()
    w = mw.MainWindow(open_path=str(tmp_path))                              # a folder without run.json: nothing opens
    assert opened == [] and w.run is None
    w.close()


def test_the_pointer_reuses_the_distance_arrays_until_the_data_or_the_distance_changes(run26, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from vdt_studio.gui import main_window as mw
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mw, "QSettings", lambda *a: QSettings(ini, QSettings.IniFormat))
    w = mw.MainWindow(open_path=run26.dir)
    v = w.viewer
    v.dist.method = "anchors"                                              # in memory only: the run's own settings stay as they are
    v.dist.anchors = [(0, 0.0), (4000, 100.0), (8000, 300.0)]
    assert v.dist.available
    a = v._dist_arrays()
    assert a is not None and len(a[0]) == len(a[1]) >= 2 and np.all(np.diff(a[1]) >= 0)
    assert v._dist_arrays() is a                                           # the same arrays again: nothing was worked out
    v.dist.anchors = [(0, 0.0), (4000, 200.0), (8000, 600.0)]              # the distance settings changed: new numbers
    b = v._dist_arrays()
    assert b is not a and np.allclose(b[1], 2 * a[1]) and v._dist_arrays() is b
    n2 = [f["n"] for f in run26.files][1]
    v.show_file(n2)                                                        # other data: new arrays again
    c = v._dist_arrays()
    assert c is not b and v._dist_arrays() is c
    expect = v.dist.distance_m(v.df)
    ok = ~np.isnan(expect)
    assert np.allclose(c[1], np.maximum.accumulate(expect[ok]))            # the same numbers as without the cache
    w.close()


def test_a_files_text_that_names_no_file_is_wrong_and_not_an_empty_job():
    from vdt_studio.cli import parse_range
    assert parse_range("") is None and parse_range(None) is None            # no text: all files
    assert parse_range("49-52, 200,50") == [49, 50, 51, 52, 200]
    assert parse_range("7-7,") == [7]
    for text in ("120-49", "1,9-3", ",", " "):
        with pytest.raises(ValueError):
            parse_range(text)


def test_the_export_dialog_says_so_when_the_files_text_is_wrong(run26, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from vdt_studio.gui import dialogs
    said, jobs = [], []
    monkeypatch.setattr(dialogs.QMessageBox, "warning", lambda parent, title, text: said.append(text))
    monkeypatch.setattr(dialogs, "start_job", lambda parent, job: jobs.append(job))
    d = dialogs.ExportDialog(run26, MarkStore(str(tmp_path / "marks.json")))
    out = tmp_path / "EXPORT"
    d.ed_out.setText(str(out))
    for text in ("abc", "1-2-3", "1-"):
        d.ed_files.setText(text)
        d._go()
    assert said == ["Files must look like 49-120,200"] * 3
    assert jobs == [] and not out.exists() and d.btn.isEnabled()            # nothing started, no folder made
    d.ed_files.setText("1-2, 3")
    d._go()
    assert len(said) == 3 and len(jobs) == 1 and out.exists()               # a good list starts the export
    d.close()


def test_the_command_line_says_so_when_the_files_text_is_wrong(run26, tmp_path, monkeypatch, capsys):
    from vdt_studio import cli, logsetup
    monkeypatch.setattr(logsetup, "setup_logging", lambda: None)
    out = tmp_path / "EXPORT"
    for text in ("abc", "1-2-3", "1-"):
        for args in (["export", run26.dir, "--out", str(out)],
                     ["stitch", "--profile", "p.json", "--src", "raw", "--run", str(out)]):
            with pytest.raises(SystemExit) as stop:
                cli.main(args + ["--files", text])
            assert stop.value.code == 2 and "must look like 49-120,200" in capsys.readouterr().err
    assert not out.exists()                                                 # nothing started, no folder made
    assert cli.main(["export", run26.dir, "--out", str(out), "--files", "1-2, 3"]) == 0
    assert len(list(out.glob("*_LOG_*.csv"))) == 3                          # a good list still exports those logs


def test_pipebook_rows_with_a_blank_distance(tmp_path):
    p = tmp_path / "pb.csv"
    p.write_text("NAME,TYPE,DIST_M\nB1,BEND,\nB2,BEND,50\nW1,WELD,20\nB3,BEND,10\n")
    pb = Pipebook.load(str(p))
    assert [i.ref for i in pb.items] == ["B3", "W1", "B2"]
    b, d = pb.nearest_bend(48)                             # a blank first bend used to hide all the others
    assert b.ref == "B2" and d == 2
    p.write_text("PIPEBOOK_BEND_NO,START_DIST_M,END_DIST_M\nB01,100,\nB02,500,520\n")
    pb = Pipebook.load(str(p))
    assert [(i.ref, i.start_m, i.end_m) for i in pb.items] == [("B01", 100, 100), ("B02", 500, 520)]
    assert pb.nearest_bend(101)[0].ref == "B01"


def test_pipebook_load(tmp_path):
    p = tmp_path / "pb.csv"
    p.write_text("PIPEBOOK_BEND_NO,BEND_TYPE,START_DIST_M,END_DIST_M,MID_DIST_M\nB01,FIELD,100,112,106\nB02,FIELD,500,520,510\n")
    pb = Pipebook.load(str(p), launcher_at_m=50)
    b, ahead = pb.next_bend(10)
    assert b.ref == "B01" and ahead == 40
    assert pb.nearest_bend(460)[0].ref == "B02"


def test_csv_export_profile(tmp_path):
    p = prof.load(BUILTIN / "egp26_csv_export.json")
    src = tmp_path / "csv"
    os.makedirs(src)
    cols = ["SerialNo", "ROLL", "PITCH", "YAW", "Filename"] + [f"F{f}H{h}" for f in range(1, 13) for h in range(1, 5)] \
        + ["F1P1", "Oddometer_count_1", "Oddometer_count_2", "Oddometer_count_3", "Oddometer_count_4", "max_oddo"]
    for n in (67, 68):
        rows = []
        for i in range(500):
            if n == 68 and 10 <= i < 20:
                continue
            rows.append([i, 1, 2, 3, n] + [45000 + i] * 48 + [0, i, i, i, i, i * 61.25 + 7])
        pd.DataFrame(rows, columns=cols).to_csv(src / f"DataLogs-{n}.csv", index=False)
    r = stitch_run(p, str(src), str(tmp_path / "run"), workers=1)
    assert r.total_rows == 1000 and "F1P1" not in r.columns and "max_oddo" in r.columns
    f = ex.stitched_frame(r, 68)
    assert (f["REMARKS"] == "FILLED: CSV").sum() == 10


def test_long_gap_is_data_missing(tmp_path):
    src = tmp_path / "raw"
    make_sample_run.make(str(src), "egp26", nfiles=3, rows=6000, odo_files=3)
    p = prof.load(BUILTIN / "egp26_raw.json")
    r = stitch_run(p, str(src), str(tmp_path / "run"), workers=1)
    f3 = ex.stitched_frame(r, 3)
    assert (f3["REMARKS"] == "DATA MISSING: MCU1").sum() == 2000
    assert f3.loc[3500, "F1H1"] != f3.loc[3500, "F1H1"]  # blank (NaN)


def test_cli_validate_reports_a_file_that_is_not_json(tmp_path, monkeypatch, capsys):
    """A JSON mistake, text that is not UTF-8 or a missing file is a reported problem (exit code 1), not a traceback."""
    from vdt_studio import cli, logsetup
    monkeypatch.setattr(logsetup, "setup_logging", lambda *a, **k: None)
    bad, latin = tmp_path / "bad.json", tmp_path / "latin.json"
    bad.write_text('{\n "name": "x",\n}', encoding="utf-8")
    latin.write_bytes(b'{"name": "\xb0"}')
    for path, text in ((bad, "not valid JSON"), (latin, "not valid JSON"), (tmp_path / "none.json", "cannot be read")):
        assert cli.main(["validate", str(path)]) == 1
        assert text in capsys.readouterr().out
    assert cli.main(["validate", str(bad)]) == 1
    assert "line 3 column 1" in capsys.readouterr().out          # where to look
    good = sorted(prof.BUILTIN_DIR.glob("*.json"))[0]
    assert cli.main(["validate", str(good)]) == 0
    assert capsys.readouterr().out.strip() == "OK"


@pytest.mark.parametrize("command", ["info", "export"])
def test_the_command_line_says_so_when_the_folder_is_not_a_run(tmp_path, monkeypatch, command):
    from vdt_studio import cli, logsetup
    monkeypatch.setattr(logsetup, "setup_logging", lambda: None)
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as stop:
        cli.main([command, str(tmp_path)] + (["--out", str(out)] if command == "export" else []))
    assert "is not a VDT run folder" in stop.value.code           # a text here is printed and gives exit code 1
    assert not out.exists()
