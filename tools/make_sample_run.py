"""Write a small synthetic raw run (for tests, demos and the manual).

  python tools/make_sample_run.py <out folder> [--profile egp26|egp08] [--files 3] [--rows 6000]

Data: hall sensors with a baseline + noise + girth weld spikes every ~2500 rows, a bend
(yaw ramp + arm deflection) in file 2, ODO counts that increase, a few corrupt lines,
a gap in MCU2 and a dead sensor.
"""
import argparse, json, os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from vdt_studio.profiles import profile as prof

BUILTIN = os.path.join(os.path.dirname(__file__), "..", "vdt_studio", "profiles", "builtin")


def make(out, which="egp26", nfiles=3, rows=6000, seed=1, odo_files=None):
    p = prof.load(os.path.join(BUILTIN, {"egp26": "egp26_raw.json", "egp08": "egp08_example.json"}[which]))
    rng = np.random.default_rng(seed)
    total = nfiles * rows
    t = np.arange(total)
    ns = len(p.sensors)
    base = 45000 + rng.normal(0, 800, ns)
    S = base + rng.normal(0, 15, (total, ns))
    for w in range(1200, total, 2500):          # girth welds
        S[w:w + 6] += 400
    b0, b1 = rows + 1500, rows + 3500           # bend in file 2
    half = ns // 2
    S[b0:b1, :half] += 300
    S[b0:b1, half:] -= 300
    S[:, 5] = 0                                  # dead sensor
    yaw = 120 + np.where(t < b0, 0, np.where(t > b1, 20, (t - b0) / (b1 - b0) * 20)) + rng.normal(0, 0.05, total)
    pitch = rng.normal(0, 0.05, total)
    roll = 6.4 + rng.normal(0, 0.1, total)
    odo = (t // 25).astype(int)
    daq = {"ROLL": roll, "PITCH": pitch, "YAW": yaw}
    odo_files = nfiles if odo_files is None else odo_files
    for m in p.mcus:
        d = os.path.join(out, m.folder); os.makedirs(d, exist_ok=True)
        if m.name == "ODO" and odo_files <= 0:
            continue
        for f in range(1, nfiles + 1):
            if m.name == "ODO" and f > odo_files:
                continue
            lines = []
            for r in range(rows):
                g = (f - 1) * rows + r
                if m.name == "MCU2" and f == 2 and 100 <= r < 130:
                    continue                    # short gap -> forward fill
                if m.name == "MCU1" and f == 3 and 3000 <= r < 5000:
                    continue                    # long gap -> DATA MISSING
                vals = []
                for c in m.columns:
                    if c is None:
                        vals.append("0")
                    elif c in p.sensors:
                        vals.append(str(int(S[g, p.sensors.index(c)])))
                    elif c in daq:
                        vals.append(f"{daq[c][g]:.2f}")
                    elif c.startswith("ODO") and "_C" in c:
                        vals.append(str(odo[g] + int(c[3]) * 1000))
                    else:
                        vals.append("0")
                lines.append(f"${r}," + ",".join(vals) + "#")
                if r == 50 and m.name == "DAQ":
                    lines.append("$5x,garbage#")
            with open(os.path.join(d, p.file_name(f)), "w", newline="") as fh:
                fh.write("\r\n".join(lines) + "\r\n")
    return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("--profile", default="egp26")
    ap.add_argument("--files", type=int, default=3); ap.add_argument("--rows", type=int, default=6000)
    ap.add_argument("--odo-files", type=int)
    a = ap.parse_args()
    make(a.out, a.profile, a.files, a.rows, odo_files=a.odo_files)
    print("sample run written to", a.out)
