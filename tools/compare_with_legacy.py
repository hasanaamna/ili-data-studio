"""Acceptance check: compare a Data Studio export with the legacy EGP26_STITCHED CSV of the same raw file.

  python tools/compare_with_legacy.py <new EGP26_LOG_NNN.csv> <legacy EGP26_LOG_NNN.csv>

COUNTER is compared relative to the first row (a partial run starts at another offset);
DISTANCE_MM is ignored (blank in the legacy output).  Numbers are compared as numbers.
"""
import sys
import numpy as np
import pandas as pd


def main(a, b):
    A = pd.read_csv(a, low_memory=False, keep_default_na=False, na_values=[""])
    B = pd.read_csv(b, low_memory=False, keep_default_na=False, na_values=[""])
    ok = True
    if list(A.columns) != list(B.columns):
        print("COLUMNS DIFFER:", set(A.columns) ^ set(B.columns)); ok = False
    if len(A) != len(B):
        print(f"ROWS DIFFER: {len(A)} vs {len(B)}"); return 1
    A["COUNTER"] -= A["COUNTER"].iloc[0]; B["COUNTER"] -= B["COUNTER"].iloc[0]
    bad = []
    for c in A.columns:
        if c == "DISTANCE_MM" or c not in B:
            continue
        x, y = A[c], B[c]
        if c in ("ODO_STATUS", "REMARKS"):
            d = (x.fillna("") != y.fillna(""))
        else:
            xf, yf = x.astype(float).to_numpy(), y.astype(float).to_numpy()
            d = ~((np.isclose(xf, yf, atol=1e-6)) | (np.isnan(xf) & np.isnan(yf)))
        if d.any():
            bad.append((c, int(d.sum()), int(np.flatnonzero(np.asarray(d))[0])))
    for c, n, first in bad:
        print(f"DIFF {c}: {n} rows (first at row {first})"); ok = False
    print(f"{len(A):,} rows x {len(A.columns)} columns compared:", "IDENTICAL" if ok else "DIFFERENCES FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
