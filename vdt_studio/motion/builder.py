"""Builds the data behind the "Tool motion" tab (2D / 3D replay) for one run.

For every data log of the run it works out how the tool moved:

  speed        median of the four odometer wheels, 20 readings a second (a wheel can slip: this is the wheels' speed)
  all-sensor   how strongly all live sensors changed together, in units of their usual noise (the "bump" signal)
  arm kicks    the same per sensor arm
  IMU          roll / pitch / yaw
  weld marks   the run's GIRTH_WELD marks, with the distance to the previous mark
  stops, shoots, lurching, kind of log (keeps moving / stuck and shoot / slow with stops / hardly moving)

and a whole-run overview with a short plain-language summary.  The result is written as JSON to
<run>/motion/data/ and is shown by resources/motion/index.html.  The run's own files are never changed.

It also writes <run>/motion/odo.npz, the odometer distance (m) of every COUNTER of the run (OdoTable), which the
data viewer shows under the mouse pointer.

The wheel counters (mm) come either from the run itself (profiles with ODO1..ODO4 distance columns) or from
the CSV copies of the data logs (DataLogs-N.csv, columns ODDO1..ODDO4).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from ..features.marks import MarkStore
from ..storage.run import Run, stitch_part

log = logging.getLogger("vdt.motion")

DATA_VERSION = 1
CLOSE_M = 8.0          # a weld mark closer than this to the previous mark is "close" (pipe joints are about 12 m)
STILL = 0.15           # m/s: slower than this counts as still
SHOOT_PEAK = 3.0       # m/s that a restart must reach ...
SHOOT_FAST = 2.0       # ... with at least 10 blocks (0.5 s) above this speed, within 6 s of the restart
MIN_TRAVEL = 5.0       # m: a log with less travel than this is "hardly moving"
WHEEL_COLS = ["ODDO1", "ODDO2", "ODDO3", "ODDO4"]
CHUNK = 10             # logs per data file
MOTION_DIR = "motion"
ODO_FILE = "odo.npz"   # odometer distance of every COUNTER of the run (see OdoTable)
RESULTS_FILE = "records.json"   # per-log results of the last build, so a rebuild after new weld marks does not read the logs again
RESULTS_VERSION = 1             # change it when _log_core changes (the code fingerprint in the file does that too, where the source is there)


class MotionError(Exception):
    """Something the user can fix (missing wheel data, unsuitable sensors ...)."""


class NoWheels(MotionError):
    """No wheel counters found for this run."""


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------------------------- paths / settings
def motion_dir(run_dir) -> str:
    return os.path.join(run_dir, MOTION_DIR)


def data_dir(run_dir) -> str:
    return os.path.join(motion_dir(run_dir), "data")


def load_settings(run_dir) -> dict:
    try:
        with open(os.path.join(motion_dir(run_dir), "settings.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_settings(run_dir, settings: dict):
    os.makedirs(motion_dir(run_dir), exist_ok=True)
    with open(os.path.join(motion_dir(run_dir), "settings.json"), "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=1)


def read_meta(run_dir):
    """meta.json of the built data, or None when nothing (usable) is built."""
    try:
        with open(os.path.join(data_dir(run_dir), "meta.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        return None
    if meta.get("version") != DATA_VERSION or not os.path.exists(os.path.join(data_dir(run_dir), "overview.json")):
        return None
    return meta


def marks_signature(run_dir):
    """[size, modified time] of marks.json, to tell whether the marks changed after the data was built."""
    try:
        st = os.stat(os.path.join(run_dir, "marks.json"))
        return [st.st_size, int(st.st_mtime)]
    except OSError:
        return None


# --------------------------------------------------------------------------------------------- odometer distance
def odo_path(run_dir) -> str:
    return os.path.join(motion_dir(run_dir), ODO_FILE)


class OdoTable:
    """Odometer distance (m) at every COUNTER of a run, from the wheel counters.

    The wheels also count while the tool stands still (and some wheels over- or under-count when it runs fast), so
    the distance is summed per 0.1 s block from the fastest wheel, and only while the sensor arms really move.
    0 m is the first row of the run.  Between the table points the distance is interpolated.
    """

    def __init__(self, counters, metres, info=None):
        self.counters = np.asarray(counters, np.float64)
        self.metres = np.asarray(metres, np.float64)
        self.info = dict(info or {})

    def at(self, counter):
        """Distance in metres at a COUNTER (number or array); beyond the ends of the run the first / last value."""
        return np.interp(np.asarray(counter, np.float64), self.counters, self.metres)

    @property
    def total(self) -> float:
        return float(self.metres[-1]) if len(self.metres) else 0.0


def load_odo(run_dir):
    """The run's odometer distance table (written by build()), or None when it has not been built."""
    path = odo_path(run_dir)
    if not os.path.exists(path):
        return None
    try:
        with np.load(path) as z:
            c, m = z["counter"], z["metres"]
            info = {k: str(z[k]) for k in ("built", "wheels") if k in z.files}
    except Exception as e:                                          # damaged file: the viewer simply shows no odometer
        log.warning("odometer distance table %s could not be read: %s", path, e)
        return None
    if len(c) < 2 or len(c) != len(m):
        return None
    return OdoTable(c, m, info)


