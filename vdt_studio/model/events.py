"""Events along the pipe, found on the whole run by odometer distance instead of log by log.

Everything here works on plain numpy arrays, so it can be tested without a run.

Heading comes from the orientation sensor: YAW is the sideways heading, PITCH the up / down heading.  ROLL is how the
tool turns about its own axis; it says nothing about the direction of the pipe, so no bend is taken from it.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

GRID = 0.25                 # m: the heading is looked at on a regular distance grid
WINDOWS = (4, 8, 12, 24)    # m: the heading before and after a point is compared over these lengths
MIN_ANGLE = 3.0             # deg: a smaller change is noise (the sensor's noise is about 0.7 deg) and is not listed
POSSIBLE_ANGLE = 4.0        # deg: from here a turn is a possible bend ...
BEND_ANGLE = 6.0            # deg: ... from here a bend.  Pipe book bends are 5 to 11 deg and the angle is only known to about
                            #      +-1 deg, so a turn between 4 and 6 deg stays "possible" instead of flipping with the window.
ZIGZAG_M = 25.0             # m: two turns of opposite sign this close that cancel are a jolt, not two bends
LASTING_M = (40.0, 70.0)    # m: a bend keeps the heading mostly turned this far after it (a jolt comes back)
LONG_STOP_S = 120.0         # s: a turn right after an unbroken stop this long is not counted as a bend (restart)
START_M = 10.0              # m: the first metres of a run are the launch, not the line


@dataclass
class Stop:
    metres: float           # where the tool stood still
    counter: int            # COUNTER where it stopped
    counter_end: int        # COUNTER where it moved on
    log: int                # data log where it stopped
    seconds: float          # first pause to last pause, short moves between the pieces included
    longest: float          # longest unbroken piece (s)
    pieces: int


@dataclass
class Bend:
    metres: float           # odometer metres of the steepest part of the turn
    counter: int
    log: int
    plane: str              # "yaw" (sideways) or "pitch" (up / down)
    angle: float            # degrees: heading after the turn minus before it, over the window (4 to 24 m) where it is largest
    swing: float            # degrees: the biggest excursion from the old heading within 10 m
    width: float            # metres: the shortest window (4, 8, 12 or 24) that already shows 80 % of the turn
    lasting: bool           # the heading is still mostly turned 40 to 70 m on
    stop_s: float           # longest unbroken stop that ended within 20 m before it (0 = none)
    verdict: str            # bend / possible bend / gentle turn / jolt / after a long stop / run start
    note: str = ""


def unwrap_deg(a):
    """An angle series in degrees without the jumps at +-180."""
    return np.degrees(np.unwrap(np.radians(np.asarray(a, float))))


def moving_mask(metres):
    """True where the odometer advanced since the block before (the distance is strictly increasing on these blocks)."""
    m = np.asarray(metres, float)
    mv = np.zeros(len(m), bool)
    mv[1:] = np.diff(m) > 1e-9
    return mv


# ------------------------------------------------------------------------------------------------ standstills
def standstills(t, metres, counter, log, min_s=30.0, pause_s=10.0, merge_m=3.0):
    """Stretches where the tool stood still: pauses of `pause_s` or more between moving blocks, pieces less than
    `merge_m` apart joined, kept when the whole stretch lasts `min_s` or more."""
    t, metres, counter, log = (np.asarray(x) for x in (t, metres, counter, log))
    idx = np.flatnonzero(moving_mask(metres))
    if len(idx) < 2:
        return []
    gap = t[idx[1:]] - t[idx[:-1]]
    pieces = [(i, i + 1, float(g)) for i, g in enumerate(gap) if g >= pause_s]      # positions in idx
    groups, cur = [], []
    for p in pieces:
        if cur and metres[idx[p[0]]] - metres[idx[cur[-1][1]]] >= merge_m:
            groups.append(cur)
            cur = []
        cur.append(p)
    if cur:
        groups.append(cur)
    out = []
    for g in groups:
        a, b = idx[g[0][0]], idx[g[-1][1]]
        secs = float(t[b] - t[idx[g[0][0]]])
        if secs < min_s:
            continue
        out.append(Stop(float(metres[a]), int(counter[a]), int(counter[b]), int(log[a]), secs, max(p[2] for p in g), len(g)))
    return out


# ------------------------------------------------------------------------------------------------ bends
def _med_filter(a, w=9):
    pad = w // 2
    return np.median(sliding_window_view(np.pad(a, pad, mode="edge"), w), axis=1)


def _plateau_step(a, L, gap=1.0):
    """Mean of the L metres after minus the mean of the L metres before each grid point, leaving `gap` m out each side."""
    k, kg = int(L / GRID), int(gap / GRID)
    n = len(a)
    c = np.concatenate([[0.0], np.cumsum(a)])
    out = np.full(n, np.nan)
    i = np.arange(k + kg, n - k - kg)
    out[i] = (c[i + kg + k] - c[i + kg]) / k - (c[i - kg] - c[i - kg - k]) / k
    return out


def heading_grid(sm, values):
    """Heading on the regular metre grid: (grid metres, values), from the moving blocks (strictly increasing metres)."""
    s = np.arange(sm[0], sm[-1], GRID)
    return s, np.interp(s, sm, values)


def heading_change(sm, values, window=12.0):
    """Change of heading between `window`/2 m before and after every grid point (nan at the ends): (grid metres, change)."""
    s, a = heading_grid(sm, values)
    k = int(round(window / 2 / GRID))
    d = np.full(len(s), np.nan)
    if len(s) > 2 * k:
        d[k:len(s) - k] = a[2 * k:] - a[:len(s) - 2 * k]
    return s, d


def find_bends(sm, yaw, pitch, counter, log, stops=(), min_angle=MIN_ANGLE):
    """Turns of the heading along the odometer, sideways (yaw) and up / down (pitch).

    sm       strictly increasing odometer metres of the moving blocks      yaw, pitch   heading there (deg, yaw unwrapped)
    counter, log   COUNTER and data log of those blocks      stops   standstills (see standstills())
    """
    sm = np.asarray(sm, float)
    if len(sm) < 10 or sm[-1] - sm[0] < 3 * max(WINDOWS):
        return []
    counter, log = np.asarray(counter), np.asarray(log)
    ang = {}
    for plane, v in (("yaw", yaw), ("pitch", pitch)):
        _, a = heading_grid(sm, np.asarray(v, float))
        ang[plane] = _med_filter(a)
    s = np.arange(sm[0], sm[-1], GRID)
    cand = []
    for plane in ("yaw", "pitch"):
        for L in WINDOWS:
            st = _plateau_step(ang[plane], L)
            a = np.abs(np.nan_to_num(st))
            idx = np.flatnonzero(a >= min_angle)
            if not len(idx):
                continue
            for gr in np.split(idx, np.flatnonzero(np.diff(idx) * GRID > 6.0) + 1):
                j = gr[np.argmax(a[gr])]
                cand.append((plane, int(j), float(st[j])))
    cand.sort(key=lambda c: (c[0], c[1]))
    merged = []
    for c in cand:
        if merged and merged[-1][0] == c[0] and abs(merged[-1][1] - c[1]) * GRID <= 15:
            if abs(c[2]) > abs(merged[-1][2]):
                merged[-1] = c
        else:
            merged.append(c)

    # pass 1: where is the steepest point of each turn, and what does each window say there
    raw, k = [], int(0.75 / GRID)
    for plane, j, _peak in merged:
        a = ang[plane]
        lo, hi = max(k, j - int(12 / GRID)), min(len(a) - k - 1, j + int(12 / GRID))
        if hi <= lo:
            continue
        jj = lo + int(np.argmax(np.abs(a[lo + k:hi + k] - a[lo - k:hi - k])))     # steepest 1.5 m within 12 m
        kk = int(2.5 / GRID)
        vals = {}
        for L in WINDOWS:             # median heading over the L m after minus over the L m before; a gap is left out each side
            n, g = int(L / GRID), (int(L / 2 / GRID) if L >= 24 else kk)       # (half the window for the widest, 2.5 m else)
            b0, a1 = a[max(0, jj - g - n):max(1, jj - g)], a[jj + g:jj + g + n]
            if len(b0) >= n // 2 and len(a1) >= n // 2:
                vals[L] = float(np.median(a1) - np.median(b0))
        if vals:
            raw.append({"plane": plane, "jj": jj, "s0": float(s[jj]), "vals": vals})

    # pass 2: the angle is the largest step over the windows; a window that reaches a much bigger turn nearby is left out
    out = []
    for r in raw:
        plane, jj, s0, vals = r["plane"], r["jj"], r["s0"], r["vals"]
        a = ang[plane]
        short = {L: v for L, v in vals.items() if L <= 12} or vals
        own = max(abs(v) for v in short.values())
        near_big = any(o is not r and o["plane"] == plane and abs(o["s0"] - s0) <= 40.0
                       and max(abs(v) for v in o["vals"].values()) > 2.0 * own for o in raw)
        use = short if near_big else vals
        tot = max(use.values(), key=abs)
        width = float(min(L for L, v in use.items() if abs(v) >= 0.8 * abs(tot)))
        w, kk = int(12 / GRID), int(2.5 / GRID)
        before = float(np.median(a[max(0, jj - w - kk):max(1, jj - kk)]))
        ex = a[max(0, jj - int(10 / GRID)):jj + int(10 / GRID)]
        swing = float(np.max(np.abs(ex - before)))
        far = a[jj + int(LASTING_M[0] / GRID):jj + int(LASTING_M[1] / GRID)]
        lasting = True if len(far) < int(10 / GRID) else abs(float(np.median(far)) - before) >= 0.5 * abs(tot)
        spike = abs(tot) < 0.5 * swing
        stop_s = max([p.longest for p in stops if s0 - 20.0 <= p.metres <= s0 + 3.0] or [0.0])
        if s0 - sm[0] < START_M:
            verdict, note = "run start", "the launch: the heading settles while the tool starts"
        elif abs(tot) < min_angle:
            continue
        elif stop_s >= LONG_STOP_S:
            verdict, note = "after a long stop", f"it follows an unbroken stop of {stop_s / 60:.1f} min: a stuck tool shooting " \
                                                  "through a bend, or a sensor restarting"
        elif spike or not lasting:
            verdict, note = "jolt", "the heading turns and then comes back: a jolt, not a bend"
        elif abs(tot) >= BEND_ANGLE:
            verdict, note = "bend", f"{abs(tot):.1f} deg, mostly within {width:.0f} m, and it stays"
        elif abs(tot) >= POSSIBLE_ANGLE:
            verdict, note = "possible bend", f"{abs(tot):.1f} deg: too near the limit of what the sensor can tell from noise"
        else:
            verdict, note = "gentle turn", f"{abs(tot):.1f} deg"
        b = int(np.argmin(np.abs(sm - s0)))
        out.append(Bend(s0, int(counter[b]), int(log[b]), plane, float(tot), swing, float(width), bool(lasting),
                        float(stop_s), verdict, note))
    out.sort(key=lambda e: (e.metres, e.plane))
    dedup = []
    for e in out:
        if not any(abs(e.metres - d.metres) < 0.3 and e.plane == d.plane for d in dedup):
            dedup.append(e)
    for plane in ("yaw", "pitch"):                      # a turn and the turn back close behind it: a zigzag, a jolt
        pl = [e for e in dedup if e.plane == plane and e.verdict in ("bend", "possible bend", "gentle turn", "jolt")]
        for x, y in zip(pl, pl[1:]):
            if y.metres - x.metres <= ZIGZAG_M and x.angle * y.angle < 0 and abs(x.angle + y.angle) <= 0.5 * max(abs(x.angle), abs(y.angle)):
                for e in (x, y):
                    e.verdict, e.note = "jolt", "the heading turns and then turns back within 25 m: a jolt, not a bend"
    return dedup


# ------------------------------------------------------------------------------------------------ welds
def joint_class(gap):
    """How a distance (m) to the previous weld mark compares with a pipe length of about 12 m."""
    if gap is None or gap != gap:
        return "first"
    if gap < 8.0:
        return "close"          # nearer than any pipe joint: a false bump or a double hit
    if gap < 10.0:
        return "short"
    if gap <= 14.0:
        return "pipe"
    if gap <= 18.0:
        return "long"
    return "gap"                # 18 m or more: at least one joint was probably missed


def weld_gaps(metres):
    """Distance to the previous mark for each mark (nan for the first), marks in the order of the run."""
    m = np.asarray(metres, float)
    return np.concatenate([[np.nan], np.diff(m)]) if len(m) else m


# ------------------------------------------------------------------------------------------------ pipe book
def match_pipebook(bends, expected, max_m=40.0):
    """Pair each expected bend (odometer metres) with the nearest found bend within `max_m`.

    Returns [(expected index, found index or None, distance m or None)]."""
    out = []
    for i, e in enumerate(expected):
        best, bd = None, None
        for j, b in enumerate(bends):
            d = b - e
            if bd is None or abs(d) < abs(bd):
                best, bd = j, d
        out.append((i, best, bd) if best is not None and abs(bd) <= max_m else (i, None, None))
    return out


def fit_scale(expected_pb_m, found_m, lo=0.90, hi=1.05, cap=40.0, within=15.0):
    """The odometer scale (odometer metres per pipe book metre) that brings the pipe book bends closest to the turns found.

    Tries every scale from `lo` to `hi` in steps of 0.001 and keeps the one with the smallest mean distance from each pipe
    book bend to the nearest found turn (distances over `cap` m count as `cap`).  Returns (scale, mean distance, how many
    of the pipe book bends are then within `within` m of a found turn, how many pipe book bends lie inside the run), or
    None when there is nothing to fit.  The pipe book bends are few, so this is a plausibility check, not a calibration.
    """
    exp = np.asarray(expected_pb_m, float)
    found = np.asarray(found_m, float)
    if not len(exp) or not len(found):
        return None
    end = float(found.max()) + 60.0
    best = None
    for sc in np.arange(lo, hi + 1e-9, 0.001):
        pos = exp * sc
        pos = pos[(pos > 0) & (pos < end)]
        if not len(pos):
            continue
        d = np.array([np.min(np.abs(found - p)) for p in pos])
        score = float(np.minimum(d, cap).sum() / len(pos))
        if best is None or score < best[1] - 1e-9:
            best = (round(float(sc), 3), score, int((d <= within).sum()), len(pos))
    return best
