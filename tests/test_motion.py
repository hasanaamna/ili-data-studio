"""Tool motion tab: data builder, page server and the packaged page."""
import http.client
import json
import os
import re
import threading

import numpy as np
import pandas as pd
import pytest

from vdt_studio.features.marks import Mark, MarkStore
from vdt_studio.motion import builder, server
from vdt_studio.profiles import profile as prof
from vdt_studio.stitch.stitcher import stitch_run
import make_sample_run

BUILTIN = prof.BUILTIN_DIR


@pytest.fixture(scope="module")
def run26(tmp_path_factory):
    src = tmp_path_factory.mktemp("raw26m")
    make_sample_run.make(str(src), "egp26", nfiles=3, rows=6000)
    rd = tmp_path_factory.mktemp("run26m")
    return stitch_run(prof.load(BUILTIN / "egp26_raw.json"), str(src), str(rd), workers=2)


@pytest.fixture(scope="module")
def wheel_dir(run26, tmp_path_factory):
    """CSV copies of the logs with the four wheel columns: moves at 0.6 m/s for 1.3 s, then stands for 0.7 s."""
    d = tmp_path_factory.mktemp("wheels")
    for f in run26.files:
        rows = f["rows"]
        step = np.where(np.arange(rows) % 3000 < 2000, 0.4, 0.0)
        cum = np.cumsum(step) + 5000.0 * f["n"]
        pd.DataFrame({"ODDO1": cum, "ODDO2": cum, "ODDO3": cum, "ODDO4": cum}).to_csv(d / f"DataLogs-{f['n']}.csv", index=False)
    return str(d)


def test_no_wheel_data_is_reported(run26):
    with pytest.raises(builder.NoWheels):
        builder.Wheels.for_run(run26)


def test_build_run_without_marks(run26, wheel_dir):
    before = set(os.listdir(run26.dir))
    res = builder.build(run26.dir, wheel_dir=wheel_dir)
    assert res["logs"] == 3 and not res["warnings"]
    assert set(os.listdir(run26.dir)) - before == {"motion"}            # only a new folder, nothing of the run changed
    meta = builder.read_meta(run26.dir)
    assert meta["logs"] == 3 and meta["wheels"]["kind"] == "csv" and meta["marks"] == 0
    d = builder.data_dir(run26.dir)
    ov = json.load(open(os.path.join(d, "overview.json")))
    assert (ov["first"], ov["last"]) == (1, 3) and len(ov["logs"]) == 3 and ov["marks"] == []
    assert ov["meta"]["mfirst"] is None and ov["arm_ids"] == [1, 2, 3, 5, 6, 7, 9, 10, 11]
    assert isinstance(ov["sumtext"], str) and ov["total"] == pytest.approx(3 * 6000 / 1500, abs=0.3)
    rec = json.load(open(os.path.join(d, "logs_000.json")))[0]
    assert len(rec["v"]) == rec["nb"] == len(rec["sb"]) == len(rec["roll"]) and len(rec["arms"]) == 9
    v = np.array(rec["v"]) / rec["sv"]
    assert 0.5 < np.median(v[: 25]) < 0.7                                  # 0.6 m/s while the wheels turn
    assert v[30:36].max() < 0.1                                            # then still


def test_build_with_marks_and_gaps(run26, wheel_dir):
    st = MarkStore(run26.marks_path)
    for c in (2000, 4000, 8000):
        st.add(Mark("GIRTH_WELD", c, comment="auto weld HIGH: 30/30 live arms, strength 9.5", source="suggested"))
    st.add(Mark("BEND_FIELD", 5000, 5600))                                  # other marks are not weld marks
    builder.build(run26.dir, wheel_dir=wheel_dir)
    ov = json.load(open(os.path.join(builder.data_dir(run26.dir), "overview.json")))
    assert len(ov["marks"]) == 3 and ov["marks"][0][1] is None
    assert ov["meta"]["marks_auto"] == 3 and ov["meta"]["marks_hand"] == 0 and (ov["meta"]["mfirst"], ov["meta"]["mlast"]) == (1, 2)
    recs = json.load(open(os.path.join(builder.data_dir(run26.dir), "logs_000.json")))
    m = recs[0]["marks"][0]
    assert m["i"] == 2000 // 75 and m["gap"] is None and m["s"] == 9.5 and m["hi"] == 1
    assert recs[0]["marks"][1]["gap"] is not None
    sig = builder.marks_signature(run26.dir)
    assert builder.read_meta(run26.dir)["marks_sig"] == sig


def test_cancel_leaves_nothing_new(run26, wheel_dir, tmp_path):
    keep = builder.read_meta(run26.dir)
    stop = threading.Event()
    stop.set()
    assert builder.build(run26.dir, wheel_dir=wheel_dir, cancel=stop) == {"cancelled": True}
    assert builder.read_meta(run26.dir) == keep                            # the earlier data is still there


