"""Suggestions for the user to confirm: bends (from IMU) and girth welds (from sensors).

Nothing is ever marked automatically; the viewer shows suggestions and the user
presses Accept or Reject.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class Candidate:
    kind: str           # BEND / GIRTH_WELD
    start: int          # COUNTER
    end: int
    score: float        # 0..100
    info: str = ""
    at: int = None      # COUNTER of the place itself when that is not the middle of start..end (the steepest part of a turn)

    @property
    def mid(self):
        return int(self.at) if self.at is not None else (self.start + self.end) // 2


def _unwrap_deg(a):
    a = np.asarray(a, float)
    ok = ~np.isnan(a)
    out = a.copy()
    if ok.sum() > 1:
        out[ok] = np.degrees(np.unwrap(np.radians(a[ok])))
    return out


def _smooth(x, w):
    w = max(1, int(w))
    xf = np.where(np.isnan(x), np.nanmean(x) if (~np.isnan(x)).any() else 0.0, x)
    return np.convolve(xf, np.ones(w) / w, mode="same")


def turn_rate(counter, yaw, pitch, lag=1500, smooth=500):
    """Combined yaw + pitch rate in degrees per `lag` samples (about 1 s)."""
    y = _smooth(_unwrap_deg(yaw), smooth)
    p = _smooth(np.asarray(pitch, float), smooth)
    n = len(y)
    lag = max(1, min(lag, n - 1)) if n > 1 else 1
    dy = np.zeros(n)
    dp = np.zeros(n)
    if n > lag:
        dy[lag:] = y[lag:] - y[:-lag]
        dp[lag:] = p[lag:] - p[:-lag]
    return np.hypot(dy, dp), dy, dp


def bend_candidates(counter, yaw, pitch, k=5.0, lag=1500, smooth=500, min_len=300, min_deg=1.5, robust=True):
    """Runs where the turn rate is above the usual level of the data log by k x its scatter (and at least min_deg).

    The usual level and scatter are the median and the median absolute deviation (robust=True): the bends themselves and the
    long stretches where the tool stands must not raise the threshold, as they do with mean + k x std.  On the 26 in run, per
    data log, mean + 3 x std found 3 of the 9 IMU bends, this finds 7 of them with about 0.3 suggestions per log."""
    counter = np.asarray(counter)
    if len(counter) < 10:
        return []
    rate, dy, dp = turn_rate(counter, yaw, pitch, lag, smooth)
    if robust:
        med = float(np.median(rate))
        thr = max(min_deg, med + k * 1.4826 * float(np.median(np.abs(rate - med))))
    else:
        thr = max(min_deg, float(np.mean(rate) + k * np.std(rate)))
    hot = rate > thr
    out = []
    d = np.diff(np.concatenate(([0], hot.astype(np.int8), [0])))
    for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
        if b - a < min_len:
            continue
        a0 = max(0, a - lag)
        seg = slice(a0, b)
        peak = float(rate[seg].max())
        plane = "HORIZONTAL" if abs(dy[a:b]).max() >= abs(dp[a:b]).max() else "VERTICAL"
        score = min(100.0, 50.0 + 50.0 * (peak - thr) / max(thr, 1e-9))
        out.append(Candidate("BEND", int(counter[a0]), int(counter[b - 1]), round(score, 1),
                             f"{plane}, peak {peak:.1f} deg/s, threshold {thr:.1f}"))
    return out


def _movavg(x, w):
    """Centred moving average of every column (w rows; the ends are padded with the nearest value).

    The sums are the running sums of the column minus the running sum w rows earlier, divided by w - the same numbers as with a
    zero row put in front of the data, but written straight into the result instead of through three copies of the data."""
    n, a = x.shape
    if n < w:                                                  # less data than one window: the plain way
        c = np.cumsum(np.vstack([np.zeros((1, a)), x]), axis=0)
        out = (c[w:] - c[:-w]) / w
        return np.vstack([np.repeat(out[:1], w // 2, 0), out, np.repeat(out[-1:], n - out.shape[0] - w // 2, 0)])
    cs = np.cumsum(x, axis=0)
    pad = w // 2
    m = n - w + 1                                              # rows that have a whole window
    res = np.empty((n, a))
    res[pad] = cs[w - 1]
    np.subtract(cs[w:], cs[:-w], out=res[pad + 1:pad + m])
    res[pad:pad + m] /= w
    res[:pad] = res[pad]
    res[pad + m:] = res[pad + m - 1]
    return res


def weld_scan(S, rate=1500.0, move_range=100.0):
    """How strongly all the arms kick together at every row, while the tool moves.

    Every arm is high-passed (its level minus its own 0.2 s average) and divided by its own usual scatter.  The median of
    that over the arms is the strength: a girth weld moves nearly every arm at once, a dent or a bad arm moves a few.  It
    is divided by the level of the quiet running of the same data log, so 1 = ordinary running and a weld is 5 to 30.
    Returns (ratio per row, moving per row, z per arm and row).  Rows where the arms do not move (the tool stands) are
    never counted."""
    S = np.asarray(S, float)
    if np.isnan(S).any():                                              # a missing value takes the median of its arm
        S = np.where(np.isnan(S), np.nanmedian(S, axis=0), S)
    N = len(S)
    blk = max(10, int(round(0.1 * rate)))
    nb = N // blk
    moving = np.zeros(N, bool)
    if nb:
        b = S[: nb * blk].reshape(nb, blk, -1)
        rng = np.median(b.max(1) - b.min(1), axis=1)                      # how far the arms move within 0.1 s
        moving[: nb * blk] = np.repeat(rng > move_range, blk)
        moving[nb * blk:] = moving[nb * blk - 1]
    win = int(round(0.2 * rate)) | 1
    hp = _movavg(S, win)
    np.subtract(S, hp, out=hp)                                         # the high-passed arms, in the array of the average
    if moving.sum() < 10:
        return np.zeros(N), moving, np.zeros_like(hp, dtype=np.float32)
    hm = hp[moving]
    mad = np.median(np.abs(hm - np.median(hm, 0)), 0) * 1.4826
    del hm
    mad[mad < 1e-6] = 1e-6
    np.abs(hp, out=hp)
    hp /= mad
    z = hp.astype(np.float32)
    del hp
    k = max(3, int(round(0.01 * rate)))
    score = np.convolve(np.median(z, axis=1), np.ones(k) / k, mode="same")
    bg = float(np.median(score[moving]))
    return score / max(bg, 1e-9), moving, z


PIPE_M = 12.0               # m: a normal pipe; 97 % of the pipes of the 26 in run are 11 to 12.5 m
CLOSE_M = 8.0               # m: two bumps closer than this are not two welds (only 3 % of pipes are under 9 m)
STILL_M = 2.0               # m: the odometer advances less than this within 30 s either side of a bump: the tool stands
GAP_M = 17.0                # m: a gap this long between two welds probably has a weld in it that was not seen
LOW_SCORE = 30.0            # score of a bump that is probably not a weld (hidden by default in the suggestions list)


BEND_SCORE = {"bend": 85.0, "possible bend": 55.0, "gentle turn": 30.0, "after a long stop": 25.0}
PLANE_WORDS = {"yaw": "sideways", "pitch": "up or down"}


def bend_candidates_from_events(events, counter_at, rate=1500.0, max_span_s=30.0):
    """Suggestions from the turns found along the odometer (model.events.Bend): a bend, a possible bend, a gentle turn, or a
    turn right after a long stop.  Jolts (the heading comes back) and the launch are not suggested.
    `counter_at(metres)` gives the COUNTER at a distance; the suggestion spans the turn (at least 4 m) but never more than
    `max_span_s` seconds around its steepest part (the tool may have stood still inside those metres)."""
    out = []
    reach = int(max_span_s * rate / 2)
    for e in events:
        if e.verdict not in BEND_SCORE:
            continue
        half = max(2.0, 0.5 * float(e.width))
        a = max(int(counter_at(e.metres - half)), int(e.counter) - reach)
        b = min(int(counter_at(e.metres + half)), int(e.counter) + reach)
        score = min(100.0, BEND_SCORE[e.verdict] + min(15.0, abs(e.angle) / 2.0))
        stop = f", right after a {e.stop_s / 60:.0f} min stop" if e.stop_s >= 60 else ""
        out.append(Candidate("BEND", min(a, b), max(a, b), round(score, 1),
                             f"IMU along the odometer: {e.verdict}, {abs(e.angle):.0f} deg {PLANE_WORDS.get(e.plane, e.plane)} "
                             f"at {e.metres:,.1f} m{stop}", at=int(e.counter)))
    return out


def weld_candidates(counter, S, metres=None, rate=1500.0, ratio_min=4.5, merge_s=1.0, move_range=100.0, arm_z=3.0,
                    fill_ratio=3.0):
    """Girth welds: the places where nearly every working arm kicks at the same moment while the tool moves.

    `S` holds the working arms only (rows x arms).  The strongest peak of every stretch where weld_scan()'s strength stays at
    `ratio_min` or more is a weld; two peaks closer than `merge_s` seconds are one weld (a weld often shows twice about
    0.4 s apart), the stronger stays.  The score is 10 x the strength (100 = ten times the quiet level); HIGH from 10.

    With `metres` (the distance of every row, e.g. the odometer) the spacing is checked as well:
      - a bump less than CLOSE_M from a stronger one is kept but scored LOW_SCORE ("probably not a separate weld");
      - a bump while the odometer shows the tool standing still (less than STILL_M in the 60 s around it) is scored LOW_SCORE
        too: a knock or the tool shifting after a long stop, not a weld;
      - in a gap of GAP_M or more between two welds, the strongest peak (at least `fill_ratio`) near the places where the
        missing pipes would end is added: a normal weld when it is as strong as `ratio_min`, otherwise scored LOW_SCORE."""
    counter = np.asarray(counter)
    S = np.asarray(S, float)
    if S.ndim != 2 or S.shape[1] < 3 or len(S) < int(2 * rate):
        return []
    ratio, moving, z = weld_scan(S, rate, move_range)
    hot = (ratio >= ratio_min) & moving
    d = np.diff(np.concatenate(([0], hot.astype(np.int8), [0])))
    peaks = [a + int(np.argmax(ratio[a:b])) for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1))]
    merge = int(round(merge_s * rate))
    kept = []
    for j in peaks:
        if kept and j - kept[-1] < merge:
            if ratio[j] > ratio[kept[-1]]:
                kept[-1] = j
            continue
        kept.append(j)
    note = {}
    if metres is not None and len(kept) >= 2:
        m = np.maximum.accumulate(np.nan_to_num(np.asarray(metres, float), nan=0.0))
        for j, why in _fill_gaps(kept, ratio, moving, m, merge, fill_ratio):
            kept.append(j)
            note[j] = why
        kept.sort()
    n_arms = S.shape[1]
    score = {j: min(100.0, 10.0 * float(ratio[j])) for j in kept}
    low = set()
    for j in note:                                                      # a fill weaker than a normal weld is only a hint
        if ratio[j] < ratio_min:
            score[j] = min(score[j], LOW_SCORE)
            low.add(j)
    if metres is not None and len(kept) >= 1:
        m = np.maximum.accumulate(np.nan_to_num(np.asarray(metres, float), nan=0.0))
        for j, why in _standing(kept, m, rate) + (_close_pairs(kept, score, m) if len(kept) >= 2 else []):
            if j in note:
                continue
            score[j] = min(score[j], LOW_SCORE)
            note[j] = why
            low.add(j)
    out = []
    pad = int(round(0.017 * rate))
    for j in kept:
        arms = int((z[max(0, j - pad):j + pad + 1].max(axis=0) >= arm_z).sum())
        r = float(ratio[j])
        label = "LOW" if j in low else ("HIGH" if r >= 10 else "MEDIUM")
        info = f"auto weld {label}: {arms}/{n_arms} live arms, strength {r:.1f}" + (f"; {note[j]}" if j in note else "")
        out.append(Candidate("GIRTH_WELD", int(counter[j]), int(counter[j]), round(score[j], 1), info))
    return out


def _fill_gaps(kept, ratio, moving, m, merge, fill_ratio):
    """[(row, note)] for the peaks that probably are welds missing inside long gaps between the kept ones."""
    add = []
    for a, b in zip(kept[:-1], kept[1:]):
        g = float(m[b] - m[a])
        if g < GAP_M:
            continue
        k = max(2, int(round(g / PIPE_M)))
        for q in range(1, k):
            e = float(m[a]) + g * q / k
            lo, hi = np.searchsorted(m, [e - 3.0, e + 3.0])
            lo, hi = max(lo, a + merge), min(hi, b - merge)
            if hi - lo < 10:
                continue
            seg = np.where(moving[lo:hi], ratio[lo:hi], 0.0)
            j = lo + int(np.argmax(seg))
            if ratio[j] < fill_ratio or abs(m[j] - m[a]) < 6.0 or abs(m[b] - m[j]) < 6.0:
                continue
            add.append((j, f"fills a {g:.0f} m gap between two welds (expected a weld about every {g / k:.0f} m)"))
    return add


def _standing(kept, m, rate):
    """[(row, note)] for the bumps where the odometer shows the tool standing still (30 s either side)."""
    out, w = [], int(round(30.0 * rate))
    for j in kept:
        if m[min(len(m) - 1, j + w)] - m[max(0, j - w)] < STILL_M:
            out.append((j, "the odometer shows the tool standing still here: more likely a knock than a weld"))
    return out


def _close_pairs(kept, score, m):
    """[(row, note)] for the weaker bump of every pair closer than CLOSE_M (the strongest of a chain stays)."""
    out, solid = [], []
    for j in sorted(kept, key=lambda j: -score[j]):
        near = [q for q in solid if abs(m[j] - m[q]) < CLOSE_M]
        if near:
            q = min(near, key=lambda q: abs(m[j] - m[q]))
            out.append((j, f"only {abs(m[j] - m[q]):.1f} m from a stronger bump: probably not a separate weld"))
        else:
            solid.append(j)
    return out


def clock_position(sensor_index, n_sensors, roll_deg, launcher_roll_deg=0.0, top_index=0, reversed_roll=False):
    """Clock position (hh:mm) of a sensor: top sensor at the launcher = 12:00."""
    ang = (sensor_index - top_index) * 360.0 / n_sensors
    dr = (roll_deg - launcher_roll_deg) * (-1 if reversed_roll else 1)
    ang = (ang + dr) % 360.0
    minutes = int(round(ang / 360.0 * 720)) % 720
    h, m = divmod(minutes, 60)
    return f"{12 if h == 0 else h}:{m:02d}"
