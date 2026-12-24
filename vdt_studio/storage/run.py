"""A stitched run on disk.

run_dir/
  run.json            manifest: app version, source folder, full tool profile, file list,
                      offsets, distance model, launcher/receiver
  parts/part_NNNNN.parquet   one part per raw file (FILE_NO, RAW_COUNTER, data columns, FLAGS, ODO_OK)
  parts/stats_NNNNN.json     per-file stitch statistics
  overview.parquet    every Nth row of the whole run (fast whole-run view)
  marks.json          features / bends marked by the user
  run.log             log of everything done to this run

The run is never loaded into RAM as a whole: one part (one raw file) at a time.
"""
from __future__ import annotations

import bisect
import collections
import itertools
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..profiles import profile as prof

log = logging.getLogger("vdt.run")
META = ("FILE_NO", "RAW_COUNTER", "FLAGS", "ODO_OK")
CACHE_FRAMES = 4                 # data log frames kept for stepping back and forth ...
CACHE_BYTES = 80 * 2**20         # ... as long as they do not hold more than this (the newest is always kept)
OVERVIEW_READERS = 3             # parts read at the same time while the overview is written (the writer is the slow one)


def use_system_memory_pool():
    """Arrow reads with the system allocator instead of its own pool (mimalloc).

    The pool keeps what it freed: reading a few logs and the whole run view left the program holding 100 to 280 MB it no
    longer needed, and handing it back after each read (release_arrow_memory) only helped part of the way.  The system
    allocator gives big blocks back as soon as they are freed.  On the 26 in run, at the same speed: 316 MB after opening it
    (340 MB before the tuning), 369 MB after ten logs (536 MB), 578 MB in the whole run view (785 MB)."""
    try:
        pa.set_memory_pool(pa.system_memory_pool())
    except Exception:
        pass


use_system_memory_pool()


def release_arrow_memory():
    """Give the memory Arrow used for reading a file back to the system (only does something when Arrow uses its own pool)."""
    try:
        pa.default_memory_pool().release_unused()
    except Exception:
        pass


