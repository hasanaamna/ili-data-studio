"""The run as one model along the whole line: where the tool was (one odometer), how it was heading, how all the
sensors moved together, and the events found on all of that.

It reads what the Tool motion build already wrote (<run>/motion/): the odometer table and the per-0.05 s orientation and
all-sensor-bump arrays of every data log.  Nothing in the run is changed.
"""
from __future__ import annotations

import glob
import json
import os
import threading
from functools import cached_property

import numpy as np

from ..motion import builder
from . import events as ev


_read_lock = threading.Lock()
_last = {"key": None, "model": None}


def _signature(run):
    """What the model is read from: the motion files (name, size, time), the logs of the run and its sample rate."""
    d = builder.data_dir(run.dir)
    paths = sorted(glob.glob(os.path.join(d, "logs_*.json")))
    paths += [os.path.join(d, "meta.json"), os.path.join(d, "overview.json"), builder.odo_path(run.dir)]
    files = []
    for p in paths:
        try:
            st = os.stat(p)
            files.append((p, st.st_size, st.st_mtime_ns))
        except OSError:
            files.append((p, None, None))
    return (os.path.abspath(run.dir), tuple(files), tuple((f["n"], f["offset"]) for f in run.files),
            float(run.profile.raw.get("sample_rate_hz") or 1500))


class NotBuilt(Exception):
    """The Tool motion data of this run has not been built yet (it holds the odometer table and the heading)."""


