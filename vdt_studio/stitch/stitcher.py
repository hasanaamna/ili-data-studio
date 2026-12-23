"""Stitch the raw logs of one run into a run folder (one Parquet part per raw file).

Rules (same as the EGP26 stitcher agreed with VDT, Dec 2026):
  * master rows of a raw file = 0 .. highest counter seen in any MCU of that file
  * no counter is skipped; FILE_NO and RAW_COUNTER are kept, COUNTER is a global
    running counter over the whole run (offsets are computed when the run is opened)
  * a missing / corrupt row of an MCU is forward-filled from that MCU's previous
    good row (previous file's last row at the start of a file) for gaps up to
    max_fill_rows; longer gaps stay blank and are flagged DATA MISSING
  * an MCU whose whole file is missing stays blank -> DATA MISSING
  * odometer MCU data is only used for files <= odometer.last_file; rows without
    odometer data get ODO_STATUS = "ODO NOT WORKING"
  * raw files are only read, never changed

Only one raw file is in memory at a time (per worker), so any run length works.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..profiles import profile as prof
from ..readers import raw_txt

log = logging.getLogger("vdt.stitch")

# FLAGS bit layout (per MCU index i, max 8 MCUs)
FILLED_BIT = 0      # bit i       : row forward-filled for MCU i
FILEMISS_BIT = 8    # bit 8 + i   : MCU i file missing
GAP_BIT = 16        # bit 16 + i  : MCU i blank (gap longer than max_fill)


def part_name(n: int) -> str:
    return f"part_{n:05d}.parquet"


def discover_files(profile: prof.Profile, src: str) -> list:
    rx = profile.file_regex()
    nums = set()
    if profile.fmt == "raw_mcu_txt":
        for m in profile.mcus:
            d = os.path.join(src, m.folder)
            if os.path.isdir(d):
                for f in os.listdir(d):
                    mm = rx.match(f)
                    if mm:
                        nums.add(int(mm.group(1)))
    else:
        for f in os.listdir(src):
            mm = rx.match(f)
            if mm:
                nums.add(int(mm.group(1)))
    return sorted(nums)


def _run_lengths(missing: np.ndarray):
    """Start/stop pairs of runs of True."""
    if not missing.any():
        return []
    d = np.diff(np.concatenate(([0], missing.astype(np.int8), [0])))
    starts = np.flatnonzero(d == 1)
    stops = np.flatnonzero(d == -1)
    return list(zip(starts, stops))


def fill_block(L, counters, values, carry, max_fill):
    """Place an MCU's rows on the master grid 0..L-1.

    Returns (out values L x k, filled mask, gap mask).  Missing rows in gaps of
    at most max_fill rows are forward-filled from the previous good row (or
    `carry` = previous file's last row); longer gaps stay NaN."""
    k = values.shape[1]
    out = np.full((L, k), np.nan)
    present = np.zeros(L, bool)
    ok = (counters >= 0) & (counters < L)
    out[counters[ok]] = values[ok]
    present[counters[ok]] = True
    missing = ~present
    gap = np.zeros(L, bool)
    for a, b in _run_lengths(missing):
        if b - a > max_fill:
            gap[a:b] = True
    fill = missing & ~gap
    if fill.any():
        idx = np.where(present, np.arange(L), -1)
        idx = np.maximum.accumulate(idx)
        rows = np.flatnonzero(fill)
        src = idx[rows]
        has = src >= 0
        out[rows[has]] = out[src[has]]
        if carry is not None:
            out[rows[~has]] = carry
    return out, fill, gap


def _sensor_dtype(col, sensors):
    return np.float32 if col in sensors else np.float64


def process_raw_file(pd_dict, src, parts_dir, n, max_fill):
    p = prof.from_dict(pd_dict)
    inp = p.input
    pre, suf = inp.get("line_prefix", "$"), inp.get("line_suffix", "#")
    delim, enc = inp.get("delimiter", ","), inp.get("encoding", "latin-1")
    odo_last = p.odo_last_file
    sensors = set(p.sensors)

    # master length: highest counter of any MCU file + 1 (odometer included)
    best = -1
    paths = {}
    for m in p.mcus:
        fp = os.path.join(src, m.folder, p.file_name(n))
        if os.path.exists(fp):
            paths[m.name] = fp
            best = max(best, raw_txt.tail_max_counter(fp, pre, enc))
    L = best + 1
    cols, flags = {}, np.zeros(max(L, 0), np.uint32)
    stats = {"file_no": n, "rows": L, "mcus": {}, "missing": [], "odo_status": "OK"}
    odo_ok = np.zeros(max(L, 0), bool)
    for i, m in enumerate(p.mcus):
        is_odo = (m.name == p.odo_mcu)
        skip = is_odo and odo_last is not None and n > int(odo_last)
        fp = paths.get(m.name)
        if skip or fp is None or L <= 0:
            for c in m.kept:
                cols[c] = np.full(max(L, 0), np.nan)
            if not skip and fp is None:
                stats["missing"].append(m.name)
                flags |= np.uint32(1 << (FILEMISS_BIT + i))
            stats["mcus"][m.name] = {"present": False, "skipped": bool(skip)}
            continue
        c, v, st = raw_txt.read_mcu_file(fp, m.nvals, m.keep_idx, pre, suf, delim, enc)
        prev = os.path.join(src, m.folder, p.file_name(n - 1))
        carry = raw_txt.last_good_row(prev, m.nvals, m.keep_idx, pre, suf, delim, enc)
        out, fill, gap = fill_block(L, c, v, carry, max_fill)
        for j, col in enumerate(m.kept):
            cols[col] = out[:, j]
        flags |= (fill.astype(np.uint32) << np.uint32(FILLED_BIT + i))
        flags |= (gap.astype(np.uint32) << np.uint32(GAP_BIT + i))
        if is_odo:
            odo_ok = ~gap
        st.update({"present": True, "rows": int(len(np.unique(c))), "filled": int(fill.sum()),
                   "blank": int(gap.sum())})
        stats["mcus"][m.name] = st
    if p.odo_mcu:
        if not odo_ok.any():
            stats["odo_status"] = "ODO NOT WORKING"
        elif not odo_ok.all():
            stats["odo_status"] = f"PARTIAL ({int((~odo_ok).sum())} rows not working)"
    else:
        odo_ok[:] = True
        stats["odo_status"] = "NO ODO MCU"
    _write_part(parts_dir, n, L, p.data_columns, cols, sensors, flags, odo_ok)
    return stats


def process_csv_file(pd_dict, src, parts_dir, n, max_fill):
    p = prof.from_dict(pd_dict)
    inp = p.input
    fp = os.path.join(src, p.file_name(n))
    df = pd.read_csv(fp, encoding=inp.get("encoding", "latin-1"), low_memory=False)
    df.columns = [str(c).strip() for c in df.columns]
    cc = inp["counter_column"]
    drop = [cc]
    if inp.get("file_column"):
        drop.append(inp["file_column"])
    rx = inp.get("drop_columns_regex")
    if rx:
        drop += [c for c in df.columns if re.match(rx, c)]
    counters = pd.to_numeric(df[cc], errors="coerce")
    good = counters.notna() & (counters >= 0)
    data = df.loc[good, [c for c in df.columns if c not in drop]].apply(pd.to_numeric, errors="coerce")
    bad_rows = int((~good).sum()) + int(data.isna().all(axis=1).sum())
    c = counters[good].astype(np.int64).to_numpy()
    L = int(c.max()) + 1 if len(c) else 0
    names = list(data.columns)
    out, fill, gap = fill_block(L, c, data.to_numpy(np.float64), None, max_fill)
    cols = {nm: out[:, j] for j, nm in enumerate(names)}
    flags = (fill.astype(np.uint32) << np.uint32(FILLED_BIT)) | (gap.astype(np.uint32) << np.uint32(GAP_BIT))
    odo_cols = [d["column"] for d in p.odometer.get("distance_columns", []) if d.get("column") in cols]
    if odo_cols:
        odo_ok = ~np.all(np.isnan(np.column_stack([cols[k] for k in odo_cols])), axis=1)
    else:
        odo_ok = np.zeros(L, bool)
    last = p.odo_last_file
    if last is not None and n > int(last):
        odo_ok[:] = False
    st = {"file_no": n, "rows": L, "columns": names, "missing": [],
          "mcus": {"CSV": {"present": True, "lines": int(len(df)), "bad": bad_rows,
                           "dup": int(len(c) - len(np.unique(c))), "rows": int(len(np.unique(c))),
                           "filled": int(fill.sum()), "blank": int(gap.sum())}},
          "odo_status": "OK" if odo_ok.all() else ("ODO NOT WORKING" if not odo_ok.any()
                                                    else f"PARTIAL ({int((~odo_ok).sum())} rows not working)")}
    _write_part(parts_dir, n, L, names, cols, set(p.sensors), flags, odo_ok)
    return st


def _write_part(parts_dir, n, L, order, cols, sensors, flags, odo_ok):
    arrays = {"FILE_NO": pa.array(np.full(L, n, np.int32)),
              "RAW_COUNTER": pa.array(np.arange(L, dtype=np.int32))}
    for c in order:
        a = cols.get(c)
        if a is None:
            a = np.full(L, np.nan)
        arrays[c] = pa.array(a.astype(_sensor_dtype(c, sensors)))
    arrays["FLAGS"] = pa.array(flags.astype(np.uint32))
    arrays["ODO_OK"] = pa.array(odo_ok.astype(np.uint8))
    tmp = os.path.join(parts_dir, part_name(n) + ".tmp")
    pq.write_table(pa.table(arrays), tmp, compression="zstd")
    os.replace(tmp, os.path.join(parts_dir, part_name(n)))


def _worker(args):
    fmt, pd_dict, src, parts_dir, n, max_fill = args
    t = time.time()
    if fmt == "raw_mcu_txt":
        st = process_raw_file(pd_dict, src, parts_dir, n, max_fill)
    else:
        st = process_csv_file(pd_dict, src, parts_dir, n, max_fill)
    st["seconds"] = round(time.time() - t, 2)
    with open(os.path.join(parts_dir, f"stats_{n:05d}.json"), "w") as fh:
        json.dump(st, fh)
    return st


def stitch_run(profile: prof.Profile, src: str, run_dir: str, files=None, workers=None,
               max_fill=None, odo_last_file="profile", force=False, progress=None, cancel=None):
    """Stitch raw files of `src` into `run_dir`.

    progress(done, total, message) is called after every file; cancel is an
    object with is_set() (threading.Event).  Resumable: finished parts are kept
    unless force=True.  Returns the opened Run."""
    from ..storage.run import Run
    from .. import __version__

    pdict = json.loads(profile.to_json())
    if odo_last_file != "profile":
        pdict.setdefault("odometer", {})["last_file"] = odo_last_file
    max_fill = int(max_fill if max_fill is not None else profile.run_opts["max_fill_rows"])
    os.makedirs(run_dir, exist_ok=True)
    parts_dir = os.path.join(run_dir, "parts")
    os.makedirs(parts_dir, exist_ok=True)
    allnums = discover_files(profile, src)
    if not allnums:
        raise FileNotFoundError(f"No files matching '{profile.file_pattern}' found under {src}")
    nums = [n for n in allnums if files is None or n in set(files)]
    todo = [n for n in nums if force or not (
        os.path.exists(os.path.join(parts_dir, part_name(n))) and
        os.path.exists(os.path.join(parts_dir, f"stats_{n:05d}.json")))]
    manifest = {"app_version": __version__, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "source": os.path.abspath(src), "profile": pdict, "max_fill_rows": max_fill}
    mp = os.path.join(run_dir, "run.json")
    if os.path.exists(mp):
        old = json.load(open(mp, encoding="utf-8"))
        old.update({k: v for k, v in manifest.items() if k != "created"})
        manifest = old
    with open(mp, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    log.info("stitch %s -> %s : %d files to do (%d found)", src, run_dir, len(todo), len(nums))
    total, done = len(todo), 0
    workers = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
    jobs = [(profile.fmt, pdict, src, parts_dir, n, max_fill) for n in todo]
    if progress:
        progress(0, total, f"{total} files to stitch ({len(nums) - total} already done)")
    if workers <= 1 or total <= 1:
        for j in jobs:
            if cancel is not None and cancel.is_set():
                break
            st = _worker(j)
            done += 1
            if progress:
                progress(done, total, _msg(st))
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            it = iter(jobs)
            futs = set()
            for _ in range(workers * 2):
                j = next(it, None)
                if j:
                    futs.add(ex.submit(_worker, j))
            while futs:
                fin = next(as_completed(futs))
                futs.discard(fin)
                st = fin.result()
                done += 1
                if progress:
                    progress(done, total, _msg(st))
                if cancel is None or not cancel.is_set():
                    j = next(it, None)
                    if j:
                        futs.add(ex.submit(_worker, j))
    run = Run(run_dir)
    run.rebuild_index(progress=progress)
    log.info("stitch finished: %d/%d files", done, total)
    return run


def _msg(st):
    miss = (" missing=" + ",".join(st["missing"])) if st.get("missing") else ""
    return f"file {st['file_no']}: {st['rows']} rows, {st['odo_status']}{miss} ({st.get('seconds', 0)} s)"
