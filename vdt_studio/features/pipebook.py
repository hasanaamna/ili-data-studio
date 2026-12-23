"""Pipe book (pipe tally) overlay: bends and welds with their distance along the line.

Accepted CSV inputs (headers, case-insensitive):
  * bend list  : PIPEBOOK_BEND_NO, BEND_TYPE, START_DIST_M, END_DIST_M, MID_DIST_M [, TOTAL_ANGLE_DEG, BEND_DIRECTION]
  * pipe tally : PIPE_SEQ, UPSTREAM_WELD_ID, DIST_FROM_START_M, PIPE_LENGTH_M [, BEND_TYPE, WT_MM]
  * any CSV with at least NAME/ID + DIST_M (or DISTANCE_M) columns
Distances in the pipe book are from its own start; `launcher_at_m` says where the
launcher sits in pipe book metres, so distance from launcher = pipe book m - launcher_at_m.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass
class PBItem:
    ref: str
    kind: str        # BEND / WELD / OTHER
    start_m: float
    end_m: float
    text: str = ""

    @property
    def mid_m(self):
        return (self.start_m + self.end_m) / 2


class Pipebook:
    def __init__(self, items=None, launcher_at_m=0.0, source=""):
        self.items: list[PBItem] = sorted(items or [], key=lambda i: i.start_m)
        self.launcher_at_m = float(launcher_at_m)
        self.source = source

    @classmethod
    def load(cls, path, launcher_at_m=0.0):
        df = pd.read_csv(path, encoding="utf-8-sig", low_memory=False)
        cols = {c.upper().strip(): c for c in df.columns}
        items = []
        if "PIPEBOOK_BEND_NO" in cols and "START_DIST_M" in cols:
            for _, r in df.iterrows():
                txt = " ".join(str(r[cols[k]]) for k in ("BEND_TYPE", "BEND_DIRECTION", "TOTAL_ANGLE_DEG")
                               if k in cols and pd.notna(r[cols[k]]))
                items.append(PBItem(str(r[cols["PIPEBOOK_BEND_NO"]]), "BEND", float(r[cols["START_DIST_M"]]),
                                    float(r[cols["END_DIST_M"]]), txt))
        elif "DIST_FROM_START_M" in cols:
            for _, r in df.iterrows():
                d0 = float(r[cols["DIST_FROM_START_M"]])
                ln = float(r[cols["PIPE_LENGTH_M"]]) if "PIPE_LENGTH_M" in cols and pd.notna(r[cols["PIPE_LENGTH_M"]]) else 0.0
                wid = r[cols["UPSTREAM_WELD_ID"]] if "UPSTREAM_WELD_ID" in cols else ""
                if isinstance(wid, str) and wid.strip():
                    items.append(PBItem(wid.strip(), "WELD", d0, d0, ""))
                bt = r[cols["BEND_TYPE"]] if "BEND_TYPE" in cols else None
                if isinstance(bt, str) and bt.strip():
                    seq = r[cols["PIPE_SEQ"]] if "PIPE_SEQ" in cols else ""
                    items.append(PBItem(f"PIPE {seq}", "BEND", d0, d0 + ln, bt.strip()))
        else:
            name = next((cols[k] for k in ("NAME", "ID", "REF", "FEATURE") if k in cols), None)
            dist = next((cols[k] for k in ("DIST_M", "DISTANCE_M", "CHAINAGE_M") if k in cols), None)
            if not name or not dist:
                raise ValueError("Pipe book CSV not recognised: need PIPEBOOK_BEND_NO/START_DIST_M, "
                                 "DIST_FROM_START_M, or NAME + DIST_M columns.")
            kind = cols.get("KIND") or cols.get("TYPE")
            for _, r in df.iterrows():
                k = str(r[kind]).upper() if kind else "OTHER"
                items.append(PBItem(str(r[name]), "BEND" if "BEND" in k else ("WELD" if "WELD" in k else "OTHER"),
                                    float(r[dist]), float(r[dist]), ""))
        return cls(items, launcher_at_m, path)

    def rel(self, item):
        """(start, end) of an item in metres from the launcher."""
        return item.start_m - self.launcher_at_m, item.end_m - self.launcher_at_m

    def bends(self):
        return [i for i in self.items if i.kind == "BEND"]

    def next_bend(self, dist_from_launcher_m):
        for b in self.bends():
            s, e = self.rel(b)
            if e >= dist_from_launcher_m:
                return b, max(0.0, s - dist_from_launcher_m)
        return None, None

    def nearest_bend(self, dist_from_launcher_m, max_m=200.0):
        best, bd = None, None
        for b in self.bends():
            s, e = self.rel(b)
            d = abs((s + e) / 2 - dist_from_launcher_m)
            if bd is None or d < bd:
                best, bd = b, d
        return (best, bd) if best is not None and bd <= max_m else (None, None)

    def find(self, ref):
        for i in self.items:
            if i.ref.upper() == str(ref).upper():
                return i
        return None
