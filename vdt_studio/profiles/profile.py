"""Tool profiles.

A tool profile is a JSON file that describes one tool type / size: where its raw
files are, how each line is laid out, which columns are sensors, which arms are
NOT USED, the odometer scale and so on.  A new tool size is a new profile file,
never a code change.  See docs/USER_MANUAL.md, chapter "Tool profiles".
"""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

BUILTIN_DIR = Path(__file__).with_name("builtin")
FORMATS = ("raw_mcu_txt", "csv_export")
TOOL_TYPES = ("EGP", "CALIPER", "MFL", "OTHER")


def user_profile_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    p = Path(base) / "VDT_ILI_Studio" / "profiles"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class MCU:
    name: str
    folder: str
    columns: list            # one entry per value after the counter; None/"" = gap column (dropped)
    role: str = "data"       # data | daq | sensors | odometer

    @property
    def nvals(self) -> int:
        return len(self.columns)

    @property
    def keep_idx(self) -> list:
        return [i for i, c in enumerate(self.columns) if c]

    @property
    def kept(self) -> list:
        return [c for c in self.columns if c]


@dataclass
class Profile:
    raw: dict
    path: str = ""
    mcus: list = field(default_factory=list)

    # ---- basic fields -------------------------------------------------
    @property
    def name(self) -> str:
        return self.raw.get("name", "unnamed")

    @property
    def tool_type(self) -> str:
        return self.raw.get("tool_type", "EGP")

    @property
    def size_inch(self):
        return self.raw.get("size_inch")

    @property
    def input(self) -> dict:
        return self.raw.get("input", {})

    @property
    def fmt(self) -> str:
        return self.input.get("format", "raw_mcu_txt")

    @property
    def file_pattern(self) -> str:
        return self.input.get("file_pattern", "DataLogs-{n}.txt")

    def file_regex(self):
        pat = re.escape(self.file_pattern).replace(re.escape("{n}"), r"(\d+)")
        return re.compile("^" + pat + "$", re.I)

    def file_name(self, n: int) -> str:
        return self.file_pattern.replace("{n}", str(n))

    @property
    def sensors(self) -> list:
        return list(self.raw.get("sensors", {}).get("ring_order", []))

    @property
    def not_used(self) -> set:
        return set(self.raw.get("sensors", {}).get("not_used", []))

    @property
    def ring_closed(self) -> bool:
        return bool(self.raw.get("sensors", {}).get("ring_closed", True))

    @property
    def imu(self) -> dict:
        return self.raw.get("imu", {"roll": "ROLL", "pitch": "PITCH", "yaw": "YAW"})

    @property
    def odometer(self) -> dict:
        return self.raw.get("odometer", {})

    @property
    def odo_mcu(self):
        return self.odometer.get("mcu")

    @property
    def odo_last_file(self):
        return self.odometer.get("last_file")

    @property
    def mm_per_count(self) -> float:
        return float(self.odometer.get("mm_per_count", 0) or 0)

    @property
    def run_opts(self) -> dict:
        d = {"launcher_file": None, "max_fill_rows": 1500, "overview_step": 40}
        d.update(self.raw.get("run", {}))
        return d

    @property
    def data_columns(self) -> list:
        """Data columns of a stitched file, in output order (raw format)."""
        out = []
        for m in self.mcus:
            out += m.kept
        return out

    def to_json(self) -> str:
        return json.dumps(self.raw, indent=2)

    def copy(self) -> "Profile":
        return from_dict(copy.deepcopy(self.raw), self.path)


def from_dict(d: dict, path: str = "") -> Profile:
    p = Profile(raw=d, path=path)
    for m in d.get("mcus", []):
        p.mcus.append(MCU(name=m["name"], folder=m.get("folder", m["name"]),
                          columns=[c or None for c in m.get("columns", [])],
                          role=m.get("role", "data")))
    return p


def load(path) -> Profile:
    with open(path, "r", encoding="utf-8") as fh:
        d = json.load(fh)
    return from_dict(d, str(path))


def save(profile_or_dict, path):
    d = profile_or_dict.raw if isinstance(profile_or_dict, Profile) else profile_or_dict
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=2)


def list_profiles() -> list:
    """(label, path) of built-in and user profiles."""
    out = []
    for folder, tag in ((BUILTIN_DIR, "built-in"), (user_profile_dir(), "user")):
        for f in sorted(Path(folder).glob("*.json")):
            try:
                out.append((f"{load(f).name}  [{tag}]", str(f)))
            except Exception:
                out.append((f"{f.name}  [{tag}, INVALID]", str(f)))
    return out


