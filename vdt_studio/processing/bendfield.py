"""How every working sensor stands against its own surroundings, along the pipe (no Qt, no files).

The overview rows of the whole run are put into bins of 1 m of pipe (the median of each sensor in each bin).  For every
bin a sensor is compared with itself: its level over INSIDE metres around the bin against its level in two bands further
away (REF metres before and after).  A level that stays up for some metres and is not seen further away is not a weld bead
(a spike of a few samples) and not the slow drift of the whole run.  The difference is the deviation, in counts; the usual
scatter of the sensor ("noise") is kept next to it.

A sensor counts as pressed closed (or open outwards) when its deviation is larger than Z x its noise.  A sensor that sits on
its low end stop all the time can only report closing and is not counted either way.  Which direction of the counts is
"closed" is a setting (at the girth welds the counts go up on every sensor, so up = closed is the default).

The sensors also "lean": a smooth fit around the ring (the first harmonic) of the deviations in units of noise.  Its size says
how much of the ring moves together to one side, its direction where the arms are pressed in the most.  Ranked against all the
bins of the run it says how unusual the picture is.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

STEP = 1.0                  # metres of pipe per bin (the tool can run at 9 m/s: a finer bin holds fewer than 3 overview rows)
INSIDE = 4.0                # metres each side of the pointer that are compared ...
REF = (20.0, 60.0)          # ... with the bands from 20 m to 60 m before and after it
Z = 1.5                     # a deviation must be larger than this many times the sensor's usual scatter (see the note below)
MIN_NOISE = 5.0             # counts: the scatter of a perfectly steady sensor is taken as this
RAIL = 1700.0               # a sensor whose level is below this and that does not scatter sits on its end stop
STILL_SPEED = 0.03          # m/s: slower than this over a bin and the tool was standing still there
MIN_ROWS = 3                # overview rows a bin needs to have a level
MIN_SIDE = 4                # about half and half: at least this many sensors on each side ...
SHARE = 0.4                 # ... and each side at least this share of the sensors that moved
# Z and MIN_SIDE were tuned on the 26 in run against the 9 bends of its IMU and 3000 ordinary 12 m stretches of pipe: at Z = 1.0
# and 5 sensors a side, 13 % of ordinary stretches showed a split and a fifth of all sensors were coloured on ordinary pipe;
# at Z = 1.5 and 4 a side the same 2 bends show it, 2 % of ordinary stretches do and 6 % of the sensors are coloured.
MIN_LIVE = 10               # fewer working sensors than this: no lean

CLOSED, OPEN, QUIET, STOP, NODATA = 1, -1, 0, 2, 3      # NODATA: nothing to compare here (the tool stood still, or no rows)


def bin_medians(X, b, nb):
    """Median of every column of X over the rows of each bin (rows x sensors -> bins x sensors, float32, NaN for an empty bin).

    The same numbers as pd.DataFrame(X).groupby(b).median().reindex(range(nb)), which needs 216 MB of working space for the
    26 in run's overview (this needs 65 MB).  b must not decrease along the rows (distance only grows), so the rows of a bin
    follow one another."""
    X = np.asarray(X)
    starts = np.searchsorted(b, np.arange(nb), side="left")
    ends = np.searchsorted(b, np.arange(nb), side="right")
    M = np.full((nb, X.shape[1]), np.nan, np.float32)
    has_nan = bool(np.isnan(X).any())
    for i in range(nb):
        s, e = starts[i], ends[i]
        if e > s:
            v = X[s:e].astype(np.float64)
            if not has_nan:
                M[i] = np.median(v, axis=0)
                continue
            ok = ~np.isnan(v).all(axis=0)                                # a sensor without a value in the bin stays NaN
            if ok.any():
                M[i, ok] = np.nanmedian(v[:, ok], axis=0)
    return M


class BendField:
    def __init__(self, counter, metres, X, ring_idx, step_s, ring_n=48, inside=INSIDE, ref=REF, step=STEP):
        """counter, metres: COUNTER and odometer metres of every row; X: rows x sensors, raw counts; ring_idx: ring slot of
        every sensor (0..ring_n-1); step_s: seconds between two rows."""
        counter = np.asarray(counter, float)
        metres = np.asarray(metres, float)
        X = np.asarray(X, np.float32)
        ok = np.isfinite(metres)
        if ok.sum() < 10 or X.ndim != 2 or X.shape[0] != len(metres) or len(counter) != len(metres):
            raise ValueError("no distance for the sensor rows")
        idx = np.arange(len(metres))
        m = np.maximum.accumulate(np.interp(idx, idx[ok], metres[ok]))
        self.counter, self.row_metres = counter, m
        self.ring_idx = np.asarray(ring_idx, int)
        self.ring_n = int(ring_n)
        self.k = X.shape[1]
        self.inside, self.ref, self.step = float(inside), tuple(ref), float(step)
        nb = int(m[-1] / self.step) + 1
        self.nb = nb
        b = np.minimum((m / self.step).astype(np.int64), nb - 1)
        self.rows = np.bincount(b, minlength=nb)
        self.dwell = self.rows * float(step_s)                                           # seconds spent in the bin
        M = pd.DataFrame(bin_medians(X, b, nb))
        M = M.mask(pd.Series(self.rows < MIN_ROWS, index=M.index), axis=0)               # too few rows for a level
        wi = max(1, int(round(self.inside / self.step)))
        a0, a1 = int(round(self.ref[0] / self.step)), int(round(self.ref[1] / self.step))
        ln = max(4, a1 - a0)
        with np.errstate(all="ignore"):
            inside_med = M.rolling(2 * wi + 1, center=True, min_periods=max(3, wi)).median().to_numpy()
            left = M.rolling(ln, min_periods=max(8, ln // 4)).median().shift(a0).to_numpy()
            right = M.iloc[::-1].rolling(ln, min_periods=max(8, ln // 4)).median().shift(a0).iloc[::-1].to_numpy()
            both = np.stack([left, right])
            base = np.nansum(both, axis=0) / np.sum(~np.isnan(both), axis=0)       # = nanmean; NaN where neither side has a level
            dev = inside_med - base
            absdev = pd.DataFrame(np.abs(M.to_numpy() - base))
            noise = 1.4826 * absdev.rolling(2 * a1 + 1, center=True, min_periods=a1 // 2).median().to_numpy()
        self.dev = dev.astype(np.float32)
        self.noise = np.maximum(np.nan_to_num(noise, nan=MIN_NOISE), MIN_NOISE).astype(np.float32)
        self.rail = (base < RAIL) & (np.nan_to_num(noise, nan=0.0) < 60)
        self.has = np.isfinite(dev)
        self.live = self.has & ~self.rail
        self.still = self.dwell > self.step / STILL_SPEED
        self.valid = ~self.still & (self.live.sum(axis=1) >= MIN_LIVE)
        with np.errstate(all="ignore"):
            big = np.abs(dev[self.live])
            self.scale = max(100.0, float(np.nanpercentile(big, 95))) if big.size else 500.0   # counts for a full bar
        self._harmonic()
        self._cache = {}

    # ------------------------------------------------------------------------------------------ the lean of the ring
    def _harmonic(self):
        th = np.deg2rad((self.ring_idx + 0.5) * 360.0 / self.ring_n)
        Xb = np.stack([np.ones(self.k), np.sin(th), np.cos(th)], axis=1)                # fit: c + a sin(th) + b cos(th)
        z = np.clip(np.nan_to_num(self.dev.astype(float)) / self.noise, -6.0, 6.0)
        w = self.live.astype(float)
        A = np.einsum("nk,ki,kj->nij", w, Xb, Xb) + 1e-6 * np.eye(3)
        rhs = np.einsum("nk,nk,ki->ni", w, z, Xb)
        beta = np.linalg.solve(A, rhs[..., None])[..., 0]
        self.lean_vec = beta[:, 1:3]                                  # (x, y) on the ring: where the counts are highest
        self.lean = np.hypot(beta[:, 1], beta[:, 2])
        self.lean[self.live.sum(axis=1) < MIN_LIVE] = np.nan
        ref = np.sort(self.lean[self.valid & np.isfinite(self.lean)])
        self._lean_sorted = ref

    def lean_percent(self, i) -> float:
        """Share (0..100) of the run's bins whose sensors lean less than they do at bin i."""
        v = self.lean[int(np.clip(i, 0, self.nb - 1))]
        if not np.isfinite(v) or len(self._lean_sorted) == 0:
            return float("nan")
        return 100.0 * float(np.searchsorted(self._lean_sorted, v)) / len(self._lean_sorted)

    # ------------------------------------------------------------------------------------------ one place
    def bin_of(self, metres) -> int:
        return int(np.clip(float(metres) / self.step, 0, self.nb - 1))

    def metres_of_bin(self, i) -> float:
        return (int(i) + 0.5) * self.step

    def metres_at(self, counter) -> float:
        return float(np.interp(float(counter), self.counter, self.row_metres))

    def counter_at(self, metres) -> int:
        return int(round(float(np.interp(float(metres), self.row_metres, self.counter))))

    def states(self, i, up_is_closed=True, z=Z):
        """(deviation in counts, state, threshold) of every sensor at bin i; deviation positive = pressed closed."""
        i = int(np.clip(i, 0, self.nb - 1))
        dev = self.dev[i].astype(float)
        if not up_is_closed:
            dev = -dev
        thr = z * self.noise[i]
        st = np.zeros(self.k, int)
        st[dev > thr] = CLOSED
        st[dev < -thr] = OPEN
        st[self.rail[i]] = STOP
        st[~self.has[i]] = NODATA
        return np.nan_to_num(dev), st, thr

    def lean_vector(self, i, up_is_closed=True):
        v = self.lean_vec[int(np.clip(i, 0, self.nb - 1))]
        return (v if up_is_closed else -v)

    # ------------------------------------------------------------------------------------------ the whole run
    def counts(self, up_is_closed=True, z=Z):
        """(closed, open) sensor counts of every bin."""
        key = (bool(up_is_closed), float(z))
        if key not in self._cache:
            dev = self.dev if up_is_closed else -self.dev
            thr = z * self.noise
            self._cache[key] = (((dev > thr) & self.live).sum(axis=1), ((dev < -thr) & self.live).sum(axis=1))
        return self._cache[key]

    @staticmethod
    def is_half(nc, no, min_side=MIN_SIDE, share=SHARE):
        nc, no = np.asarray(nc), np.asarray(no)
        return (np.minimum(nc, no) >= min_side) & (np.minimum(nc, no) >= share * (nc + no))

    def half_share(self, up_is_closed=True, z=Z) -> float:
        """Share (0..100) of the run's pipe where the sensors split about half and half."""
        nc, no = self.counts(up_is_closed, z)
        n = int(self.valid.sum())
        return 100.0 * float((self.is_half(nc, no) & self.valid).sum()) / n if n else float("nan")

    def split_at(self, metres, up_is_closed=True, z=Z):
        """(closed, open) sensor counts at the bin of `metres`."""
        nc, no = self.counts(up_is_closed, z)
        i = self.bin_of(metres)
        return int(nc[i]), int(no[i])

    def best_near(self, metres, span=6.0, up_is_closed=True, z=Z):
        """The bin within `span` metres of `metres` where the sensors split closest to half and half:
        (metres, closed, open, is it half and half).  A bin that is half and half wins over one that only has more sensors
        moving."""
        nc, no = self.counts(up_is_closed, z)
        lo, hi = self.bin_of(metres - span), self.bin_of(metres + span) + 1
        c, o, ok = nc[lo:hi], no[lo:hi], self.valid[lo:hi]
        half = self.is_half(c, o) & ok
        score = np.where(ok, np.minimum(c, o) * 100 + c + o, -1) + np.where(half, 100000, 0)
        k = int(np.argmax(score))
        return self.metres_of_bin(lo + k), int(c[k]), int(o[k]), bool(half[k])

    def lean_places(self, n=15, min_gap=20.0, skip=()):
        """The places where the sensors lean the most: [(metres, lean percent)], strongest first.  `skip` is a list of
        (from metres, to metres) stretches that are left out."""
        s = np.where(self.valid & np.isfinite(self.lean), self.lean, -1.0)
        for a, b in skip:
            s[self.bin_of(a):self.bin_of(b) + 1] = -1.0
        out, taken = [], np.zeros(self.nb, bool)
        gap = int(min_gap / self.step)
        for i in np.argsort(-s):
            if s[i] <= 0 or len(out) >= n:
                break
            if taken[max(0, i - gap):i + gap + 1].any():
                continue
            taken[i] = True
            out.append((self.metres_of_bin(i), self.lean_percent(i)))
        return out