def _write_odo(run, d_state, wheels, built):
    """Writes <run>/motion/odo.npz from the per-log distance tables collected while the logs were read."""
    parts = d_state.get("odo", {})
    cs, ms = [], []
    for f in run.files:
        t = parts.get(f["n"])
        if t is not None:
            cs.append(np.asarray(t[0], np.int64) + int(f["offset"]))
            ms.append(np.asarray(t[1], np.float64))
    if not cs:
        return None
    c, m = np.concatenate(cs), np.concatenate(ms)
    keep = np.concatenate([[True], np.diff(c) > 0])                # the points must run forward
    c, m = c[keep], np.maximum.accumulate(m[keep])
    mdir = motion_dir(run.dir)
    os.makedirs(mdir, exist_ok=True)
    path = odo_path(run.dir)
    tmp = path + ".tmp.npz"
    np.savez_compressed(tmp, counter=c, metres=m, built=built, wheels=wheels.describe())
    os.replace(tmp, path)
    return float(m[-1])


# --------------------------------------------------------------------------------------------- wheels
def _find_csv_folder(base, n, depth=4):
    want = f"DataLogs-{n}.csv".lower()
    if not base or not os.path.isdir(base):
        return None
    base = os.path.abspath(base)
    root_depth = base.rstrip(os.sep).count(os.sep)
    for dp, dns, fns in os.walk(base):
        if dp.count(os.sep) - root_depth >= depth:
            dns[:] = []
        if any(f.lower() == want for f in fns):
            return dp
    return None


class Wheels:
    """The odometer wheel counters of a run, in mm."""

    def __init__(self, kind, run, folder=None, cols=None):
        self.kind, self.run, self.folder, self.cols = kind, run, folder, cols or []

    @classmethod
    def for_run(cls, run, folder=None):
        n0 = run.file_numbers[0]
        if folder:
            if not os.path.exists(os.path.join(folder, f"DataLogs-{n0}.csv")):
                raise NoWheels(f"The folder {folder} has no DataLogs-{n0}.csv with the wheel columns ODDO1 to ODDO4.")
            return cls("csv", run, folder=folder)
        cols = [(d["column"], float(d.get("scale_mm", 1.0))) for d in run.profile.odometer.get("distance_columns", [])
                if re.match(r"^ODO\d+$", str(d.get("name", "")), re.I) and d.get("column") in run.columns]
        if cols:
            return cls("run", run, cols=cols)
        found = _find_csv_folder(run.get("source"), n0)
        if found:
            return cls("csv", run, folder=found)
        raise NoWheels("This run has no wheel counters of its own. Tool motion needs the CSV copies of the data logs "
                       "(DataLogs-N.csv with the columns ODDO1 to ODDO4). Choose the folder that holds them.")

    def run_columns(self):
        return [c for c, _ in self.cols]

    def read(self, n, df):
        """(rows, wheels) in mm for data log n, or None when this log has no wheel data."""
        if self.kind == "run":
            return df[self.run_columns()].to_numpy(float) * np.array([s for _, s in self.cols])
        path = os.path.join(self.folder, f"DataLogs-{n}.csv")
        if not os.path.exists(path):
            return None
        return pd.read_csv(path, usecols=WHEEL_COLS).to_numpy(float)

    def agreement(self, n, df, column):
        """Share of the first rows where the CSV copy has the same value as the run (checks the rows line up)."""
        if self.kind != "csv" or column not in df:
            return None
        path = os.path.join(self.folder, f"DataLogs-{n}.csv")
        try:
            a = pd.read_csv(path, usecols=[column], nrows=5000)[column].to_numpy(float)
        except (OSError, ValueError):
            return None
        b = df[column].to_numpy(float)[: len(a)]
        k = min(len(a), len(b))
        return float(np.mean(a[:k] == b[:k])) if k else None

    def describe(self):
        return "the run's own odometer columns" if self.kind == "run" else f"CSV copies in {self.folder}"


# --------------------------------------------------------------------------------------------- small maths
class _P:
    """Window sizes in rows, derived from the sample rate (1500 rows a second is the reference)."""

    def __init__(self, rate):
        k = rate / 1500.0
        self.rate = rate
        self.W = max(1, int(round(75 * k)))              # one block = 0.05 s
        self.B = 2 * self.W                              # 0.1 s blocks for the "arms are moving" flag
        self.DT = self.W / rate
        self.BPS = max(1, int(round(1.0 / self.DT)))     # blocks per second
        self.w_hp = max(3, int(round(301 * k)) | 1)
        self.w_sc = max(1, int(round(15 * k)))
        self.enough = int(round(rate))


def _movavg(x, w):
    if x.shape[0] <= w:
        return np.repeat(np.mean(x, axis=0, keepdims=True), x.shape[0], axis=0)
    c = np.cumsum(np.vstack([np.zeros((1, x.shape[1])), x]), axis=0)
    o = (c[w:] - c[:-w]) / w
    pad = w // 2
    return np.vstack([np.repeat(o[:1], pad, 0), o, np.repeat(o[-1:], x.shape[0] - o.shape[0] - pad, 0)])


def _top_period(x, dt, lo=0.3, hi=5.0):
    x = x - np.convolve(x, np.ones(40) / 40, "same")
    F = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    fr = np.fft.rfftfreq(len(x), dt)
    k = (fr >= 1 / hi) & (fr <= 1 / lo)
    i = int(np.argmax(F[k]))
    return float(1 / fr[k][i]), float(F[k][i] / F[k].sum())


def _runs(still):
    """(starts, ends) of the stretches where `still` is True."""
    d = np.diff(np.concatenate(([0], still.astype(np.int8), [0])))
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def _pct(a, b):
    return int(round(100.0 * a / b)) if b else 0


