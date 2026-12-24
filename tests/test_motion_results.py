"""Tool motion rebuild: the per-log results kept in motion/records.json, the weld marks placed again on top of them, and the
cases where the kept results must not be used (a changed data log, wheel copy, wheel folder or program)."""
import json
import os
import shutil
import threading

import numpy as np
import pandas as pd
import pytest

from vdt_studio.features.marks import Mark, MarkStore
from vdt_studio.motion import builder
from vdt_studio.profiles import profile as prof
from vdt_studio.stitch.stitcher import stitch_run
import make_sample_run

BUILTIN = prof.BUILTIN_DIR


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """A stitched run of 3 data logs and CSV copies with the wheel columns (the tool moves, stands, moves again)."""
    src = tmp_path_factory.mktemp("rawres")
    make_sample_run.make(str(src), "egp26", nfiles=3, rows=6000)
    rd = tmp_path_factory.mktemp("runres")
    run = stitch_run(prof.load(BUILTIN / "egp26_raw.json"), str(src), str(rd), workers=1)
    wd = tmp_path_factory.mktemp("wheelsres")
    for f in run.files:
        step = np.where(np.arange(f["rows"]) % 3000 < 2000, 0.4, 0.0)
        cum = np.cumsum(step) + 5000.0 * f["n"]
        pd.DataFrame({"ODDO1": cum, "ODDO2": cum * 1.001, "ODDO3": cum, "ODDO4": cum}).to_csv(wd / f"DataLogs-{f['n']}.csv", index=False)
    return str(rd), str(wd)


@pytest.fixture()
def fresh(base, tmp_path):
    """A private copy of the run and of the wheel copies, so a test can change them."""
    rd, wd = base
    shutil.copytree(rd, tmp_path / "run")
    shutil.copytree(wd, tmp_path / "wheels")
    return str(tmp_path / "run"), str(tmp_path / "wheels")


def add_marks(run_dir, counters=(2000, 4000, 8000), source="suggested"):
    st = MarkStore(os.path.join(run_dir, "marks.json"))
    for c in counters:
        st.add(Mark("GIRTH_WELD", c, comment="auto weld HIGH: 30/30 live arms, strength 9.5", source=source))


def data_files(run_dir):
    """Every motion data file as text, without what is meant to differ between two builds (when it was built, how long it took)."""
    d = builder.data_dir(run_dir)
    out = {}
    for name in sorted(os.listdir(d)):
        txt = open(os.path.join(d, name), encoding="utf-8").read()
        if name in ("meta.json", "overview.json"):
            obj = json.loads(txt)
            for tgt in (obj, obj.get("meta", {})):
                for k in ("built", "seconds", "run"):
                    tgt.pop(k, None)
            txt = json.dumps(obj, sort_keys=True)
        out[name] = txt
    z = np.load(builder.odo_path(run_dir))
    out["odo"] = (z["counter"].tolist(), z["metres"].tolist())
    return out


def kept(run_dir):
    return os.path.join(run_dir, "motion", builder.RESULTS_FILE)


def test_the_first_build_reads_the_logs_and_keeps_the_results(fresh):
    rd, wd = fresh
    res = builder.build(rd, wheel_dir=wd)
    assert res["logs_read"] is True and os.path.exists(kept(rd))
    head = open(kept(rd), encoding="utf-8").readline()
    sig = json.loads(head)
    assert [f[0] for f in sig["files"]] == [1, 2, 3] and sig["wheels"][0] == "csv" and sig["rate"] == 1500.0


def test_a_rebuild_after_new_marks_does_not_read_the_logs_and_gives_what_a_full_build_gives(fresh):
    rd, wd = fresh
    builder.build(rd, wheel_dir=wd)
    add_marks(rd)
    add_marks(rd, (3500, 9000), source="hand")
    again = builder.build(rd)                                          # the wheel folder is remembered in settings.json
    assert again["logs_read"] is False and again["logs"] == 3
    quick = data_files(rd)
    ov = json.loads(quick["overview.json"])
    assert len(ov["marks"]) == 5 and ov["meta"]["marks_auto"] == 3 and ov["meta"]["marks_hand"] == 2
    os.remove(kept(rd))                                                # nothing kept: the logs are read again
    full = builder.build(rd)
    assert full["logs_read"] is True
    assert data_files(rd) == quick                                     # same data, same odometer, byte for byte
    sig = builder.marks_signature(rd)
    assert builder.read_meta(rd)["marks_sig"] == sig