class Run:
    def __init__(self, run_dir: str):
        self.dir = os.path.abspath(run_dir)
        mp = os.path.join(self.dir, "run.json")
        if not os.path.exists(mp):
            raise FileNotFoundError(f"{run_dir} is not a VDT run folder (run.json missing)")
        with open(mp, encoding="utf-8") as fh:
            self.meta = json.load(fh)
        self.profile = prof.from_dict(self.meta["profile"])
        self._cache = collections.OrderedDict()                       # (log, columns) -> frame, least recently used first
        self._cache_lock = threading.Lock()                           # helper threads load logs too
        self._attach_log()
        if "files" not in self.meta:
            self.rebuild_index()

    # ------------------------------------------------------------------ setup
    def _attach_log(self):
        lg = logging.getLogger("vdt")
        fn = os.path.join(self.dir, "run.log")
        if not any(getattr(h, "baseFilename", None) == fn for h in lg.handlers):
            h = logging.FileHandler(fn, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            lg.addHandler(h)

    @property
    def parts_dir(self):
        return os.path.join(self.dir, "parts")

    def save(self):
        tmp = os.path.join(self.dir, "run.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.meta, fh, indent=2)
        os.replace(tmp, os.path.join(self.dir, "run.json"))

    def rebuild_index(self, progress=None):
        """Scan parts, compute global COUNTER offsets and rebuild the overview."""
        files, off, columns = [], 0, None
        names = sorted(f for f in os.listdir(self.parts_dir) if f.startswith("part_") and f.endswith(".parquet"))
        for f in names:
            n = int(f[5:10])
            sp = os.path.join(self.parts_dir, f"stats_{n:05d}.json")
            st = json.load(open(sp)) if os.path.exists(sp) else {}
            rows = pq.ParquetFile(os.path.join(self.parts_dir, f)).metadata.num_rows
            if columns is None:
                columns = [c for c in pq.read_schema(os.path.join(self.parts_dir, f)).names if c not in META]
            files.append({"n": n, "rows": rows, "offset": off, "odo_status": st.get("odo_status", ""),
                          "missing": st.get("missing", []), "mcus": st.get("mcus", {})})
            off += rows
        self.meta["files"] = files
        self.meta["columns"] = columns or []
        self.meta["total_rows"] = off
        self.meta["indexed"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.save()
        with self._cache_lock:
            self._cache.clear()
        self.build_overview(progress)
        log.info("index rebuilt: %d files, %d rows", len(files), off)

    def _overview_part(self, f, step, cols):
        """The rows of one part that go into the overview (every step-th), with the global COUNTER first."""
        t = pq.read_table(os.path.join(self.parts_dir, stitch_part(f["n"])))
        t = t.take(pa.array(np.arange(0, t.num_rows, step)))
        t = t.append_column("COUNTER", pa.array(t.column("RAW_COUNTER").to_numpy().astype(np.int64) + f["offset"]))
        for c in cols:
            if c not in t.column_names:
                t = t.append_column(c, pa.array(np.full(t.num_rows, np.nan, np.float64)))
        return t.select(["COUNTER"] + list(META) + cols)

    def build_overview(self, progress=None):
        """Writes overview.parquet.  The next parts are read while the writer takes the one before (same file, same order)."""
        step = int(self.profile.run_opts.get("overview_step", 40) or 40)
        cols = [c for c in self.meta.get("columns", [])]
        files = self.meta["files"]
        path = os.path.join(self.dir, "overview.parquet")
        tmp = path + ".tmp"
        writer = None
        try:
            with ThreadPoolExecutor(max_workers=OVERVIEW_READERS, thread_name_prefix="overview") as readers:
                todo = iter(files)
                ahead = collections.deque((f, readers.submit(self._overview_part, f, step, cols))
                                          for f in itertools.islice(todo, OVERVIEW_READERS + 1))
                i = 0
                while ahead:
                    f, got = ahead.popleft()
                    nxt = next(todo, None)
                    if nxt is not None:
                        ahead.append((nxt, readers.submit(self._overview_part, nxt, step, cols)))
                    t = got.result()
                    if writer is None:
                        writer = pq.ParquetWriter(tmp, t.schema, compression="zstd")
                    elif t.schema != writer.schema:
                        t = t.cast(writer.schema)
                    writer.write_table(t)
                    if progress and i % 10 == 0:
                        progress(i, len(files), f"overview {f['n']}")
                    i += 1
        finally:
            if writer is not None:
                writer.close()
        if writer is not None:
            os.replace(tmp, path)

    # ------------------------------------------------------------------ access
    @property
    def files(self) -> list:
        return self.meta.get("files", [])

    @property
    def file_numbers(self) -> list:
        return [f["n"] for f in self.files]

    def file_info(self, n):
        for f in self.files:
            if f["n"] == n:
                return f
        return None

    @property
    def columns(self) -> list:
        return self.meta.get("columns", [])

    @property
    def sensor_columns(self) -> list:
        return [c for c in self.profile.sensors if c in self.columns]

    @property
    def total_rows(self) -> int:
        return int(self.meta.get("total_rows", 0))

    def load_file(self, n, columns=None, cache=True) -> pd.DataFrame:
        """One raw file of the run as a DataFrame with COUNTER (global) first.

        The last few frames are kept (CACHE_FRAMES, CACHE_BYTES; the least recently used go first), so stepping back and forth
        between data logs does not read them again.  A job that walks through all the logs passes cache=False: each frame is
        used once, and kept it would push out the ones the viewer needs and leave 100 MB behind."""
        key = (n, tuple(columns) if columns else None)
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
        info = self.file_info(n)
        if info is None:
            raise KeyError(f"file {n} is not in this run")
        want = None
        if columns:
            want = list(dict.fromkeys(list(META) + [c for c in columns if c in self.columns]))
        t = pq.read_table(os.path.join(self.parts_dir, stitch_part(n)), columns=want)
        df = t.to_pandas()
        del t
        release_arrow_memory()
        df.insert(0, "COUNTER", df["RAW_COUNTER"].astype(np.int64) + info["offset"])
        if cache:
            with self._cache_lock:
                self._cache[key] = df
                self._cache.move_to_end(key)
                total = sum(f.memory_usage(deep=False).sum() for f in self._cache.values())
                while len(self._cache) > 1 and (len(self._cache) > CACHE_FRAMES or total > CACHE_BYTES):
                    _, old = self._cache.popitem(last=False)
                    total -= old.memory_usage(deep=False).sum()
        return df

    def overview(self, columns=None) -> pd.DataFrame:
        path = os.path.join(self.dir, "overview.parquet")
        if not os.path.exists(path):
            self.build_overview()
        want = None
        if columns:
            want = ["COUNTER"] + list(META) + [c for c in columns if c in self.columns]
        df = pq.read_table(path, columns=want).to_pandas()
        release_arrow_memory()
        return df

    def locate(self, counter: int):
        """Global COUNTER -> (file number, raw counter)."""
        offs = [f["offset"] for f in self.files]
        i = max(0, bisect.bisect_right(offs, int(counter)) - 1)
        f = self.files[i]
        return f["n"], int(counter) - f["offset"]

    def counter_of(self, n, raw_counter):
        f = self.file_info(n)
        return None if f is None else f["offset"] + int(raw_counter)

    # ------------------------------------------------------------------ settings stored in run.json
    def get(self, key, default=None):
        return self.meta.get(key, default)

    def set(self, key, value):
        self.meta[key] = value
        self.save()

    @property
    def marks_path(self):
        return os.path.join(self.dir, "marks.json")

    def launcher_counter(self):
        lc = self.meta.get("launcher_counter")
        if lc is not None:
            return int(lc)
        lf = self.profile.run_opts.get("launcher_file")
        if lf is not None and self.file_info(int(lf)):
            return self.file_info(int(lf))["offset"]
        return 0


def stitch_part(n):
    return f"part_{n:05d}.parquet"
