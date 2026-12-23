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

    @property
    def mid(self):
        return (self.start + self.end) // 2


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


def bend_candidates(counter, yaw, pitch, k=3.0, lag=1500, smooth=500, min_len=300, min_deg=1.0):
    """Runs where the turn rate is above mean + k x std (and at least min_deg)."""
    counter = np.asarray(counter)
    if len(counter) < 10:
        return []
    rate, dy, dp = turn_rate(counter, yaw, pitch, lag, smooth)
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


def weld_candidates(counter, S, nstd=3.0, frac=0.25, window=8, min_gap=500):
    """Rows where at least `frac` of the sensors deflect together (girth weld signature)."""
    S = np.asarray(S, float)
    if S.size == 0 or len(S) < 50:
        return []
    with np.errstate(all="ignore"):
        d = np.abs(np.diff(S, axis=0))
        med = np.nanmedian(d, axis=0)
        sd = np.nanstd(d, axis=0)
        hit = d > (med + nstd * sd)
    hit = np.nan_to_num(hit, nan=0).astype(np.int8)
    # spread each hit over +-window samples, then count sensors
    ker = np.ones(2 * window + 1)
    spread = np.vstack([np.convolve(hit[:, k], ker, mode="same") > 0 for k in range(hit.shape[1])]).T
    cnt = spread.sum(axis=1)
    live = max(1, int(np.sum(~np.all(np.isnan(S), axis=0))))
    cov = cnt / live
    out, last = [], -10 ** 12
    idx = np.flatnonzero(cov >= frac)
    if not len(idx):
        return []
    groups = np.split(idx, np.flatnonzero(np.diff(idx) > window) + 1)
    for g in groups:
        j = g[np.argmax(cov[g])]
        c = int(counter[min(j + 1, len(counter) - 1)])
        if c - last < min_gap:
            continue
        last = c
        out.append(Candidate("GIRTH_WELD", c, c, round(float(min(100, 100 * cov[j])), 1),
                             f"{int(cnt[j])}/{live} sensors"))
    return out


def clock_position(sensor_index, n_sensors, roll_deg, launcher_roll_deg=0.0, top_index=0, reversed_roll=False):
    """Clock position (hh:mm) of a sensor: top sensor at the launcher = 12:00."""
    ang = (sensor_index - top_index) * 360.0 / n_sensors
    dr = (roll_deg - launcher_roll_deg) * (-1 if reversed_roll else 1)
    ang = (ang + dr) % 360.0
    minutes = int(round(ang / 360.0 * 720)) % 720
    h, m = divmod(minutes, 60)
    return f"{12 if h == 0 else h}:{m:02d}"
