"""Regenerate the built-in tool profiles (run from the project root)."""
import json, sys
sys.path.insert(0, ".")
from vdt_studio.profiles.profile import make_raw_profile, validate

OUT = "vdt_studio/profiles/builtin/"
nu26 = [f"F{f}H{h}" for f in (4, 8, 12) for h in range(1, 5)] + \
       [f"F{f}H{h}" for f in (3, 7, 11) for h in (3, 4)]

p = make_raw_profile("26in EGP (AEGP) - raw MCU logs", "EGP", 26, sensor_mcus=3, sensors_per_mcu=16,
                     odo_last_file=220, not_used=nu26, launcher_file=49)
p["description"] = ("VDT 26 inch AEGP tool, 48 hall sensors on 12 arms (F1..F12, H1..H4), 30 used. "
                    "Raw folders DAC_MAIN_MCU, FLAPPER_MCU_1..3, ODO_MCU, lines '$counter,v1,..#', "
                    "counter restarts in every 60 s DataLogs-N.txt. 1 ODO count = 61.25 mm. "
                    "ODO MCU stopped after file 220 in the 17 km run (only 202 files exist).")
for m in p["mcus"]:
    if m["name"] == "DAQ":
        m["units"] = {"ROLL": "deg", "PITCH": "deg", "YAW": "deg"}
json.dump(p, open(OUT + "egp26_raw.json", "w"), indent=2)

ring = [f"F{f}H{h}" for f in range(1, 13) for h in range(1, 5)]
q = {
    "profile_version": 1, "name": "26in EGP (AEGP) - VDT CSV export (105 col)", "tool_type": "EGP",
    "size_inch": 26,
    "description": ("DataLogs-N.csv exported by the VDT logger software: SerialNo (restarts per log), "
                    "ROLL..TEMP2, Filename, F1H1..F12P4 (P = 0 gap), M1H1..M4P4, ScaledMxH1, "
                    "Oddometer_count_1..4, ODDO1..4 (mm), max_oddo (mm)."),
    "input": {"format": "csv_export", "file_pattern": "DataLogs-{n}.csv", "counter_column": "SerialNo",
              "file_column": "Filename", "drop_columns_regex": "^(F\\d+P\\d+|M\\dP\\d)$",
              "encoding": "latin-1"},
    "sample_rate_hz": 1500, "file_seconds": 60,
    "sensors": {"ring_order": ring, "not_used": nu26, "ring_closed": True, "unit": "raw counts"},
    "imu": {"roll": "ROLL", "pitch": "PITCH", "yaw": "YAW"},
    "odometer": {"mcu": None, "last_file": None, "mm_per_count": 61.25,
                 "distance_columns": [
                     {"name": "ODO1", "column": "Oddometer_count_1", "scale_mm": 61.25},
                     {"name": "ODO2", "column": "Oddometer_count_2", "scale_mm": 61.25},
                     {"name": "ODO3", "column": "Oddometer_count_3", "scale_mm": 61.25},
                     {"name": "ODO4", "column": "Oddometer_count_4", "scale_mm": 61.25},
                     {"name": "MAX", "column": "max_oddo", "scale_mm": 1.0}],
                 "default": "MAX"},
    "run": {"launcher_file": 49, "max_fill_rows": 1500, "overview_step": 40},
}
json.dump(q, open(OUT + "egp26_csv_export.json", "w"), indent=2)

r = make_raw_profile("8in EGP - example (2 MCU x 8 sensors)", "EGP", 8, sensor_mcus=2, sensors_per_mcu=8,
                     group_size=4, odo_wheels=2, odo_channels_per_wheel=4, mm_per_count=40.0,
                     launcher_file=1)
r["description"] = "Example small tool used by the tests and the manual. Edit to match a real 8in tool."
r["odometer"]["distance_columns"] = [{"name": "ODO1", "column": "ODO1_C1", "scale_mm": 40.0},
                                     {"name": "ODO2", "column": "ODO2_C1", "scale_mm": 40.0}]
r["odometer"]["default"] = "MAX"
json.dump(r, open(OUT + "egp08_example.json", "w"), indent=2)

s = make_raw_profile("12in MFL - template (4 MCU x 24 hall)", "MFL", 12, sensor_mcus=4, sensors_per_mcu=24,
                     group_size=4, arm_prefix="M", sensors_per_arm=4, mcu_folder_fmt="MFL_MCU_{i}",
                     mm_per_count=50.0)
s["description"] = ("Template for an MFL tool: 96 hall channels on 24 magnet modules (M1H1..M24H4). "
                    "Change folders, columns and odometer scale to match the real tool.")
json.dump(s, open(OUT + "mfl12_template.json", "w"), indent=2)

for f in ("egp26_raw", "egp26_csv_export", "egp08_example", "mfl12_template"):
    e = validate(json.load(open(OUT + f + ".json")))
    print(f, "OK" if not e else e)
