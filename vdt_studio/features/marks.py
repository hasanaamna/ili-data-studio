"""Feature marks (launcher, receiver, bends, welds, valves ...) stored in run_dir/marks.json."""
from __future__ import annotations

import copy
import json
import os
import time
import uuid
from dataclasses import dataclass, field

FEATURE_TYPES = [
    "LAUNCHER", "RECEIVER",
    "BEND_FIELD", "BEND_HOT_INDUCTION", "BEND_ELBOW", "BEND",
    "GIRTH_WELD", "VALVE", "TEE", "FLANGE", "REDUCER", "AGM",
    "CASING_CROSSING", "SLEEVE", "DENT_OVALITY", "WT_CHANGE", "SUPPORT",
    "METAL_LOSS", "ANOMALY", "CUSTOM",
]
SPAN_TYPES = {"BEND_FIELD", "BEND_HOT_INDUCTION", "BEND_ELBOW", "BEND", "CASING_CROSSING", "SLEEVE"}


@dataclass
class Mark:
    type: str
    counter: int
    counter_end: int | None = None
    comment: str = ""
    clock: str = ""
    file_no: int | None = None
    raw_counter: int | None = None
    distance_m: float | None = None
    pipebook_ref: str = ""
    pipebook_m: float | None = None      # distance from launcher per pipebook (makes the mark a distance anchor)
    source: str = "manual"               # manual / suggested
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    created: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))

    @property
    def mid_counter(self):
        return self.counter if self.counter_end is None else (self.counter + self.counter_end) // 2

    @property
    def is_bend(self):
        return self.type.startswith("BEND")


_FIELDS = tuple(Mark.__dataclass_fields__)


def _as_dict(m: Mark) -> dict:
    """The fields of a mark as a plain dict (what dataclasses.asdict gives for these plain values, without its deep copy)."""
    return {k: getattr(m, k) for k in _FIELDS}


class MarkStore:
    def __init__(self, path):
        self.path = path
        self.marks: list[Mark] = []
        self._undo = []
        if os.path.exists(path):
            self.load()

    def load(self):
        with open(self.path, encoding="utf-8") as fh:
            d = json.load(fh)
        self.marks = []
        for m in d.get("marks", []):
            m = {k: v for k, v in m.items() if k in Mark.__dataclass_fields__}
            self.marks.append(Mark(**m))
        self.sort()

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"marks": [_as_dict(m) for m in self.marks]}, fh, indent=1)
        os.replace(tmp, self.path)

    def sort(self):
        self.marks.sort(key=lambda m: m.counter)

    def _snap(self):
        self._undo.append([copy.copy(m) for m in self.marks])
        self._undo = self._undo[-50:]

    def add(self, mark: Mark):
        self._snap()
        if mark.type in ("LAUNCHER", "RECEIVER"):
            self.marks = [m for m in self.marks if m.type != mark.type]
        self.marks.append(mark)
        self.sort()
        self.save()
        return mark

    def add_many(self, marks):
        """Several marks as one step (one undo, one save): the same marks, in the same order, as add() for each of them."""
        marks = list(marks)
        if not marks:
            return marks
        self._snap()
        for mark in marks:
            if mark.type in ("LAUNCHER", "RECEIVER"):
                self.marks = [m for m in self.marks if m.type != mark.type]
            self.marks.append(mark)
        self.sort()
        self.save()
        return marks

    def remove(self, mark_id):
        self._snap()
        self.marks = [m for m in self.marks if m.id != mark_id]
        self.save()

    def update(self, mark_id, **kw):
        self._snap()
        for m in self.marks:
            if m.id == mark_id:
                for k, v in kw.items():
                    setattr(m, k, v)
        self.sort()
        self.save()

    def update_many(self, updates):
        """updates: [(mark_id, {field: value}), ...] as one step (one undo, one save), like update() for each of them."""
        updates = list(updates)
        if not updates:
            return
        self._snap()
        for mark_id, kw in updates:
            for m in self.marks:
                if m.id == mark_id:
                    for k, v in kw.items():
                        setattr(m, k, v)
        self.sort()
        self.save()

    def undo(self):
        if self._undo:
            self.marks = self._undo.pop()
            self.save()
            return True
        return False

    def of_type(self, t):
        return [m for m in self.marks if m.type == t]

    def first(self, t):
        x = self.of_type(t)
        return x[0] if x else None

    def bends(self):
        return [m for m in self.marks if m.is_bend]

    def in_range(self, c0, c1):
        return [m for m in self.marks if (m.counter_end or m.counter) >= c0 and m.counter <= c1]