def test_wheels_from_the_run_itself(tmp_path):
    """A run made from CSV exports has the wheel counters as columns; no extra folder is needed."""
    p = prof.load(BUILTIN / "egp26_csv_export.json")
    src = tmp_path / "csv"
    os.makedirs(src)
    cols = ["SerialNo", "ROLL", "PITCH", "YAW", "Filename"] + [f"F{f}H{h}" for f in range(1, 13) for h in range(1, 5)] \
        + ["F1P1", "Oddometer_count_1", "Oddometer_count_2", "Oddometer_count_3", "Oddometer_count_4", "max_oddo"]
    for n in (10, 11):
        rows = [[i, 1, 2, 3, n] + [45000 + 3 * i] * 48 + [0] + [100 * n + i * 0.01] * 4 + [i * 61.25 + 7] for i in range(4000)]
        pd.DataFrame(rows, columns=cols).to_csv(src / f"DataLogs-{n}.csv", index=False)
    r = stitch_run(p, str(src), str(tmp_path / "run"), workers=1)
    res = builder.build(r.dir)
    assert res["logs"] == 2 and builder.read_meta(r.dir)["wheels"]["kind"] == "run"
    rec = json.load(open(os.path.join(builder.data_dir(r.dir), "logs_010.json")))[0]
    assert np.median(np.array(rec["v"]) / 100.0) == pytest.approx(0.01 * 61.25 * 1500 / 1000, rel=0.05)   # 0.92 m/s
    odo = builder.load_odo(r.dir)                                          # 2 logs x 4000 rows x 0.6125 mm
    assert odo.total == pytest.approx(2 * 4000 * 0.6125 / 1000, rel=0.1) and odo.info["wheels"].startswith("the run's own")


def test_odometer_distance_table(run26, wheel_dir, tmp_path):
    assert builder.load_odo(str(tmp_path)) is None                          # nothing built in an empty folder
    builder.build(run26.dir, wheel_dir=wheel_dir)
    odo = builder.load_odo(run26.dir)
    assert odo is not None and odo.counters[0] == 0 and odo.metres[0] == 0.0
    assert np.all(np.diff(odo.counters) > 0) and np.all(np.diff(odo.metres) >= 0)        # runs forward, never back
    assert 0.0 < odo.total <= 3 * 1.6 + 0.1                                 # per log the wheels turn 4000 of 6000 rows at 0.4 mm
    assert builder.read_meta(run26.dir)["odo_total_m"] == pytest.approx(odo.total)
    assert odo.at(0) == 0.0 and odo.at(-5) == 0.0 and odo.at(10 ** 9) == pytest.approx(odo.total)
    c = np.array([1000, 5000, 9000])
    assert odo.at(c).shape == (3,) and np.all(np.diff(odo.at(c)) >= 0)
    assert odo.info["wheels"].startswith("CSV copies")
    assert set(os.listdir(os.path.join(run26.dir, "motion"))) >= {"odo.npz", "data", "settings.json"}


def test_odometer_table_interpolates_and_a_bad_file_is_ignored(tmp_path):
    t = builder.OdoTable([0, 100, 200], [0.0, 1.0, 3.0])
    assert t.at([50, 150, -5, 500]).tolist() == [0.5, 2.0, 0.0, 3.0] and t.total == 3.0
    os.makedirs(tmp_path / "motion")
    (tmp_path / "motion" / "odo.npz").write_bytes(b"this is not a table")
    assert builder.load_odo(str(tmp_path)) is None


def test_server_serves_the_page_and_the_data_only(run26):
    builder.build(run26.dir, wheel_dir=None)                               # settings remember the wheel folder
    srv = server.get_server()
    srv.data_dir = builder.data_dir(run26.dir)

    def get(path, host=None):
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        c.request("GET", path, headers={"Host": host or f"127.0.0.1:{srv.port}"})
        r = c.getresponse()
        r.read()
        return r.status

    assert get("/index.html?theme=light") == 200 and get("/") == 200
    assert get("/data/overview.json") == 200 and get("/data/logs_000.json") == 200
    for bad in ("/data/../run.json", "/data/..%2Frun.json", "/..%5Crun.json", "/data/", "/%2e%2e/%2e%2e/windows/win.ini"):
        assert get(bad) == 404, bad
    assert get("/index.html", host="evil.example.com") == 403


def test_packaged_page_is_offline_and_generic():
    html = open(os.path.join(server.PAGE_DIR, "index.html"), encoding="utf-8").read()
    assert not re.search(r"https?://", html)                               # no web fonts or other requests: the Studio is offline
    assert "fetch(\"data/overview.json\")" in html and "138" not in html and "154" not in html