class RunModel:
    """Arrays of equal length, one entry per 0.05 s block of the whole run, in the order of the run."""

    def __init__(self, counter, log, metres, roll, pitch, yaw, bump, rate, dt, name="", odo_info=None):
        self.counter = np.asarray(counter, np.int64)
        self.log = np.asarray(log, np.int32)
        self.metres = np.asarray(metres, float)          # odometer metres at the block (flat while the tool stands)
        self.roll = np.asarray(roll, float)
        self.pitch = np.asarray(pitch, float)
        self.yaw = np.asarray(yaw, float)
        self.bump = np.asarray(bump, float)              # all-sensor bump in units of the quiet level
        self.rate, self.dt, self.name = float(rate), float(dt), name
        self.odo_info = dict(odo_info or {})
        self.t = self.counter / self.rate                # seconds from the start of the run

    # ------------------------------------------------------------------------------------------ building
    @classmethod
    def from_motion(cls, run, cache=True):
        """The model of a run, read from its Tool motion data.

        The Run map, the 2D bend view, the data viewer and the PDF report all ask for it, and reading the 20 JSON files
        (7 MB) takes 0.3 s, so the last model is kept and handed out again until the motion data or the logs of the run change.
        Treat it as read-only.  A second asker while the first is still reading waits for it instead of reading it again."""
        if not cache:
            return cls._read_motion(run)
        key = _signature(run)
        with _read_lock:
            if _last["key"] == key:
                return _last["model"]
            model = cls._read_motion(run)
            _last["key"], _last["model"] = key, model
            return model

    @classmethod
    def _read_motion(cls, run):
        meta = builder.read_meta(run.dir)
        odo = builder.load_odo(run.dir)
        if meta is None or odo is None:
            raise NotBuilt("The Run map reads the data of the Tool motion tab (odometer table and heading). "
                           "Open that tab and press Rebuild first.")
        offsets = {f["n"]: f["offset"] for f in run.files}
        rate = float(run.profile.raw.get("sample_rate_hz") or 1500)
        keys = ("counter", "log", "roll", "pitch", "yaw", "bump")
        parts = {k: [] for k in keys}
        dt = 0.05
        for fn in sorted(glob.glob(os.path.join(builder.data_dir(run.dir), "logs_*.json"))):
            with open(fn, encoding="utf-8") as fh:
                recs = json.load(fh)
            for r in sorted(recs, key=lambda r: r["n"]):
                n, nb, dt = int(r["n"]), int(r["nb"]), float(r["dt"])
                if n not in offsets or nb < 1:
                    continue
                w = int(round(dt * rate))
                parts["counter"].append(offsets[n] + np.arange(nb) * w + w // 2)
                parts["log"].append(np.full(nb, n))
                si, ss = float(r.get("si", 10)), float(r.get("ss", 10))
                parts["roll"].append(np.asarray(r["roll"], float) / si)
                parts["pitch"].append(np.asarray(r["pitch"], float) / si)
                parts["yaw"].append(np.asarray(r["yaw"], float) / si)
                parts["bump"].append(np.asarray(r["sb"], float) / ss)
        if not parts["counter"]:
            raise NotBuilt("The Tool motion data of this run holds no data log. Rebuild it in the Tool motion tab.")
        a = {k: np.concatenate(v) for k, v in parts.items()}
        order = np.argsort(a["counter"], kind="stable")
        a = {k: v[order] for k, v in a.items()}
        metres = np.asarray(odo.at(a["counter"]), float)
        name = getattr(getattr(run, "profile", None), "name", "") or ""
        return cls(a["counter"], a["log"], metres, a["roll"], a["pitch"], a["yaw"], a["bump"], rate, dt,
                   name=os.path.basename(run.dir), odo_info=odo.info)

    # ------------------------------------------------------------------------------------------ the odometer
    @property
    def total_m(self) -> float:
        return float(self.metres[-1]) if len(self.metres) else 0.0

    def metres_at(self, counter):
        """Odometer metres at a COUNTER (number or array)."""
        return np.interp(np.asarray(counter, float), self.counter, self.metres)

    def counter_at(self, metres) -> int:
        """First COUNTER where the odometer reached `metres` (the start of a stop when the tool stood there)."""
        i = int(np.searchsorted(self.metres, float(metres), side="left"))
        return int(self.counter[min(i, len(self.counter) - 1)])

    def log_at(self, counter) -> int:
        i = int(np.searchsorted(self.counter, int(counter), side="left"))
        return int(self.log[min(max(i, 0), len(self.log) - 1)])

    # ------------------------------------------------------------------------------------------ derived
    @cached_property
    def moving(self):
        return ev.moving_mask(self.metres)

    @cached_property
    def yaw_u(self):
        return ev.unwrap_deg(self.yaw)

    @cached_property
    def roll_u(self):
        return ev.unwrap_deg(self.roll)

    @cached_property
    def stops(self):
        return ev.standstills(self.t, self.metres, self.counter, self.log)

    @cached_property
    def bends(self):
        mv = self.moving
        return ev.find_bends(self.metres[mv], self.yaw_u[mv], self.pitch[mv], self.counter[mv], self.log[mv], self.stops)

    def heading12(self, window=12.0):
        """(metres, yaw change, pitch change) over `window` m around each grid point, from the moving blocks."""
        mv = self.moving
        s, dy = ev.heading_change(self.metres[mv], self.yaw_u[mv], window)
        _, dp = ev.heading_change(self.metres[mv], self.pitch[mv], window)
        return s, dy, dp

    def binned(self, step=5.0):
        """Per `step` metres of the odometer: (bin start metres, seconds spent there, average speed m/s, strongest bump)."""
        nb = int(self.total_m // step) + 1
        b = np.minimum((self.metres // step).astype(int), nb - 1)
        secs = np.bincount(b, minlength=nb) * self.dt
        speed = np.where(secs > 0, step / np.maximum(secs, 1e-9), 0.0)
        bump = np.zeros(nb)
        mv = self.moving
        np.maximum.at(bump, b[mv], self.bump[mv])
        return np.arange(nb) * step, secs, speed, bump

    def summary(self) -> str:
        n_bend = sum(1 for e in self.bends if e.verdict == "bend")
        return (f"{self.total_m:,.0f} m of line in {len(np.unique(self.log))} data logs; {len(self.stops)} stops of 30 s or more; "
                f"{len(self.bends)} turns of 3 deg or more, {n_bend} of them look like bends")
