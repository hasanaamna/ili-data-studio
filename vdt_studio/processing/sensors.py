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


BIG = 2_000_000                # elements: from here the column medians are taken a few columns at a time


def fast_nanmedian(a, axis=None):
    """np.nanmedian, but uses np.median (much faster, same result) when there are no NaNs.

    The median of every column of a big frame (the whole run view: 350,000 rows x 48 sensors) is taken a few columns at a time:
    numpy sorts a copy of what it is given, and a copy of the whole frame is 133 MB.  Each column gets the same number as
    before."""
    a = np.asarray(a, float)
    if axis == 0 and a.ndim == 2 and a.size > BIG and a.shape[1] > 6:
        out = np.empty(a.shape[1])
        for j in range(0, a.shape[1], 6):
            out[j:j + 6] = fast_nanmedian(a[:, j:j + 6], axis=0)
        return out
    nan = np.isnan(a)
    if not nan.any():
        return np.median(a, axis=axis)
    if a.ndim == 2 and axis == 0:                              # a sensor without any value is NaN, without numpy's warning
        out = np.full(a.shape[1], np.nan)
        ok = ~nan.all(axis=0)
        if ok.any():
            out[ok] = np.nanmedian(a[:, ok], axis=0)
        return out
    if nan.all():
        return np.nan if axis is None or a.ndim == 1 else np.full(np.delete(a.shape, axis), np.nan)
    return np.nanmedian(a, axis=axis)


def classify(S, unused, block=BLOCK, gmin=None, gmax=None):
    """Health code per sensor and block (sensors x blocks)."""
    n, ns = S.shape
    nb = max(1, (n + block - 1) // block)
    with np.errstate(all="ignore"):                            # fmin/fmax skip NaN like nanmin/nanmax, without their warning
        gmin = np.fmin.reduce(S, axis=None) if gmin is None else gmin
        gmax = np.fmax.reduce(S, axis=None) if gmax is None else gmax
    code = np.zeros((ns, nb), np.uint8)
    for b in range(nb):
        blk = S[b * block:(b + 1) * block]
        cnt = np.sum(~np.isnan(blk), axis=0)
        with np.errstate(all="ignore"):
            lo = np.fmin.reduce(blk, axis=0)
            hi = np.fmax.reduce(blk, axis=0)
            mean = np.nansum(blk, axis=0) / cnt                # a block without a value: NaN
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


def repair(S, unused, closed=True, block=BLOCK, inplace=False):
    """Return (repaired copy, code matrix, list of (sensor, block, source, reason)).

    inplace=True repairs S itself and returns it (no second copy of the frame: 133 MB less for the whole run view); only for an
    array nobody else holds.  The numbers are the same: a repair is written into a sensor and block that is not working, and
    only working sensors are read from."""
    S = np.asarray(S, float)
    n, ns = S.shape
    unused = np.asarray(unused, bool)
    code = classify(S, unused, block)
    good = code == 0
    R = S if inplace else S.copy(order="K")    # keeps the memory layout of S: a frame's sensor columns are contiguous, and the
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
