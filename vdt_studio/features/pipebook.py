"""Pipe book (pipe tally) overlay: bends and welds with their distance along the line.

Accepted CSV inputs (headers, case-insensitive):
  * bend list  : PIPEBOOK_BEND_NO, BEND_TYPE, START_DIST_M, END_DIST_M, MID_DIST_M [, TOTAL_ANGLE_DEG, BEND_DIRECTION]
  * pipe tally : PIPE_SEQ, UPSTREAM_WELD_ID, DIST_FROM_START_M, PIPE_LENGTH_M [, BEND_TYPE, WT_MM]
  * team tally : Features, Datalogs, width, Oddo, degree   (one row per pipe: length, distance at its downstream end,
                 'bend' in Features and the angle in degree; this is the UPDATED_PIPEBOOK file of the EGP Stack Viewer)
  * any CSV with at least NAME/ID + DIST_M (or DISTANCE_M) columns
Distances in the pipe book are from its own start; `launcher_at_m` says where the
launcher sits in pipe book metres, so distance from launcher = pipe book m - launcher_at_m.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pandas as pd


def parse_degrees(text):
    """Bend angle in degrees from the way a pipe book writes it: '10°', '7°30' (= 7.5), '07°', '10°30¨', '37', '31•'.

    Returns None when the text holds no number.  The number after the degree sign is minutes of arc."""
    if text is None or (isinstance(text, float) and text != text):
        return None
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:[^\d\s.]\s*(\d+))?", str(text))
    if not m:
        return None
    deg = float(m.group(1))
    if m.group(2):
        deg += min(float(m.group(2)), 59.0) / 60.0
    return deg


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
        # Odometer metres per pipe book metre.  The odometer reads a little short of the pipe book (wheel slip), so when the
        # distance comes from the odometer table the pipe book positions are scaled by this; 1.0 for every other method.
        self.scale = 1.0

    @classmethod
    def load(cls, path, launcher_at_m=0.0):
        df = pd.read_csv(path, encoding="utf-8-sig", low_memory=False)
        cols = {c.upper().strip(): c for c in df.columns}
        items = []
        if {"FEATURES", "WIDTH", "ODDO"} <= set(cols):
            items = cls._team_tally(df, cols)
        elif "PIPEBOOK_BEND_NO" in cols and "START_DIST_M" in cols:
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
        items = [i for i in items if i.start_m == i.start_m]     # a row with a blank distance has no place on the line
        for i in items:
            if i.end_m != i.end_m:                               # blank end: a point at its start, like a blank pipe length
                i.end_m = i.start_m
        return cls(items, launcher_at_m, path)

    @staticmethod
    def _team_tally(df, cols):
        """Welds and bends of the team's pipe tally: one row per pipe, Oddo = distance at the pipe's downstream end."""
        items = []
        feat, width, oddo = df[cols["FEATURES"]], pd.to_numeric(df[cols["WIDTH"]], errors="coerce"), \
            pd.to_numeric(df[cols["ODDO"]], errors="coerce")
        deg = df[cols["DEGREE"]] if "DEGREE" in cols else None
        for i in range(len(df)):
            w, end = width.iloc[i], oddo.iloc[i]
            if end != end or w != w or w <= 0:
                continue
            start = float(end - w)
            items.append(PBItem(f"W{i}", "WELD", start, start, ""))
            f = feat.iloc[i]
            if isinstance(f, str) and "BEND" in f.upper():
                a = parse_degrees(deg.iloc[i]) if deg is not None else None
                items.append(PBItem(f"PIPE {i}", "BEND", start, float(end), "" if a is None else f"{a:g} deg bend"))
        return items

    def rel(self, item):
        """(start, end) of an item in metres from the launcher."""
        return item.start_m - self.launcher_at_m, item.end_m - self.launcher_at_m

    def odo_rel(self, item):
        """(start, end) of an item in odometer metres from the launcher: rel() times the odometer scale."""
        s, e = self.rel(item)
        return s * self.scale, e * self.scale

    def bends(self):
        return [i for i in self.items if i.kind == "BEND"]

    def next_bend(self, dist_from_launcher_m):
        for b in self.bends():
            s, e = self.odo_rel(b)
            if e >= dist_from_launcher_m:
                return b, max(0.0, s - dist_from_launcher_m)
        return None, None

    def nearest_bend(self, dist_from_launcher_m, max_m=200.0):
        best, bd = None, None
        for b in self.bends():
            s, e = self.odo_rel(b)
            d = abs((s + e) / 2 - dist_from_launcher_m)
            if bd is None or d < bd:
                best, bd = b, d
        return (best, bd) if best is not None and bd <= max_m else (None, None)

    def find(self, ref):
        for i in self.items:
            if i.ref.upper() == str(ref).upper():
                return i
        return None
