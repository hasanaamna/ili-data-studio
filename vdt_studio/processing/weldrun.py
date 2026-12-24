"""Weld suggestions for every data log of a run (no Qt): used by Tools > Suggest girth welds (whole run)."""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import detect

WORKERS = 3                     # data logs looked at at the same time: numpy does the heavy work with the interpreter lock released


def working_sensors(run):
    """The sensor columns that carry data (the NOT USED slots of the profile are left out)."""
    return [c for c in run.sensor_columns if c not in run.profile.not_used]


def suggest_run(run, metres_of=None, extra=(), marks=(), progress=None, cancel=None, workers=None):
    """Girth weld suggestions of the whole run, in the order of the run.

    metres_of: function(frame with COUNTER and the `extra` columns) -> metres of every row, or None (then the spacing is
    not checked).  marks: the marks that exist; a suggestion within a second of a GIRTH_WELD mark is left out.
    workers: data logs looked at at the same time (WORKERS, never more than the cores or the logs); the answer is the same
    and in the same order whatever the number.  progress(done, total, text) is only called from the thread that called this.
    Returns [] when cancelled."""
    cols = working_sensors(run)
    rate = float(run.profile.raw.get("sample_rate_hz") or 1500)
    files = list(run.files)
    w = max(1, min(int(workers or WORKERS), os.cpu_count() or 1, len(files) or 1))
    stop = cancel.is_set if cancel is not None else (lambda: False)

    def look(f):
        if stop():
            return None
        df = run.load_file(f["n"], cols + list(extra), cache=False)       # each log once: nothing to keep
        m = None if metres_of is None else metres_of(df)
        return detect.weld_candidates(df["COUNTER"].to_numpy(), df[cols].to_numpy(float), metres=m, rate=rate)

    out = []
    if progress and files:
        progress(0, len(files), f"data log {files[0]['n']}")
    if w == 1:
        results = (look(f) for f in files)
        pool = None
    else:
        pool = ThreadPoolExecutor(max_workers=w)
        results = pool.map(look, files)
    try:
        for i, res in enumerate(results):
            if stop() or res is None:
                return []
            out += res
            if progress:
                progress(i + 1, len(files), f"data log {files[i + 1]['n']}" if i + 1 < len(files) else "done")
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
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
