"""Reader for raw MCU text logs:  $<counter>,v1,v2,...,vN#   (one line per sample).

Files are read one at a time and never changed.  Corrupt lines (wrong number of
fields, non numeric values) are counted and skipped.
"""
from __future__ import annotations

import os

import numpy as np

TAIL_BYTES = 20000


def _clean(s: str, prefix: str, suffix: str) -> str:
    s = s.strip()
    if prefix and s.startswith(prefix):
        s = s[len(prefix):]
    if suffix and s.endswith(suffix):
        s = s[: -len(suffix)]
    return s.strip()


def _num_ok(t: str) -> bool:
    """Plain decimal number: -?digits(.digits)?  (no exponent, nan or inf)."""
    if t.startswith("-"):
        t = t[1:]
    if "." in t:
        a, _, b = t.partition(".")
        return a.isdigit() and b.isdigit()
    return t.isdigit()


def parse_line(s, nvals, keep, prefix="$", suffix="#", delim=","):
    """Return (counter, [values]) or None if the line is not a good sample."""
    s = _clean(s, prefix, suffix)
    if not s:
        return None
    p = s.split(delim)
    if len(p) != nvals + 1:
        return None
    head = p[0].strip()
    if not head.isdigit():
        return None
    vals = []
    for i in keep:
        t = p[1 + i].strip()
        if not _num_ok(t):
            return None
        vals.append(float(t))
    return int(head), vals


def read_mcu_file(path, nvals, keep, prefix="$", suffix="#", delim=",", encoding="latin-1"):
    """Read one MCU log.

    Returns counters (int64 array), values (float64 array, rows x len(keep)),
    and stats {lines, bad, dup}.  For a repeated counter the last row wins.
    """
    cnts, rows, bad, lines = [], [], 0, 0
    with open(path, "r", encoding=encoding, errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            lines += 1
            r = parse_line(line, nvals, keep, prefix, suffix, delim)
            if r is None:
                bad += 1
                continue
            cnts.append(r[0])
            rows.append(r[1])
    c = np.asarray(cnts, dtype=np.int64)
    v = np.asarray(rows, dtype=np.float64).reshape(len(rows), len(keep))
    dup = int(len(c) - len(np.unique(c))) if len(c) else 0
    return c, v, {"lines": lines, "bad": bad, "dup": dup}


def _tail_lines(path, encoding="latin-1"):
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        fh.seek(max(0, size - TAIL_BYTES))
        return fh.read().decode(encoding, "replace").splitlines()


def tail_max_counter(path, prefix="$", encoding="latin-1") -> int:
    """Highest counter found in the last 20 kB of a log (-1 if none).

    This decides how many master rows a file gets (same rule as the original
    EGP26 stitcher, so stitched outputs line up)."""
    best = -1
    for s in _tail_lines(path, encoding):
        s = s.strip()
        if prefix and s.startswith(prefix):
            s = s[len(prefix):]
        h = s.split(",", 1)[0]
        if h.isdigit():
            best = max(best, int(h))
    return best


def last_good_row(path, nvals, keep, prefix="$", suffix="#", delim=",", encoding="latin-1"):
    """Last good sample of a log (used to forward-fill the start of the next file)."""
    if not path or not os.path.exists(path):
        return None
    for s in reversed(_tail_lines(path, encoding)):
        r = parse_line(s, nvals, keep, prefix, suffix, delim)
        if r is not None:
            return np.asarray(r[1], dtype=np.float64)
    return None
