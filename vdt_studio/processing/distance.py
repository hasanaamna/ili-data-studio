"""Distance along the pipe.

Three methods, chosen per run (Tools > Distance calibration):
  odometer : (odometer value - value at launcher) x scale, from a profile
             distance column (e.g. Oddometer_count_1 x 61.25 mm) or the max of all wheels
  anchors  : distance interpolated linearly by COUNTER between anchors
             (launcher = 0 m, bends / welds matched to the pipebook, receiver = end)
  none     : no distance (charts use COUNTER)
The launcher is always 0 m.  Raw data is never changed; DISTANCE_MM is only
written into exports.
"""
from __future__ import annotations

import numpy as np

MAX_OF_WHEELS = "MAX_OF_WHEELS"


class DistanceModel:
    def __init__(self, run):
        self.run = run
        cfg = run.get("distance", {}) or {}
        self.method = cfg.get("method", "none")
        self.odo_choice = cfg.get("odo_choice") or run.profile.odometer.get("default") or MAX_OF_WHEELS
        self.anchors = sorted([(int(c), float(m)) for c, m in cfg.get("anchors", [])])
        self.extrapolate = cfg.get("extrapolate", True)
        self._launch_vals = None

    # ------------------------------------------------------------------ config
    def save(self):
        self.run.set("distance", {"method": self.method, "odo_choice": self.odo_choice,
                                  "anchors": [[c, m] for c, m in self.anchors],
                                  "extrapolate": self.extrapolate})

    @property
    def available(self) -> bool:
        if self.method == "anchors":
            return len(self.anchors) >= 2
        if self.method == "odometer":
            return bool(self.odo_columns())
        return False

    def odo_columns(self):
        """[(name, column, scale_mm)] of usable odometer columns."""
        out = []
        for d in self.run.profile.odometer.get("distance_columns", []):
            if d.get("column") in self.run.columns:
                out.append((d.get("name", d["column"]), d["column"], float(d.get("scale_mm", 1.0))))
        return out

    def odo_choices(self):
        cols = self.odo_columns()
        return [n for n, _, _ in cols] + ([MAX_OF_WHEELS] if len(cols) > 1 else [])

    def needed_columns(self):
        if self.method != "odometer":
            return []
        return [c for _, c, _ in self.odo_columns()]

    # ------------------------------------------------------------------ odometer
    def _launcher_values(self):
        if self._launch_vals is None:
            lc = self.run.launcher_counter()
            n, rc = self.run.locate(lc)
            cols = [c for _, c, _ in self.odo_columns()]
            df = self.run.load_file(n, cols)
            vals = {}
            for c in cols:
                v = df[c].to_numpy(float)
                ok = np.flatnonzero(~np.isnan(v))
                if len(ok):
                    j = ok[np.argmin(np.abs(ok - rc))]
                    vals[c] = v[j]
                else:
                    vals[c] = 0.0
            self._launch_vals = vals
        return self._launch_vals

    def odometer_mm(self, df):
        cols = self.odo_columns()
        if not cols:
            return np.full(len(df), np.nan)
        lv = self._launcher_values()
        per = {}
        for name, c, sc in cols:
            if c in df:
                per[name] = (df[c].to_numpy(float) - lv[c]) * sc
        if self.odo_choice == MAX_OF_WHEELS or self.odo_choice not in per:
            arr = np.column_stack(list(per.values()))
            with np.errstate(all="ignore"):
                out = np.nanmax(arr, axis=1)
            return out
        return per[self.odo_choice]

    # ------------------------------------------------------------------ anchors
    def anchors_m(self, counters):
        c = np.asarray(counters, dtype=float)
        if len(self.anchors) < 2:
            return np.full(len(c), np.nan)
        x = np.array([a[0] for a in self.anchors], float)
        y = np.array([a[1] for a in self.anchors], float)
        out = np.interp(c, x, y)
        if self.extrapolate:
            lo, hi = c < x[0], c > x[-1]
            s0 = (y[1] - y[0]) / (x[1] - x[0]) if x[1] != x[0] else 0.0
            s1 = (y[-1] - y[-2]) / (x[-1] - x[-2]) if x[-1] != x[-2] else 0.0
            out[lo] = y[0] + (c[lo] - x[0]) * s0
            out[hi] = y[-1] + (c[hi] - x[-1]) * s1
        else:
            out[(c < x[0]) | (c > x[-1])] = np.nan
        return out

    # ------------------------------------------------------------------ main entry
    def distance_m(self, df):
        """Distance in metres for every row of a DataFrame that has COUNTER."""
        if self.method == "odometer" and self.odo_columns():
            return self.odometer_mm(df) / 1000.0
        if self.method == "anchors":
            return self.anchors_m(df["COUNTER"].to_numpy())
        return np.full(len(df), np.nan)

    def at_counter(self, counter):
        if self.method == "anchors":
            return float(self.anchors_m([counter])[0])
        if self.method == "odometer":
            n, rc = self.run.locate(counter)
            df = self.run.load_file(n, self.needed_columns())
            rc = min(max(rc, 0), len(df) - 1)
            return float(self.distance_m(df.iloc[[rc]])[0])
        return float("nan")

    def describe(self):
        if self.method == "odometer":
            return f"odometer ({self.odo_choice})"
        if self.method == "anchors":
            return f"anchors ({len(self.anchors)} points, linear by counter)"
        return "none"


def anchors_from_marks(marks, launcher_counter, receiver=None):
    """Anchors from marks that carry a pipebook distance (pipebook_m relative to launcher)."""
    pts = {int(launcher_counter): 0.0}
    for m in marks:
        if m.pipebook_m is not None and m.pipebook_m == m.pipebook_m:
            pts[int(m.mid_counter)] = float(m.pipebook_m)
    if receiver is not None:
        pts[int(receiver[0])] = float(receiver[1])
    return sorted(pts.items())
