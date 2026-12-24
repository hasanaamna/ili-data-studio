"""Weld suggestions for every data log of a run (no Qt): used by Tools > Suggest girth welds (whole run)."""
from __future__ import annotations

import numpy as np

from . import detect


def working_sensors(run):
    """The sensor columns that carry data (the NOT USED slots of the profile are left out)."""
    return [c for c in run.sensor_columns if c not in run.profile.not_used]


def suggest_run(run, metres_of=None, extra=(), marks=(), progress=None, cancel=None):
    """Girth weld suggestions of the whole run, in the order of the run.

    metres_of: function(frame with COUNTER and the `extra` columns) -> metres of every row, or None (then the spacing is
    not checked).  marks: the marks that exist; a suggestion within a second of a GIRTH_WELD mark is left out.
    Returns [] when cancelled."""
    cols = working_sensors(run)
    rate = float(run.profile.raw.get("sample_rate_hz") or 1500)
    out = []
    files = list(run.files)
    for i, f in enumerate(files):
        if cancel is not None and cancel.is_set():
            return []
        if progress:
            progress(i, len(files), f"data log {f['n']}")
        df = run.load_file(f["n"], cols + list(extra), cache=False)       # each log once: nothing to keep
        m = None if metres_of is None else metres_of(df)
        out += detect.weld_candidates(df["COUNTER"].to_numpy(), df[cols].to_numpy(float), metres=m, rate=rate)
    if progress:
        progress(len(files), len(files), "done")
    return without_marked(out, marks, tol=int(round(1.0 * rate)))


def without_marked(cands, marks, tol=1500):
    """The suggestions that are not within `tol` COUNTER rows of a GIRTH_WELD mark."""
    at = np.array(sorted(m.counter for m in marks if m.type == "GIRTH_WELD"), float)
    if not len(at):
        return list(cands)
    keep = []
    for c in cands:
        j = int(np.searchsorted(at, c.start))
        near = min((abs(at[q] - c.start) for q in (j - 1, j) if 0 <= q < len(at)), default=1e18)
        if near > tol:
            keep.append(c)
    return keep