def test_gaps_between_marks_run_on_through_the_logs_from_kept_results(fresh):
    rd, wd = fresh
    builder.build(rd, wheel_dir=wd)
    add_marks(rd, (1000, 5000, 7000, 13000))                           # logs 1 and 3 (6000 rows a log)
    assert builder.build(rd)["logs_read"] is False
    recs = [r for f in sorted(os.listdir(builder.data_dir(rd))) if f.startswith("logs_") for r in json.load(open(os.path.join(builder.data_dir(rd), f)))]
    gaps = [m["gap"] for r in recs for m in r["marks"]]
    assert gaps[0] is None and all(g is not None and g >= 0 for g in gaps[1:]) and len(gaps) == 4


@pytest.mark.parametrize("what", ["a data log", "a wheel copy", "the wheel folder", "the program", "the settings"])
def test_changed_input_means_the_logs_are_read_again(fresh, what, monkeypatch, tmp_path):
    rd, wd = fresh
    builder.build(rd, wheel_dir=wd)
    folder = None
    if what == "a data log":
        part = os.path.join(rd, "parts", "part_00002.parquet")
        st = os.stat(part)
        os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    elif what == "a wheel copy":
        csv = os.path.join(wd, "DataLogs-3.csv")
        df = pd.read_csv(csv)
        df["ODDO1"] = df["ODDO1"] * 2.0                                # other wheel values: other speeds
        df.to_csv(csv, index=False)
    elif what == "the wheel folder":
        folder = str(tmp_path / "other_wheels")
        shutil.copytree(wd, folder)
    elif what == "the program":
        monkeypatch.setattr(builder, "_CODE_FINGERPRINT", ["another version of the program"])
    elif what == "the settings":
        monkeypatch.setattr(builder, "RESULTS_VERSION", builder.RESULTS_VERSION + 1)
        monkeypatch.setattr(builder, "_CODE_FINGERPRINT", [])
    res = builder.build(rd, wheel_dir=folder)
    if what == "the settings":
        assert res["logs_read"] is True
    else:
        assert res["logs_read"] is True and res["logs"] == 3
    assert builder.build(rd, wheel_dir=folder)["logs_read"] is False   # and the new results are kept in turn


def test_a_changed_wheel_copy_changes_the_motion(fresh):
    rd, wd = fresh
    builder.build(rd, wheel_dir=wd)
    before = data_files(rd)
    csv = os.path.join(wd, "DataLogs-2.csv")
    df = pd.read_csv(csv)
    df[["ODDO1", "ODDO2", "ODDO3", "ODDO4"]] = 0.0                      # the wheels never turn in log 2
    df.to_csv(csv, index=False)
    builder.build(rd)
    after = data_files(rd)
    assert after["logs_000.json"] != before["logs_000.json"]
    rec = [r for r in json.loads(after["logs_000.json"]) if r["n"] == 2][0]
    assert max(rec["v"]) == 0