def validate(d: dict) -> list:
    """Return a list of human readable problems (empty list = profile OK)."""
    err = []
    if not isinstance(d, dict):
        return ["Profile must be a JSON object."]
    if not d.get("name"):
        err.append("'name' is missing.")
    if d.get("tool_type", "EGP") not in TOOL_TYPES:
        err.append(f"'tool_type' must be one of {TOOL_TYPES}.")
    inp = d.get("input", {})
    fmt = inp.get("format", "raw_mcu_txt")
    if fmt not in FORMATS:
        err.append(f"input.format must be one of {FORMATS}.")
    if "{n}" not in inp.get("file_pattern", "DataLogs-{n}.txt"):
        err.append("input.file_pattern must contain {n} (the file number), e.g. DataLogs-{n}.txt")
    ring = d.get("sensors", {}).get("ring_order", [])
    if not ring:
        err.append("sensors.ring_order is empty: list the sensor columns in ring order.")
    if len(set(ring)) != len(ring):
        err.append("sensors.ring_order has duplicate names.")
    for s in d.get("sensors", {}).get("not_used", []):
        if s not in ring:
            err.append(f"sensors.not_used: '{s}' is not in ring_order.")
    names = set()
    if fmt == "raw_mcu_txt":
        mcus = d.get("mcus", [])
        if not mcus:
            err.append("mcus is empty: a raw_mcu_txt profile needs at least one MCU.")
        mnames = set()
        for i, m in enumerate(mcus):
            if not m.get("name"):
                err.append(f"mcus[{i}] has no name.")
            if m.get("name") in mnames:
                err.append(f"MCU name '{m.get('name')}' is used twice.")
            mnames.add(m.get("name"))
            cols = m.get("columns", [])
            if not cols:
                err.append(f"MCU '{m.get('name')}' has no columns.")
            for c in cols:
                if c:
                    if c in names:
                        err.append(f"Column '{c}' appears in more than one MCU.")
                    names.add(c)
        for s in ring:
            if s not in names:
                err.append(f"Sensor '{s}' (ring_order) is not a column of any MCU.")
        om = d.get("odometer", {}).get("mcu")
        if om and om not in mnames:
            err.append(f"odometer.mcu '{om}' is not an MCU name.")
    else:
        if not inp.get("counter_column"):
            err.append("input.counter_column is required for csv_export (e.g. SerialNo).")
    imu = d.get("imu", {})
    if fmt == "raw_mcu_txt":
        for k in ("roll", "pitch", "yaw"):
            if imu.get(k) and imu[k] not in names:
                err.append(f"imu.{k} column '{imu[k]}' is not a column of any MCU.")
    odo = d.get("odometer", {})
    if odo.get("mm_per_count") is not None:
        try:
            if float(odo["mm_per_count"]) < 0:
                err.append("odometer.mm_per_count must be >= 0.")
        except (TypeError, ValueError):
            err.append("odometer.mm_per_count must be a number.")
    for dc in odo.get("distance_columns", []):
        if not dc.get("column"):
            err.append("odometer.distance_columns entries need a 'column'.")
    return err


def make_raw_profile(name, tool_type="EGP", size_inch=None, sensor_mcus=3, sensors_per_mcu=16,
                     group_size=4, gap_after_group=1, arm_prefix="F", sensors_per_arm=4,
                     mcu_folder_fmt="FLAPPER_MCU_{i}", daq_folder="DAC_MAIN_MCU", daq_columns=None,
                     odo_folder="ODO_MCU", odo_wheels=4, odo_channels_per_wheel=4, mm_per_count=61.25,
                     odo_last_file=None, not_used=None, file_pattern="DataLogs-{n}.txt",
                     sample_rate_hz=1500, file_seconds=60, launcher_file=None):
    """Build a raw_mcu_txt profile dict from a few numbers (used by the profile wizard)."""
    daq_columns = daq_columns if daq_columns is not None else [
        "ROLL", "PITCH", "YAW", "ODO1", "ODO1_SPEED", "ODO2", "ODO2_SPEED", "VELOCITY",
        "BATTERY_PCT", "BATTERY_V", "TEMP1", "TEMP2"]
    mcus, ring = [], []
    if daq_folder and daq_columns:
        mcus.append({"name": "DAQ", "folder": daq_folder, "role": "daq", "columns": list(daq_columns)})
    k = 0
    for i in range(1, sensor_mcus + 1):
        cols = []
        for j in range(sensors_per_mcu):
            arm = k // sensors_per_arm + 1
            h = k % sensors_per_arm + 1
            nm = f"{arm_prefix}{arm}H{h}"
            ring.append(nm)
            cols.append(nm)
            k += 1
            if group_size and gap_after_group and (j + 1) % group_size == 0:
                cols += [None] * gap_after_group
        mcus.append({"name": f"MCU{i}", "folder": mcu_folder_fmt.format(i=i), "role": "sensors",
                     "columns": cols})
    odo = {}
    if odo_folder and odo_wheels:
        cols = []
        for w in range(1, odo_wheels + 1):
            for c in range(1, odo_channels_per_wheel + 1):
                cols.append(f"ODO{w}_C{c}")
            if gap_after_group:
                cols += [None] * gap_after_group
        mcus.append({"name": "ODO", "folder": odo_folder, "role": "odometer", "columns": cols})
        odo = {"mcu": "ODO", "last_file": odo_last_file, "mm_per_count": mm_per_count,
               "distance_columns": [], "default": None}
    return {
        "profile_version": 1, "name": name, "tool_type": tool_type, "size_inch": size_inch,
        "description": "Created with the profile wizard.",
        "input": {"format": "raw_mcu_txt", "file_pattern": file_pattern, "line_prefix": "$",
                  "line_suffix": "#", "delimiter": ",", "encoding": "latin-1"},
        "sample_rate_hz": sample_rate_hz, "file_seconds": file_seconds,
        "mcus": mcus,
        "sensors": {"ring_order": ring, "not_used": list(not_used or []), "ring_closed": True,
                    "unit": "raw counts"},
        "imu": {"roll": "ROLL", "pitch": "PITCH", "yaw": "YAW"} if daq_columns and "ROLL" in daq_columns else {},
        "odometer": odo,
        "run": {"launcher_file": launcher_file, "max_fill_rows": 1500, "overview_step": 40},
    }
