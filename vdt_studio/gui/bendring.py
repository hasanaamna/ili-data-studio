"""A small 2D ring of the live sensors, drawn in the corner of the Data viewer and following the mouse.

Every working sensor is a short bar on a circle that stands for the pipe wall: a bar pointing inwards is an arm pressed
closed, a bar pointing outwards is an arm open outwards, measured against that sensor's own level over the surrounding
seconds.  In a bend about half of the arms should close and about half should open.  Which way the counts go is a setting
(default: counts up = pressed closed, because at your girth welds the counts go up on every sensor)."""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QFrame, QLabel, QVBoxLayout

CLOSED, OPEN, QUIET = "#d95f02", "#1b6ca8", "#9a9a9a"
RAIL = 1700.0          # a sensor whose usual level is below this sits on its end stop: it can only report closing
MIN_DEV = 250.0        # counts: smaller changes are never called closed or open


def classify(df, c, names, not_used, rate, step, up_is_closed=True):
    """Per-sensor deviation at COUNTER c: median of +-0.25 s against the median of +-10 s.  Returns (dev, state, noise)
    for the used sensors (dev in counts, positive = pressed closed); state 1 closed, -1 open, 0 quiet, 2 on the end stop."""
    cnt = df["COUNTER"].to_numpy()
    i = int(np.clip(np.searchsorted(cnt, c), 0, len(cnt) - 1))
    per_s = rate / max(1, step)
    a, b = max(0, i - int(0.25 * per_s) - 1), min(len(cnt), i + int(0.25 * per_s) + 2)
    A, B = max(0, i - int(10 * per_s)), min(len(cnt), i + int(10 * per_s) + 1)
    sk = max(1, (B - A) // 2000)
    used = [k for k, n in enumerate(names) if n not in not_used]
    cols = [names[k] for k in used]
    loc = df[cols].iloc[a:b].to_numpy(float)
    ref = df[cols].iloc[A:B:sk].to_numpy(float)
    with np.errstate(all="ignore"):
        now = np.nanmedian(loc, axis=0)
        base = np.nanmedian(ref, axis=0)
        noise = 1.4826 * np.nanmedian(np.abs(ref - base), axis=0)
    dev = now - base
    if not up_is_closed:
        dev = -dev
    thr = np.maximum(MIN_DEV, 2.0 * np.nan_to_num(noise))
    state = np.zeros(len(cols), int)
    state[dev > thr] = 1
    state[dev < -thr] = -1
    state[(base < RAIL) & (noise < 60)] = 2
    state[~np.isfinite(dev)] = 2
    return used, np.nan_to_num(dev), state, thr


class BendRing(QFrame):
    SCALE = 3000.0     # counts that fill the full bar length

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("BendRing{background:rgba(255,255,255,235);border:1px solid #888;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.title = QLabel("<b>2D bend view</b> (30 sensors)")
        lay.addWidget(self.title)
        self.pw = pg.PlotWidget()
        self.pw.setBackground("w")
        self.pw.hideAxis("left")
        self.pw.hideAxis("bottom")
        self.pw.setMenuEnabled(False)
        self.pw.setMouseEnabled(False, False)
        self.pw.setAspectLocked(True)
        self.pw.setXRange(-1.7, 1.7)
        self.pw.setYRange(-1.7, 1.7)
        self.pw.setMinimumSize(240, 240)
        lay.addWidget(self.pw, 1)
        self.lbl = QLabel("Move the mouse over the sensor chart.")
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.chk = QCheckBox("Counts up = pressed closed")
        self.chk.setChecked(True)
        self.chk.setToolTip("Untick if on your tool the counts go down when an arm is pressed closed")
        self.chk.toggled.connect(lambda _: self.refresh())
        lay.addWidget(self.chk)
        self._args = None
        self._static()

    def _static(self):
        p = self.pw.getPlotItem()
        t = np.linspace(0, 2 * np.pi, 120)
        p.plot(np.sin(t), np.cos(t), pen=pg.mkPen("#555", width=2))
        p.plot(0.55 * np.sin(t), 0.55 * np.cos(t), pen=pg.mkPen("#ccc", width=1, style=Qt.DotLine))
        for h in range(12):
            a = np.deg2rad(h * 30)
            lab = pg.TextItem(str(12 if h == 0 else h), color="#333", anchor=(0.5, 0.5))
            lab.setPos(1.55 * np.sin(a), 1.55 * np.cos(a))
            p.addItem(lab)
        self.c_closed = pg.PlotCurveItem(pen=pg.mkPen(CLOSED, width=6), connect="pairs")
        self.c_open = pg.PlotCurveItem(pen=pg.mkPen(OPEN, width=6), connect="pairs")
        self.c_quiet = pg.PlotCurveItem(pen=pg.mkPen(QUIET, width=3), connect="pairs")
        self.c_stop = pg.ScatterPlotItem(size=7, pen=pg.mkPen("#999"), brush=pg.mkBrush(None))
        self.c_unused = pg.ScatterPlotItem(size=3, pen=None, brush=pg.mkBrush("#cccccc"))
        self.arrow = pg.PlotCurveItem(pen=pg.mkPen("#333", width=3))
        for it in (self.c_unused, self.c_quiet, self.c_stop, self.c_closed, self.c_open, self.arrow):
            p.addItem(it)

    def clear(self, text):
        self.lbl.setText(text)
        for c in (self.c_closed, self.c_open, self.c_quiet, self.arrow):
            c.setData([], [])
        self.c_stop.setData([], [])

    def show_at(self, df, c, names, not_used, rate, step, where=""):
        self._args = (df, c, names, not_used, rate, step, where)
        self.refresh()

    def refresh(self):
        if self._args is None:
            return
        df, c, names, not_used, rate, step, where = self._args
        n = len(names)
        used, dev, state, thr = classify(df, c, names, not_used, rate, step, self.chk.isChecked())
        ang = np.deg2rad((np.array(used) + 0.5) * 360.0 / n)
        s, co = np.sin(ang), np.cos(ang)
        L = np.clip(np.abs(dev) / self.SCALE, 0, 1) * 0.45

        def segs(mask, sign):
            xs, ys = [], []
            for j in np.flatnonzero(mask):
                r1, r2 = 1.0, 1.0 + sign * max(L[j], 0.03)
                xs += [r1 * s[j], r2 * s[j]]
                ys += [r1 * co[j], r2 * co[j]]
            return xs, ys

        self.c_closed.setData(*segs(state == 1, -1))
        self.c_open.setData(*segs(state == -1, +1))
        self.c_quiet.setData(*segs(state == 0, -1)) if False else self.c_quiet.setData(*segs(state == 0, 0.0))
        st = state == 2
        self.c_stop.setData(1.0 * s[st], 1.0 * co[st])
        allang = np.deg2rad((np.arange(n) + 0.5) * 360.0 / n)
        un = np.array([k for k in range(n) if k not in set(used)], int)
        self.c_unused.setData(1.0 * np.sin(allang[un]), 1.0 * np.cos(allang[un]))
        nc, no, nq, ns = int((state == 1).sum()), int((state == -1).sum()), int((state == 0).sum()), int(st.sum())
        act = state != 2
        w = np.where(state == 1, 1.0, np.where(state == -1, -1.0, 0.0)) * np.minimum(np.abs(dev) / self.SCALE, 1.0)
        vx, vy = float((w * s).sum()), float((w * co).sum())
        mag = np.hypot(vx, vy)
        if mag > 0.5:
            k = 0.5 / mag * min(mag / 4, 1.0) * 2
            self.arrow.setData([0, vx / mag * 0.6 * min(1, mag / 3)], [0, vy / mag * 0.6 * min(1, mag / 3)])
        else:
            self.arrow.setData([], [])
        half = min(nc, no) >= 6 and min(nc, no) >= 0.4 * (nc + no)
        verdict = ("<b>about half closed, half open: the bend pattern</b>" if half else
                   "all one way (like a weld)" if (nc >= 8 and no <= 1) or (no >= 8 and nc <= 1) else "no clear half and half")
        self.lbl.setText(f"{where}<br><span style='color:{CLOSED}'>■ {nc} pressed closed</span>, "
                         f"<span style='color:{OPEN}'>■ {no} open outwards</span>, {nq} quiet, {ns} on the end stop "
                         f"(of {len(used)}).<br>{verdict}")