# --------------------------------------------------------------------------------------------- marks
def _weld_marks(run):
    """GIRTH_WELD marks of the run, grouped by data log: {n: [dict(counter, row, s, hi, auto)]}."""
    out = {}
    for m in MarkStore(run.marks_path).of_type("GIRTH_WELD"):
        n, row = run.locate(m.counter)
        c = m.comment or ""
        s = re.search(r"strength\s+([0-9.]+)", c)
        out.setdefault(int(n), []).append({"counter": int(m.counter), "row": int(row), "s": float(s.group(1)) if s else 0.0,
                                           "hi": int("HIGH" in c.upper()), "auto": int(m.source == "suggested")})
    for v in out.values():
        v.sort(key=lambda d: d["counter"])
    return out


# --------------------------------------------------------------------------------------------- one data log
def _live_columns(run):
    live = [c for c in run.sensor_columns if c not in run.profile.not_used]
    arm_of = []
    for c in live:
        m = re.match(r"^F(\d+)H\d+$", c)
        if not m or not 1 <= int(m.group(1)) <= 12:
            raise MotionError(f"Tool motion needs sensors named F<arm>H<n> on a 12-arm tool (such as F1H1); "
                              f"this run has '{c}'.")
        arm_of.append(int(m.group(1)))
    if not live:
        raise MotionError("This run has no live sensors.")
    return live, np.array(arm_of)


def _fill_gaps(S):
    """S with every missing value replaced by the median of its sensor (0 for a sensor without any value)."""
    gap = np.isnan(S)
    fill = np.zeros(S.shape[1])
    if gap.any():                                            # only the sensors that have a gap need their median
        cols = np.flatnonzero(gap.any(axis=0))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            med = np.nanmedian(S[:, cols], axis=0)
        fill[cols] = np.where(np.isnan(med), 0.0, med)
    return np.where(gap, fill, S)


def _log_core(n, S, odo, imu, roll_sd, pitch_sd, p, pool, d_state):
    """Motion record (without the weld marks), statistics and number of rows used of one data log.

    S    (rows, live sensors)   odo (rows, wheels) in mm    imu (rows, 3) roll, pitch, yaw
    pool running state shared by the logs of the run (noise level of logs that hardly move uses the other logs)
    d_state  running distance of the run; this log's table (rows, metres run) goes to d_state["odo"][n]
    Nothing here depends on the weld marks: the results are kept (see _save_results), and a rebuild after new marks only
    places the marks again (_marks_of_log).
    """
    W, B, DT = p.W, p.B, p.DT
    arm_ids, arm_of = pool["arm_ids"], pool["arm_of"]
    N = min(len(S), len(odo))
    S, odo, imu = S[:N], odo[:N], imu[:N]
    nb150 = N // B
    with np.errstate(all="ignore"):
        seg = S[: nb150 * B].reshape(nb150, B, -1)
        rng = np.median(seg.max(1) - seg.min(1), axis=1) if nb150 else np.zeros(0)
    mv = np.zeros(N, bool)
    mv[: nb150 * B] = np.repeat(rng > 100, B)
    arm_moving = float((rng > 100).mean()) if nb150 else 0.0
    hp = S - _movavg(S, p.w_hp)
    enough = mv.sum() >= p.enough
    if enough:
        mad = np.median(np.abs(hp[mv] - np.median(hp[mv], 0)), 0) * 1.4826 + 1e-6
        pool["mad"].append(mad)
    elif pool["mad"]:
        mad = np.median(pool["mad"], 0)
    else:
        mad = np.median(np.abs(hp - np.median(hp, 0)), 0) * 1.4826 + 1e-6
    z = np.abs(hp) / mad
    sc = np.convolve(np.median(z, axis=1), np.ones(p.w_sc) / p.w_sc, mode="same")
    if enough:
        bg = float(np.median(sc[mv]))
        pool["bg"].append(bg)
    elif pool["bg"]:
        bg = float(np.median(pool["bg"]))
    else:
        bg = float(np.median(sc))
    sc = sc / max(bg, 1e-9)
    nb = (N - 1) // W
    inc = np.clip(np.diff(odo[: nb * W + 1: W], axis=0), 0, 500)
    v = np.median(inc, axis=1) / 1000.0 / DT
    sb = sc[: nb * W].reshape(nb, W).max(1)
    zb = z[: nb * W].reshape(nb, W, -1).max(1)
    arms = np.stack([zb[:, arm_of == a].max(1) for a in arm_ids], axis=1)
    ang = imu[: nb * W].reshape(nb, W, 3)[:, W // 2, :]

    # -- the distance run so far, for the gaps between weld marks: fastest wheel while the arms move, 0.1 s blocks
    ob = odo[: nb150 * B].reshape(nb150, B, -1)
    dinc = np.clip(ob[:, -1, :] - ob[:, 0, :], 0, 1000).max(axis=1) * (rng > 100) / 1000.0 if nb150 else np.zeros(0)
    cum = np.concatenate([[0.0], np.cumsum(dinc)]) + d_state["D"]
    xs = np.arange(0, nb150 * B + 1, B)
    d_state.setdefault("odo", {})[n] = (xs, cum)             # rows of this log and the running distance there (for OdoTable)
    d_state["D"] = float(cum[-1])

    # -- statistics
    movb = v > STILL
    s0, s1 = _runs(~movb)
    stops = starts = 0
    for a, b in zip(s0, s1):
        if b - a < p.BPS:
            continue
        if a > 0:
            stops += 1
        if b < nb:
            starts += 1
    mvf = float(movb.mean()) if nb else 0.0
    vm = v[movb]
    p5, p50, p95 = (np.percentile(vm, [5, 50, 95]).tolist() if len(vm) > 20 else [0.0, 0.0, 0.0])
    idx = np.flatnonzero(movb)
    sp = bp = None
    if len(idx) > 300:
        runs = np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)
        runs.sort(key=len, reverse=True)
        r0 = runs[0]
        if len(r0) >= 300:
            sp, _ = _top_period(v[r0], DT)
            bp, _ = _top_period(sb[r0], DT)
    corr = None
    if len(vm) > 100:
        dv = np.abs(np.gradient(v))
        with np.errstate(all="ignore"):
            c = float(np.corrcoef(sb[movb], dv[movb])[0, 1])
        corr = None if np.isnan(c) else round(c, 2)
    ns = nb // p.BPS
    rec = {"n": int(n), "nb": int(nb), "dt": DT, "sv": 100, "ss": 10, "sa": 10, "si": 10,
           "v": np.round(v * 100).astype(int).tolist(),
           "sb": np.clip(np.round(sb * 10), 0, 300).astype(int).tolist(),
           "arms": np.clip(np.round(arms.T * 10), 0, 120).astype(int).tolist(),
           "roll": np.round(ang[:, 0] * 10).astype(int).tolist(), "pitch": np.round(ang[:, 1] * 10).astype(int).tolist(),
           "yaw": np.round(ang[:, 2] * 10).astype(int).tolist()}
    st = {"n": int(n), "nb": int(nb), "moving": mvf, "travel": float(vm.sum() * DT), "stops": stops, "starts": starts,
          "p5": p5, "p50": p50, "p95": p95, "speed_period": sp, "bump_period": bp, "corr": corr,
          "roll_sd": roll_sd, "pitch_sd": pitch_sd, "arm_moving": arm_moving,
          "v1": np.round(v[: ns * p.BPS].reshape(ns, p.BPS).mean(1) * 100).astype(int).tolist(),
          "s1": np.clip(np.round(sb[: ns * p.BPS].reshape(ns, p.BPS).max(1) * 10), 0, 300).astype(int).tolist()}
    return rec, st, N


