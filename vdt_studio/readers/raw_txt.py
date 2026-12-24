"""Reader for raw MCU text logs:  $<counter>,v1,v2,...,vN#   (one line per sample).

Files are read one at a time and never changed.  Corrupt lines (wrong number of
fields, non numeric values) are counted and skipped.
"""
from __future__ import annotations

import os

import numpy as np

TAIL_BYTES = 20000
# Encodings that read plain ASCII text the same way, which is all the whole-file reader accepts (anything else goes line by line).
ASCII_ENCODINGS = {"latin-1", "latin1", "iso-8859-1", "iso8859-1", "l1", "ascii", "us-ascii", "utf-8", "utf8", "cp1252", "windows-1252"}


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

    A file in the plain form the logs have (every line `$counter,v1,..,vN#`, digits with an optional minus sign and decimal point,
    no blank lines) is read as a whole by Arrow's CSV reader, about ten times faster than line by line.  Anything else, a corrupt
    line, a space, an exponent, a blank line, goes through read_mcu_file_by_lines, so the answer is the same for every file."""
    got = _read_whole(path, nvals, keep, prefix, suffix, delim, encoding)
    if got is not None:
        return got
    return read_mcu_file_by_lines(path, nvals, keep, prefix, suffix, delim, encoding)


def _read_whole(path, nvals, keep, prefix, suffix, delim, encoding):
    """The whole file at once, or None when it is not in the plain form this is exact for (see read_mcu_file)."""
    try:
        return _read_whole_unchecked(path, nvals, keep, prefix, suffix, delim, encoding)
    except Exception:                                         # a parse error of Arrow, ragged lines, memory: the lines reader decides
        return None


def _read_whole_unchecked(path, nvals, keep, prefix, suffix, delim, encoding):
    import pyarrow as pa
    import pyarrow.csv as pacsv

    keep = [int(i) for i in keep]
    if (encoding or "").lower() not in ASCII_ENCODINGS or not keep or min(keep) < 0 or max(keep) >= nvals:
        return None
    marks = (prefix or "") + (suffix or "") + (delim or "")
    if len(prefix or "") > 1 or len(suffix or "") > 1 or len(delim or "") != 1 or not marks.isascii() \
            or len(set(marks)) != len(marks) or any(ch in "0123456789.-\r\n \t" for ch in marks):
        return None
    with open(path, "rb") as fh:
        raw = fh.read()
    b = raw.replace(b"\r\n", b"\n") if b"\r" in raw else raw
    if not b or b.isspace() or b"\r" in b:                    # empty, or a lone CR (the lines reader treats it as a line end)
        return None
    if not b.endswith(b"\n"):
        b += b"\n"
    allowed = b"0123456789.-\n" + marks.encode("ascii")
    if b.translate(None, delete=allowed):                     # a letter, a space, a plus sign, a byte above 127: not plain
        return None
    a = np.frombuffer(b, np.uint8)
    nl = np.flatnonzero(a == 10)
    nlines = len(nl)
    starts = np.empty(nlines, np.intp)
    starts[0] = 0
    starts[1:] = nl[:-1] + 1
    if (nl <= starts).any():                                  # a blank line
        return None
    for ch, edge in ((prefix, a[starts]), (suffix, a[nl - 1])):
        if not ch:
            continue
        hit = edge == ord(ch)
        if hit.all():                                         # the mark is on every line: take it off, and there must be no other
            before = len(b)
            b = b.replace(ch.encode("ascii"), b"")
            if before - len(b) != nlines:
                return None
        elif hit.any():                                       # on some lines only
            return None
    a = np.frombuffer(b, np.uint8)
    dots = np.flatnonzero(a == 46)
    if dots.size:                                             # a decimal point has a digit on both sides, as the lines reader wants
        if dots[0] == 0 or dots[-1] == len(a) - 1:
            return None
        near = np.concatenate((a[dots - 1], a[dots + 1]))
        if ((near < 48) | (near > 57)).any():
            return None
    ncol = nvals + 1
    names = [f"c{i}" for i in range(ncol)]
    used = sorted(set(keep))
    types = {names[0]: pa.int64()}
    types.update({names[1 + i]: pa.float64() for i in used})
    tab = pacsv.read_csv(
        pa.BufferReader(pa.py_buffer(b)),
        read_options=pacsv.ReadOptions(column_names=names, use_threads=False, block_size=len(b) + 1),
        parse_options=pacsv.ParseOptions(delimiter=delim, quote_char=False, newlines_in_values=False),
        convert_options=pacsv.ConvertOptions(column_types=types, include_columns=[names[0]] + [names[1 + i] for i in used]))
    if tab.num_rows != nlines or any(tab.column(k).null_count for k in range(tab.num_columns)):   # an empty token is a null
        return None
    c = np.array(tab.column(0).to_numpy(), dtype=np.int64)
    if c.min() < 0:
        return None
    where = {i: j for j, i in enumerate(used)}
    v = np.empty((nlines, len(keep)), np.float64)
    for j, i in enumerate(keep):
        v[:, j] = tab.column(1 + where[i]).to_numpy()
    dup = 0 if (np.diff(c) > 0).all() else int(len(c) - len(np.unique(c)))
    return c, v, {"lines": nlines, "bad": 0, "dup": dup}


def read_mcu_file_by_lines(path, nvals, keep, prefix="$", suffix="#", delim=",", encoding="latin-1"):
    """read_mcu_file, one line at a time with parse_line: the reference, and the reader of every file that is not in the plain form."""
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
