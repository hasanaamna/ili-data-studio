"""Sensor health, repair for display, amplification and anomaly highlight.

Repair rule (agreed with VDT): a dead sensor (missing / zero / flat / saturated in
a block of rows) or a NOT USED sensor is drawn with the values of the nearest
working neighbour round the ring (n-1 / n+1, then n+-2 ..., last sensor is next
to the first when the ring is closed).  Dead sensors are shifted to their own
baseline; NOT USED sensors get the neighbour's values as they are.  NOT USED and
dead sensors are never used as a source.  This is for viewing only: raw data
and exports are never changed.
"""
from __future__ import annotations

import numpy as np

BLOCK = 2000
FLAT_TOL = 0.5
MISSING_FRAC = 0.8
REASON = {0: "OK", 1: "MISSING", 2: "ZERO", 3: "FLAT", 4: "SATURATED", 6: "NOT USED"}


def fast_nanmedian(a, axis=None):
    """np.nanmedian, but uses np.median (much faster, same result) when there are no NaNs."""
    a = np.asarray(a, float)
    if not np.isnan(a).any():
        return np.median(a, axis=axis)
    with np.errstate(all="ignore"):
        return np.nanmedian(a, axis=axis)


def classify(S, unused, block=BLOCK, gmin=None, gmax=None):
    """Health code per sensor and block (sensors x blocks)."""
    n, ns = S.shape
    nb = max(1, (n + block - 1) // block)
    with np.errstate(all="ignore"):
        gmin = np.nanmin(S) if gmin is None else gmin
        gmax = np.nanmax(S) if gmax is None else gmax
    code = np.zeros((ns, nb), np.uint8)
    for b in range(nb):
        blk = S[b * block:(b + 1) * block]
        cnt = np.sum(~np.isnan(blk), axis=0)
        with np.errstate(all="ignore"):
            lo = np.nanmin(blk, axis=0)
            hi = np.nanmax(blk, axis=0)
            mean = np.nanmean(blk, axis=0)
        for k in range(ns):
            if unused[k]:
                code[k, b] = 6
            elif cnt[k] <= len(blk) * (1 - MISSING_FRAC):
                code[k, b] = 1
            elif hi[k] - lo[k] <= FLAT_TOL:
                if abs(mean[k]) <= FLAT_TOL:
                    code[k, b] = 2
                elif hi[k] >= gmax - FLAT_TOL or lo[k] <= gmin + FLAT_TOL:
                    code[k, b] = 4
                else:
                    code[k, b] = 3
    return code


def ring_neighbours(k, ns, closed=True):
    for d in range(1, ns):
        for j in (k - d, k + d):
            if closed:
                yield j % ns
            elif 0 <= j < ns:
                yield j


def repair(S, unused, closed=True, block=BLOCK):
    """Return (repaired copy, code matrix, list of (sensor, block, source, reason))."""
    S = np.asarray(S, float)
    n, ns = S.shape
    unused = np.asarray(unused, bool)
    code = classify(S, unused, block)
    good = code == 0
    R = S.copy(order="K")                      # keeps the memory layout of S: a frame's sensor columns are contiguous, and the
                                               # medians and the drawing that follow work column by column (2x faster than C order)
    base = {}

    def base_of(k):                            # median of the working part of a sensor, worked out only when a repair needs it
        if k not in base:
            rows = np.repeat(good[k], block)[:n]
            base[k] = fast_nanmedian(S[rows, k]) if rows.any() else np.nan
        return base[k]

    events = []
    for b in range(code.shape[1]):
        sl = slice(b * block, min(n, (b + 1) * block))
        for k in range(ns):
            if code[k, b] == 0:
                continue
            src = next((j for j in ring_neighbours(k, ns, closed) if good[j, b]), None)
            if src is None:
                continue
            v = S[sl, src]
            if code[k, b] != 6:
                bk, bs = base_of(k), base_of(src)
                if not np.isnan(bk) and not np.isnan(bs):
                    v = v - bs + bk
            R[sl, k] = v
            events.append((k, b, src, REASON.get(int(code[k, b]), "?")))
    return R, code, events


def amplify(S, gain=4.0, window=2000):
    """baseline + gain x (value - moving average of the previous `window` samples)."""
    S = np.asarray(S, float)
    out = np.empty_like(S)
    for k in range(S.shape[1]):
        x = S[:, k]
        m = np.isnan(x)
        xf = np.where(m, 0.0, x)
        cs = np.concatenate(([0.0], np.cumsum(xf)))
        cn = np.concatenate(([0], np.cumsum(~m)))
        i = np.arange(len(x))
        lo = np.maximum(0, i - window)
        with np.errstate(all="ignore"):
            avg = (cs[i] - cs[lo]) / np.maximum(1, cn[i] - cn[lo])
        avg[cn[i] - cn[lo] == 0] = x[cn[i] - cn[lo] == 0]
        with np.errstate(all="ignore"):
            base = np.nanmedian(x) if (~m).any() else 0.0
        out[:, k] = base + gain * (x - avg)
    return out


def anomalies(S, nstd=3.0, window=2000):
    """Boolean mask of samples deviating more than nstd x RMS std from their moving average."""
    S = np.asarray(S, float)
    mask = np.zeros(S.shape, bool)
    for k in range(S.shape[1]):
        x = S[:, k]
        if np.isnan(x).all():
            continue
        xf = np.where(np.isnan(x), np.nanmean(x), x)
        ker = np.ones(min(window, len(xf))) / min(window, len(xf))
        avg = np.convolve(xf, ker, mode="same")
        dev = xf - avg
        sd = np.sqrt(np.mean(dev ** 2))
        if sd > 0:
            mask[:, k] = np.abs(dev) > nstd * sd
    return mask