@pytest.mark.parametrize("damage", ["empty", "text", "cut", "other signature", "no logs", "log missing"])
def test_a_damaged_or_foreign_file_of_kept_results_is_ignored(fresh, damage):
    rd, wd = fresh
    builder.build(rd, wheel_dir=wd)
    good = data_files(rd)
    raw = open(kept(rd), "rb").read()
    head, body = raw.split(b"\n", 1)
    if damage == "empty":
        raw = b""
    elif damage == "text":
        raw = b"this is not a result file\n{}"
    elif damage == "cut":
        raw = raw[: len(raw) // 2]
    elif damage == "other signature":
        raw = json.dumps({"code": "x"}).encode() + b"\n" + body
    elif damage == "no logs":
        raw = head + b"\n" + json.dumps({"warnings": [], "logs": {}}).encode()
    elif damage == "log missing":
        obj = json.loads(body)
        obj["logs"].pop("2")
        raw = head + b"\n" + json.dumps(obj).encode()
    open(kept(rd), "wb").write(raw)
    res = builder.build(rd)
    assert res["logs_read"] is True and data_files(rd) == good         # read again, and the same data comes out
    assert builder.build(rd)["logs_read"] is False


def test_nothing_kept_when_the_folder_cannot_be_written(fresh, monkeypatch):
    rd, wd = fresh
    real_replace = os.replace

    def refuse(src, dst):
        if str(dst).endswith(builder.RESULTS_FILE):
            raise OSError("disk full")
        return real_replace(src, dst)
    monkeypatch.setattr(os, "replace", refuse)
    res = builder.build(rd, wheel_dir=wd)                               # the build itself still works
    assert res["logs"] == 3 and not os.path.exists(kept(rd))
    monkeypatch.undo()
    assert builder.build(rd)["logs_read"] is True


def test_a_log_that_is_too_short_is_left_out_every_time(base, tmp_path):
    rd, wd = base
    run = tmp_path / "run"
    shutil.copytree(rd, run)
    import pyarrow.parquet as pq
    part = run / "parts" / "part_00002.parquet"
    t = pq.read_table(part)
    pq.write_table(t.slice(0, 120), part)                               # log 2 keeps 120 rows: below two blocks of 0.1 s
    from vdt_studio.storage.run import Run
    Run(str(run)).rebuild_index()
    first = builder.build(str(run), wheel_dir=wd)
    assert first["logs"] == 2 and first["logs_read"] is True and any("log 2 is too short" in w for w in first["warnings"])
    add_marks(str(run), (2000,))
    second = builder.build(str(run))
    assert second["logs_read"] is False and second["logs"] == 2 and second["warnings"] == first["warnings"]
    assert builder.read_meta(str(run))["logs"] == 2


def test_cancelling_works_with_and_without_kept_results(fresh):
    rd, wd = fresh
    stop = threading.Event()
    stop.set()
    assert builder.build(rd, wheel_dir=wd, cancel=stop) == {"cancelled": True}
    assert not os.path.exists(kept(rd)) and builder.read_meta(rd) is None
    builder.build(rd, wheel_dir=wd)
    assert builder.build(rd, cancel=stop) == {"cancelled": True}        # the earlier data stays
    assert builder.read_meta(rd)["logs"] == 3


def test_progress_is_reported_per_log_and_once_for_kept_results(fresh):
    rd, wd = fresh
    seen = []
    builder.build(rd, wheel_dir=wd, progress=lambda k, n, m: seen.append((k, n, m)))
    assert [s[2] for s in seen] == ["data log 1", "data log 2", "data log 3", "summary"] and seen[-1][:2] == (3, 3)
    seen.clear()
    builder.build(rd, progress=lambda k, n, m: seen.append((k, n, m)))
    assert seen == [(3, 3, "summary")]


def test_a_wheel_copy_that_cannot_be_read_stops_the_build_as_before(fresh):
    rd, wd = fresh
    with open(os.path.join(wd, "DataLogs-2.csv"), "w") as fh:
        fh.write("a,b\n1,2\n")                                          # no wheel columns
    with pytest.raises(Exception) as e:
        builder.build(rd, wheel_dir=wd)
    assert "ODDO" in str(e.value) or "Usecols" in str(e.value)


def test_missing_wheel_copy_of_one_log_is_reported_and_kept(fresh):
    rd, wd = fresh
    os.remove(os.path.join(wd, "DataLogs-3.csv"))
    first = builder.build(rd, wheel_dir=wd)
    assert first["warnings"] == ["no wheel data for log 3"]
    add_marks(rd)
    second = builder.build(rd)
    assert second["logs_read"] is False and second["warnings"] == first["warnings"]
    shutil.copy(os.path.join(wd, "DataLogs-2.csv"), os.path.join(wd, "DataLogs-3.csv"))     # the copy turns up
    third = builder.build(rd)
    assert third["logs_read"] is True and third["warnings"] == []


def _original_fill(S):
    """What the build did before it looked for gaps first."""
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        med = np.nanmedian(S, axis=0)
    return np.where(np.isnan(S), np.where(np.isnan(med), 0.0, med), S)


@pytest.mark.parametrize("case", ["no gaps", "some gaps", "a sensor with no value", "all gaps", "short", "column order"])
def test_gaps_are_filled_as_before(case):
    rng = np.random.default_rng(7)
    S = rng.normal(45000, 300, (4000, 12))
    if case == "some gaps":
        S[rng.integers(0, 4000, 50), rng.integers(0, 12, 50)] = np.nan
        S[10:25, 3] = np.nan
    elif case == "a sensor with no value":
        S[:, 5] = np.nan
        S[7, 0] = np.nan
    elif case == "all gaps":
        S[:] = np.nan
    elif case == "short":
        S = S[:300].copy()
        S[4, 2] = np.nan
    elif case == "column order":
        S = np.asfortranarray(S)                                        # a frame converted to an array can come this way
        S[11, 7] = np.nan
    got, want = builder._fill_gaps(S), _original_fill(S)
    assert got.dtype == want.dtype and got.shape == want.shape and np.array_equal(got, want)
    assert got.flags.c_contiguous == want.flags.c_contiguous and got.flags.f_contiguous == want.flags.f_contiguous
    assert not np.isnan(got).any()