def _marks_of_log(N, xs, cum, marks, d_state, p):
    """The log's weld marks with their gap to the previous mark (the distance run so far is `cum` at the rows `xs`)."""
    out = []
    for m in marks:
        if m["row"] >= N:
            continue
        D = float(np.interp(m["row"], xs, cum))
        gap = None if d_state["last"] is None else round(D - d_state["last"], 1)
        d_state["last"] = D
        out.append({"i": int(m["row"] // p.W), "gap": gap, "s": round(m["s"], 1), "hi": m["hi"], "auto": m["auto"]})
    return out


def _log_record(n, S, odo, imu, roll_sd, pitch_sd, p, pool, marks, d_state):
    """Motion record and statistics of one data log: _log_core, then this log's weld marks (d_state keeps the last mark)."""
    rec, st, N = _log_core(n, S, odo, imu, roll_sd, pitch_sd, p, pool, d_state)
    xs, cum = d_state["odo"][n]
    rec["marks"] = _marks_of_log(N, xs, cum, marks, d_state, p)
    return rec, st


# --------------------------------------------------------------------------------------------- whole-run overview
def _shoots(v, dt):
    """Stops of 1 s or more, and the shoots (restarts that reach 3 m/s within 6 s). v in m/s per 0.05 s block."""
    nb = len(v)
    vs = np.convolve(np.pad(v, 1, mode="edge"), np.ones(3) / 3, "valid")
    a0, a1 = _runs(~(v > STILL))
    reach, one_s = int(round(6.0 / dt)), int(round(1.0 / dt))
    sh = []
    for a, b in zip(a0, a1):
        if b - a < one_s or b >= nb:
            continue
        w = vs[b: b + reach]
        pk = float(w.max())
        if pk >= SHOOT_PEAK and (w >= SHOOT_FAST).sum() >= 10:
            sh.append([int(b), round(pk, 1), int(a == 0)])
    return sh, vs, a0, a1


def _overview(recs, stats, marks_by_log, arm_ids, p):
    DT = p.DT
    logs, v1, s1, marks_all, shoots_all = [], [], [], [], []
    ctx = []                                  # one row per weld mark, for the speed / burst statistics
    t0 = 0.0
    for n in sorted(stats):
        s, rec = stats[n], recs[n]
        v = np.array(rec["v"]) / rec["sv"]
        nb = len(v)
        sh, vs, a0, a1 = _shoots(v, DT)
        near = np.zeros(nb, bool)
        for a, b in zip(a0, a1):
            if b - a >= p.BPS:
                near[max(0, a - 2 * p.BPS): min(nb, b + 2 * p.BPS)] = True
        use = (v > STILL) & ~near
        cv = float(np.std(v[use]) / np.mean(v[use])) if use.sum() > 200 and np.mean(v[use]) > 0.2 else None
        mv, tr = s["moving"], s["travel"]
        cf = bool(max(s["roll_sd"], s["pitch_sd"]) >= 0.3 or s["arm_moving"] >= 0.02)
        if tr < MIN_TRAVEL or not cf:
            reg = "idle"
        elif len(sh) >= 1:
            reg = "sticky"
        elif mv >= 0.4 and s["stops"] <= 1:
            reg = "steady"
        else:
            reg = "mixed"
        red = sum(1 for m in rec["marks"] if m["gap"] is not None and m["gap"] < CLOSE_M)
        logs.append({"n": n, "t0": round(t0, 2), "dur": round(nb * DT, 2), "ns": len(s["v1"]), "i1": len(v1),
                     "moving": round(mv, 3), "travel": round(tr, 1), "stops": s["stops"], "starts": s["starts"],
                     "shoots": len(sh) if cf else 0, "shoots_raw": len(sh), "p5": round(s["p5"], 2), "p50": round(s["p50"], 2),
                     "p95": round(s["p95"], 2), "corr": s["corr"],
                     "speed_period": None if not s["speed_period"] else round(s["speed_period"], 2),
                     "bump_period": None if not s["bump_period"] else round(s["bump_period"], 2),
                     "marks": len(rec["marks"]), "red": red, "cv": None if cv is None else round(cv, 2), "regime": reg,
                     "conf": int(cf), "am": round(s["arm_moving"], 3), "sh": sh})
        v1 += s["v1"]
        s1 += s["s1"]
        for m in rec["marks"]:
            marks_all.append([round(t0 + m["i"] * DT, 2), m["gap"]])
        if cf:
            for b, pk, _ in sh:
                shoots_all.append([round(t0 + b * DT, 2), pk])
        # context of each weld mark (only shoots in logs where the tool really moves count)
        stops = [(a, b) for a, b in zip(a0, a1) if b - a >= p.BPS]
        burst = int(round(8.0 / DT))
        for m in rec["marks"]:
            i = min(m["i"], nb - 1)
            w2 = v[max(0, i - 2 * p.BPS): i + 2 * p.BPS + 1]
            ctx.append({"n": n, "red": m["gap"] is not None and m["gap"] < CLOSE_M,
                        "vloc": float(np.median(v[max(0, i - p.BPS // 2): i + p.BPS // 2 + 1])),
                        "inburst": bool(cf and any(b <= i <= b + burst for b, _, _ in sh)),
                        "dstop": min([min(abs(i - a), abs(i - b)) for a, b in stops] or [999]) * DT,
                        "cvl": float(np.std(w2) / max(np.mean(w2), 0.05))})
        t0 += nb * DT
    ov = {"first": min(stats), "last": max(stats), "total": round(t0, 2), "arm_ids": [int(a) for a in arm_ids], "logs": logs,
          "v1": v1, "s1": s1, "marks": marks_all, "shoots": shoots_all}
    _summaries(ov, recs, ctx, p)
    return ov


def _summaries(ov, recs, ctx, p):
    logs = ov["logs"]
    ov["summary"] = []
    for k in ("steady", "sticky", "mixed", "idle"):
        ls = [l for l in logs if l["regime"] == k]
        ov["summary"].append({"key": k, "logs": len(ls), "travel": None if k == "idle" else sum(l["travel"] for l in ls),
                              "shoots": sum(l["shoots"] for l in ls), "marks": sum(l["marks"] for l in ls),
                              "red": sum(l["red"] for l in ls)})
    t = pd.DataFrame(ctx, columns=["n", "red", "vloc", "inburst", "dstop", "cvl"]).astype(
        {"n": int, "red": bool, "vloc": float, "inburst": bool, "dstop": float, "cvl": float})
    bins = [("below 0.8 m/s", 0, 0.8), ("0.8 to 1.5 m/s", 0.8, 1.5), ("1.5 to 3 m/s", 1.5, 3), ("above 3 m/s", 3, 99)]
    ov["speedbins"] = []
    for lab, a, b in bins:
        sub = t[(t.vloc > a) & (t.vloc <= b)]
        ov["speedbins"].append({"label": lab, "marks": int(len(sub)), "red": int(sub.red.sum())})
    n_logs = len(logs)
    conf_logs = [l for l in logs if l["conf"] and l["travel"] >= MIN_TRAVEL]
    wheel_only = [l for l in logs if (not l["conf"]) and l["travel"] >= MIN_TRAVEL]
    still = n_logs - len(conf_logs) - len(wheel_only)
    tot_travel = sum(l["travel"] for l in conf_logs)
    shoot_logs = {l["n"]: l["sh"] for l in logs if l["shoots"]}
    n_sh = sum(len(x) for x in shoot_logs.values())
    ov["notes"] = {"n_move": len(conf_logs), "n_wheel_only": len(wheel_only), "n_still": still, "n_sh": n_sh,
                   "n_sh_logs": len(shoot_logs), "wheel_only_logs": sorted(l["n"] for l in wheel_only)}

    # ---- paragraph 1: where the tool really moves
    if conf_logs:
        t1 = ("<p><b>The tool really moves in %d of %d logs</b> (wheels, arms and orientation sensor agree): about %s m in all."
              % (len(conf_logs), n_logs, f"{round(tot_travel, -1):,.0f}"))
    else:
        t1 = "<p><b>The tool does not really move in any of the %d logs</b>." % n_logs
    if wheel_only:
        t1 += (" In %d more logs the wheels count %d to %d m, but the arms and the orientation sensor stay frozen, so that is "
               "most likely wheel jitter, not travel." % (len(wheel_only), round(min(l["travel"] for l in wheel_only)),
                                                          round(max(l["travel"] for l in wheel_only))))
    if still and (conf_logs or wheel_only):
        t1 += " In the other %d logs the tool is still." % still
    elif still:
        t1 += " It is still in all of them."
    t1 += "</p>"

    # ---- paragraph 2: stuck and shoot
    if n_sh == 0:
        t2 = ("<p style=\"margin-top:8px\"><b>No stuck and shoot.</b> No restart after a stop of a second or more reached 3 m/s "
              "within 6 s.</p>")
    else:
        nums = sorted(shoot_logs)
        clusters, cur = [], [nums[0]]
        for a in nums[1:]:
            if a - cur[-1] <= 5:
                cur.append(a)
            else:
                clusters.append(cur)
                cur = [a]
        clusters.append(cur)
        core = max(clusters, key=lambda c: (sum(len(shoot_logs[x]) for x in c), -c[0]))
        lo, hi = core[0], core[-1]
        in_core = [(l["n"], q) for l in logs if lo <= l["n"] <= hi for q in l["sh"] if l["conf"]]
        n_core = len(in_core)
        rows = []
        for n, (b, pk, z) in in_core:
            v = np.array(recs[n]["v"]) / recs[n]["sv"]
            vs = np.convolve(np.pad(v, 1, mode="edge"), np.ones(3) / 3, "valid")
            a0, a1 = _runs(~(v > STILL))
            start = dict(zip(a1, a0)).get(b)
            win = int(round(12.0 / p.DT))
            w = vs[b: b + win]
            rows.append(dict(pk=pk, stuck=(b - start) * p.DT if (not z and start is not None) else np.nan,
                             hi=(w >= SHOOT_FAST).sum() * p.DT,
                             dist=float(np.sum(np.where(v[b: b + win] < STILL, 0, v[b: b + win])) * p.DT)))
        sh = pd.DataFrame(rows)
        if n_core == n_sh:
            where = ("all of them in log %d" % lo) if lo == hi else ("all of them in logs %d to %d" % (lo, hi))
        else:
            where = ("%d of them in log %d" % (n_core, lo)) if lo == hi else ("%d of them in logs %d to %d" % (n_core, lo, hi))
        t2 = ("<p style=\"margin-top:8px\"><b>Stuck and shoot is real.</b> The tool stops for a second or more, then reaches 3 m/s "
              "or more within 6 s: %d times in %d logs, %s. A typical one%s: still for about %d s, a peak near %d m/s, about %d s "
              "above 2 m/s, and about %d m covered in the 12 s after it starts.</p>"
              % (n_sh, len(shoot_logs), where, " there" if n_core != n_sh else "", round(sh.stuck.median()) if sh.stuck.notna().any() else 0,
                 round(sh.pk.median()), round(sh.hi.median()), round(sh.dist.median())))

    # ---- paragraph 3: close-spaced marks
    red, oth = t[t.red], t[~t.red]               # (t may be empty: a run without weld marks)
    t3 = ""
    if len(t) and len(red) == 0:
        t3 = "<p style=\"margin-top:8px\"><b>No close-spaced weld marks.</b> Every mark is %d m or more after the previous one.</p>" % CLOSE_M
    elif len(t):
        ib, ob = t[t.inburst], t[~t.inburst]
        s_ib = ib.red.sum() / len(ib) if len(ib) else 0.0
        s_ob = ob.red.sum() / len(ob) if len(ob) else 0.0
        if n_sh == 0 or len(ib) < 5:
            head = "Close-spaced weld marks."
        elif s_ib >= 1.5 * s_ob and s_ib - s_ob >= 0.10:
            head = "The close-spaced marks do cluster after those bursts."
        else:
            head = "The close-spaced marks do not follow those bursts."
        t3 = "<p style=\"margin-top:8px\"><b>%s</b>" % head
        if n_sh and len(ib):
            t3 += (" Of the marks made in the 8 s after a shoot, %d of %d (%d%%) are close to the last mark; of all other marks, "
                   "%d of %d (%d%%)." % (int(ib.red.sum()), len(ib), _pct(ib.red.sum(), len(ib)), int(ob.red.sum()), len(ob),
                                          _pct(ob.red.sum(), len(ob))))
        t3 += (" Close-spaced marks sit a median of %d s from the nearest stop or start; other marks, %d s."
               % (round(red.dstop.median()), round(oth.dstop.median()) if len(oth) else 0))
        sb = ov["speedbins"]
        cand = [(i, b) for i, b in enumerate(sb) if b["marks"] >= 10 and b["red"] >= 3]
        if cand:
            hi_i, hb = max(cand, key=lambda c: c[1]["red"] / c[1]["marks"])
            rest_m = sum(b["marks"] for i, b in enumerate(sb) if i != hi_i)
            rest_r = sum(b["red"] for i, b in enumerate(sb) if i != hi_i)
            if rest_m and hb["red"] / hb["marks"] >= 1.5 * (rest_r / rest_m):
                uneven = len(oth) > 0 and red.cvl.median() > 1.25 * oth.cvl.median()
                adj = (["slow"] if hi_i <= 1 else []) + (["uneven"] if uneven else [])
                what = (", ".join(adj) + " running") if adj else "the speed"
                above = [_pct(b["red"], b["marks"]) for i, b in enumerate(sb) if i > hi_i and b["marks"]]
                if above:
                    lo_s, hi_s = min(above), max(above)
                    vs_txt = "against %s at higher speed" % (f"{lo_s}%" if lo_s == hi_s else f"{lo_s}% to {hi_s}%")
                else:
                    vs_txt = "against %d%% at other speeds" % _pct(rest_r, rest_m)
                t3 += (" What they do share is %s: %d%% of the marks made at %s are close to the last one, %s."
                       % (what, _pct(hb["red"], hb["marks"]), hb["label"], vs_txt))
        t3 += "</p>"
    ov["sumtext"] = t1 + t2 + t3


# --------------------------------------------------------------------------------------------- results kept between builds
_CODE_FINGERPRINT = []


def _code_fingerprint():
    """Fingerprint of the code that computes the per-log results (this file and the run reader): after any edit of it the
    kept results are stale."""
    if not _CODE_FINGERPRINT:
        h = hashlib.sha1(str(RESULTS_VERSION).encode())
        try:
            for path in (__file__, sys.modules[Run.__module__].__file__):
                with open(path, "rb") as fh:
                    h.update(fh.read())
        except (OSError, TypeError, KeyError):
            h.update(b"no source")
        _CODE_FINGERPRINT.append(h.hexdigest())
    return _CODE_FINGERPRINT[0]


def _results_signature(run, rate, live, imu_cols, wheels):
    """Everything the per-log results depend on, except the weld marks: the code, the settings, and the size and time of
    every data file (data logs and wheel copies) they were computed from.  None when a file cannot be looked at."""
    files = []
    try:
        for f in run.files:
            st = os.stat(os.path.join(run.parts_dir, stitch_part(f["n"])))
            row = [int(f["n"]), int(f["rows"]), int(f["offset"]), st.st_size, st.st_mtime_ns]
            if wheels.kind == "csv":
                try:
                    c = os.stat(os.path.join(wheels.folder, f"DataLogs-{f['n']}.csv"))
                    row += [c.st_size, c.st_mtime_ns]
                except OSError:
                    row += [None, None]                      # no wheel copy of this log (it is reported as such)
            files.append(row)
    except OSError:
        return None
    return {"code": _code_fingerprint(), "rate": float(rate), "live": list(live), "imu": [str(c) for c in imu_cols],
            "wheels": [wheels.kind, wheels.folder, [[c, float(s)] for c, s in wheels.cols]], "files": files}


def _save_results(run_dir, sig, saved, warnings_list):
    """Keep the per-log results next to the motion data.  Failing to do so only costs the next rebuild its speed."""
    if sig is None:
        return
    path = os.path.join(motion_dir(run_dir), RESULTS_FILE)
    try:
        os.makedirs(motion_dir(run_dir), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(json.dumps(sig, separators=(",", ":")) + "\n")
            fh.write(json.dumps({"warnings": warnings_list, "logs": saved}, separators=(",", ":")))      # dumps: json.dump is 5 x slower
        os.replace(path + ".tmp", path)
    except (OSError, TypeError, ValueError) as e:
        log.warning("the per-log results of the tool motion build could not be kept (%s); the next rebuild reads the logs again", e)


def _load_results(run, sig):
    """The per-log results kept by the last build, when they come from exactly the data and code of now; else None."""
    if sig is None:
        return None
    try:
        with open(os.path.join(motion_dir(run.dir), RESULTS_FILE), encoding="utf-8") as fh:
            if json.loads(fh.readline()) != json.loads(json.dumps(sig)):
                return None
            body = json.load(fh)
        logs = {int(k): v for k, v in body["logs"].items()}
        warns = [str(w) for w in body["warnings"]]
        for f in run.files:                                  # every log is there, or was left out for being too short
            e = logs.get(f["n"])
            if e is None:
                if not any(w.startswith(f"log {f['n']} is too short") for w in warns):
                    return None
            elif not all(k in e for k in ("N", "rec", "st", "cum")):
                return None
        return {"logs": logs, "warnings": warns}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None                                          # none kept yet, or damaged: read the logs


def _replay_results(saved, run, marks, p, d_state):
    """The motion records and statistics of the run from the kept per-log results, with the weld marks of now."""
    recs, stats = {}, {}
    for f in run.files:
        n = f["n"]
        e = saved["logs"].get(n)
        if e is None:
            continue
        cum = np.array(e["cum"], np.float64)
        xs = np.arange(0, (len(cum) - 1) * p.B + 1, p.B)
        d_state.setdefault("odo", {})[n] = (xs, cum)
        d_state["D"] = float(cum[-1])
        recs[n] = {**e["rec"], "marks": _marks_of_log(int(e["N"]), xs, cum, marks.get(n, []), d_state, p)}
        stats[n] = e["st"]
    return recs, stats


# --------------------------------------------------------------------------------------------- reading the logs
def _prepare_log(run, n, cols, wheels):
    """Data frame and wheel counters of log n (the worker thread reads the next log while the current one is worked out).
    A failure to read the wheels is handed on, not raised: a log that is too short never needs them."""
    df = run.load_file(n, cols, cache=False)             # each log once: nothing to keep
    try:
        odo = wheels.read(n, df)
    except Exception as e:
        odo = e
    return df, odo


def _compute_logs(run, p, live, arm_ids, arm_of, imu_cols, wheels, marks, d_state, progress, cancel):
    """Read every data log and work out how the tool moved: (recs, stats, warnings, per-log results to keep), None if cancelled."""
    pool = {"mad": [], "bg": [], "arm_ids": arm_ids, "arm_of": arm_of}
    recs, stats, warnings_list, saved = {}, {}, [], {}
    cols = live + imu_cols + wheels.run_columns()
    total = len(run.files)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="motion-read") as reader:
        ahead = reader.submit(_prepare_log, run, run.files[0]["n"], cols, wheels)
        for k, f in enumerate(run.files):
            if cancel is not None and cancel.is_set():
                return None                                  # leaving the block waits for the log being read
            n = f["n"]
            if progress:
                progress(k, total, f"data log {n}")
            df, odo = ahead.result()
            ahead = reader.submit(_prepare_log, run, run.files[k + 1]["n"], cols, wheels) if k + 1 < total else None
            S = _fill_gaps(df[live].to_numpy(float))
            if len(S) < 2 * p.B:
                warnings_list.append(f"log {n} is too short ({len(S)} rows) and was left out")
                continue
            if isinstance(odo, Exception):
                raise odo
            if odo is None:
                warnings_list.append(f"no wheel data for log {n}")
                odo = np.zeros((len(S), 1))
            elif k == 0:
                agree = wheels.agreement(n, df, live[0])
                if agree is not None and agree < 0.5:
                    raise MotionError("The wheel CSV files do not line up with this run (the sensor values differ). "
                                      "Choose the folder with the CSV copies of the same data logs.")
            if np.isnan(odo).any():
                odo = pd.DataFrame(odo).ffill().bfill().fillna(0.0).to_numpy()
            imu = df[imu_cols].to_numpy(float)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                roll_sd, pitch_sd = float(np.nanstd(imu[:, 0])), float(np.nanstd(imu[:, 1]))
            imu = pd.DataFrame(imu).ffill().bfill().fillna(0.0).to_numpy()
            rec, stats[n], N = _log_core(n, S, odo, imu, roll_sd, pitch_sd, p, pool, d_state)
            xs, cum = d_state["odo"][n]
            saved[n] = {"N": int(N), "rec": rec, "st": stats[n], "cum": cum.tolist()}
            recs[n] = {**rec, "marks": _marks_of_log(N, xs, cum, marks.get(n, []), d_state, p)}
    return recs, stats, warnings_list, saved


# --------------------------------------------------------------------------------------------- main entry
def build(run_dir, wheel_dir=None, progress=None, cancel=None):
    """Build the motion data of a run into <run>/motion/data.  Returns a summary dict ({"cancelled": True} if cancelled).

    The data logs are read and worked out once: the results of every log (all but the weld marks) are kept in
    <run>/motion/records.json, and a rebuild after the weld marks changed only places the marks again."""
    t_start = time.time()
    run = Run(run_dir)                       # own Run object: the window's one is used by the GUI thread meanwhile
    prof = run.profile
    rate = float(prof.raw.get("sample_rate_hz") or 1500)
    p = _P(rate)
    live, arm_of = _live_columns(run)
    arm_ids = sorted(set(arm_of.tolist()))
    if not run.files:
        raise MotionError("This run has no data logs.")
    saved_settings = load_settings(run.dir)
    wheels = Wheels.for_run(run, wheel_dir or saved_settings.get("wheel_dir"))
    imu_cols = [prof.imu.get("roll"), prof.imu.get("pitch"), prof.imu.get("yaw")]
    if not all(c and c in run.columns for c in imu_cols):
        raise MotionError("This run has no roll / pitch / yaw columns.")
    marks = _weld_marks(run)
    marks_all = [m for v in marks.values() for m in v]
    d_state = {"D": 0.0, "last": None}
    sig = _results_signature(run, rate, live, imu_cols, wheels)
    kept = _load_results(run, sig)
    if kept is not None:
        if cancel is not None and cancel.is_set():
            return {"cancelled": True}
        recs, stats = _replay_results(kept, run, marks, p, d_state)
        warnings_list, to_keep = kept["warnings"], None
    else:
        got = _compute_logs(run, p, live, arm_ids, arm_of, imu_cols, wheels, marks, d_state, progress, cancel)
        if got is None:
            return {"cancelled": True}
        recs, stats, warnings_list, to_keep = got
    if not recs:
        raise MotionError("No data log of this run is long enough to analyse.")
    total = len(run.files)
    if progress:
        progress(total, total, "summary")
    ov = _overview(recs, stats, marks, arm_ids, p)
    mlogs = sorted(l["n"] for l in ov["logs"] if l["marks"])
    ov["meta"] = {"run": os.path.basename(run.dir.rstrip("\\/")), "profile": prof.name, "built": time.strftime("%Y-%m-%d %H:%M"),
                  "wheels": wheels.describe(), "n_live": len(live), "rate": rate, "close_m": CLOSE_M,
                  "marks_auto": sum(m["auto"] for m in marks_all), "marks_hand": sum(1 - m["auto"] for m in marks_all),
                  "mfirst": mlogs[0] if mlogs else None, "mlast": mlogs[-1] if mlogs else None}
    meta = {"version": DATA_VERSION, "built": ov["meta"]["built"], "logs": len(recs), "first": ov["first"], "last": ov["last"],
            "wheels": {"kind": wheels.kind, "folder": wheels.folder}, "marks": len(marks_all),
            "marks_sig": marks_signature(run.dir), "seconds": round(time.time() - t_start, 1), "warnings": warnings_list[:50]}
    meta["odo_total_m"] = _write_odo(run, d_state, wheels, ov["meta"]["built"])
    _write(run.dir, ov, recs, meta)
    if to_keep is not None:
        _save_results(run.dir, sig, to_keep, warnings_list)
    if wheels.kind == "csv":
        saved_settings["wheel_dir"] = wheels.folder
        save_settings(run.dir, saved_settings)
    log.info("motion data built for %s: %d logs in %.1f s%s", run.dir, len(recs), meta["seconds"],
             " (the data logs were not read again)" if to_keep is None else "")
    return {"logs": len(recs), "seconds": meta["seconds"], "warnings": warnings_list, "dir": data_dir(run.dir),
            "logs_read": to_keep is not None}


def _write(run_dir, ov, recs, meta):
    mdir = motion_dir(run_dir)
    os.makedirs(mdir, exist_ok=True)
    tmp, old, dst = (os.path.join(mdir, x) for x in ("data.new", "data.old", "data"))
    for d in (tmp, old):
        if os.path.isdir(d):
            shutil.rmtree(d)
    os.makedirs(tmp)

    def dump(name, obj, nl=False):
        with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
            if nl:                                # one log record per line
                fh.write("[\n" + ",\n".join(json.dumps(x, separators=(",", ":")) for x in obj) + "\n]")
            else:
                json.dump(obj, fh, separators=(",", ":"))

    chunks = {}
    for n in sorted(recs):
        chunks.setdefault(n // CHUNK * CHUNK, []).append(recs[n])
    for c, rs in chunks.items():
        dump(f"logs_{c:03d}.json", rs, nl=True)
    dump("overview.json", ov)
    dump("meta.json", meta)
    if os.path.isdir(dst):
        os.replace(dst, old)
    os.replace(tmp, dst)
    if os.path.isdir(old):
        shutil.rmtree(old, ignore_errors=True)
