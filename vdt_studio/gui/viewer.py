"""Data viewer: one data log (raw file) per screen, sensors as lines, IMU turn strip,
pipe book lane, feature marks."""
from __future__ import annotations

import logging
import os
import threading

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QPushButton, QSizePolicy, QSpinBox, QSplitter, QVBoxLayout, QWidget)

from ..features.marks import SPAN_TYPES, Mark
from ..motion import builder as motion_builder
from ..processing import detect, sensors as sproc, weldrun
from .bendring import BendRing, safe_build

log = logging.getLogger("vdt.viewer")
pg.setConfigOptions(antialias=False, background="w", foreground="k")

MCU_COLOURS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf", "#8c564b", "#e377c2"]
MARK_COLOURS = {"LAUNCHER": "#00a000", "RECEIVER": "#c00000", "GIRTH_WELD": "#555555"}


class CounterAxis(pg.AxisItem):
    """Bottom axis: COUNTER, or distance (m) when a distance mapping is available."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.mapper = None      # function counter-array -> metres
        self.mode = "counter"

    def tickStrings(self, values, scale, spacing):
        if self.mode == "distance" and self.mapper is not None and len(values):
            d = self.mapper(np.asarray(values, float))
            return ["" if v != v else f"{v:,.1f} m" for v in d]
        return [f"{int(v):,}" for v in values]


class Viewer(QWidget):
    status = Signal(str)
    marks_changed = Signal()
    _ring_done = Signal(int, object, str)       # token, the finished RingModel (or None), the sentence for the panel

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run = None
        self.store = None
        self.dist = None
        self.odo = None                 # odometer distance of every COUNTER (motion.builder.OdoTable), or None
        self.pipebook = None
        self.cur_file = None
        self.overview_mode = False
        self.df = None
        self.mark_mode = False
        self._span_start = None
        self._mark_items = []
        self._pb_items = []
        self._launch_roll = None
        self._build()

    # ------------------------------------------------------------------ UI
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        # navigation bar
        nav = QHBoxLayout()
        self.btn_prev = QPushButton("◀ Prev log")
        self.btn_next = QPushButton("Next log ▶")
        self.cmb_file = QComboBox()
        self.cmb_file.setMinimumWidth(260)
        self.btn_over = QPushButton("Whole run")
        self.btn_over.setCheckable(True)
        self.btn_over.setToolTip("Show the whole run (every Nth row) instead of one data log")
        self.btn_mark = QPushButton("✎ Mark mode (M)")
        self.btn_mark.setCheckable(True)
        self.btn_zoom = QPushButton("Box zoom")
        self.btn_zoom.setCheckable(True)
        self.btn_reset = QPushButton("Reset view")
        self.btn_ring = QPushButton("2D bend view")
        self.btn_ring.setCheckable(True)
        self.btn_ring.setChecked(True)
        self.btn_ring.setToolTip("Show or hide the ring of all 30 sensors at the right (it follows the pointer on the charts)")
        self.lbl_next = QLabel("")
        self.lbl_next.setStyleSheet("background:#fff3a0; padding:3px 8px; border:1px solid #d9c200; font-weight:bold;")
        self.lbl_next.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        for w in (self.btn_prev, self.cmb_file, self.btn_next, self.btn_over, self.btn_mark, self.btn_zoom,
                  self.btn_reset, self.btn_ring):
            nav.addWidget(w)
        nav.addWidget(self.lbl_next, 1)
        lay.addLayout(nav)

        # charts
        self.glw = pg.GraphicsLayoutWidget()
        self.ring = BendRing()
        self.split = QSplitter(Qt.Horizontal)
        self.split.addWidget(self.glw)
        self.split.addWidget(self.ring)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.setCollapsible(0, False)
        self.split.setSizes([10000, 10])               # the panel starts at its own minimum width; drag the handle to widen it
        lay.addWidget(self.split, 1)
        self._dist_cache = None                         # (frame, distance settings, arrays) of _dist_arrays()
        self._stat_cache = None                         # medians and typical noise of the drawn frame, see _stats()
        self._ring_model, self._ring_pending, self._ring_token = None, False, 0
        self._ring_done.connect(self._ring_finish)
        self.ax_bottom = CounterAxis(orientation="bottom")
        self.p_pb = self.glw.addPlot(row=0, col=0)
        self.p_sens = self.glw.addPlot(row=1, col=0, axisItems={"bottom": self.ax_bottom})
        self.p_turn = self.glw.addPlot(row=2, col=0)
        for p in (self.p_pb, self.p_turn):
            p.setXLink(self.p_sens)
        self.p_pb.setMaximumHeight(55)
        self.p_pb.hideAxis("left")
        self.p_pb.hideAxis("bottom")
        self.p_pb.setMouseEnabled(x=True, y=False)
        self.p_pb.setYRange(0, 1)
        self.p_turn.setMaximumHeight(170)
        self.p_turn.setLabel("left", "IMU")
        self.p_turn.addLegend(offset=(5, 5), labelTextSize="8pt")
        self.p_sens.setLabel("left", "sensors")
        self.p_sens.showGrid(x=True, y=False, alpha=0.2)
        self.glw.ci.layout.setRowStretchFactor(1, 6)
        # PlotItem.addItem() overwrites each curve's own downsampling / clip settings with the
        # plot's, so they must be switched on here: draw only the visible part, peak-downsampled
        # to a few points per pixel (same envelope on screen, far fewer lines for Qt to draw).
        for p in (self.p_sens, self.p_turn):
            p.setDownsampling(auto=True, mode="peak")
            p.setClipToView(True)
        self.curves = []
        self.dots = pg.ScatterPlotItem(size=4, pen=None, brush=pg.mkBrush(230, 0, 0, 200))
        self.p_sens.addItem(self.dots)
        self.turn_curves = {}
        self.pb_label_items = []
        # pointer readout: a dashed line and a small label with the odometer distance, on the sensor chart and the IMU strip
        self._cursor = {}
        for key, plot in (("sens", self.p_sens), ("turn", self.p_turn)):
            line = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#303030", width=1, style=Qt.DashLine))
            label = pg.TextItem(color="#101010", anchor=(0, 1), fill=pg.mkBrush(255, 250, 205, 240),
                                border=pg.mkPen("#a08c00"), ensureInBounds=True)
            label.setFont(QFont("Arial", 10, QFont.Bold))
            line.setZValue(50)
            label.setZValue(60)
            for it in (line, label):
                plot.addItem(it, ignoreBounds=True)
                it.setVisible(False)
            self._cursor[key] = (plot, line, label)

        self.btn_prev.clicked.connect(lambda: self.step_file(-1))
        self.btn_next.clicked.connect(lambda: self.step_file(1))
        self.cmb_file.activated.connect(lambda i: self.show_file(self.cmb_file.itemData(i)))
        self.btn_over.toggled.connect(self.set_overview)
        self.btn_mark.toggled.connect(self._set_mark_mode)
        self.btn_zoom.toggled.connect(lambda on: self.p_sens.getViewBox().setMouseMode(
            pg.ViewBox.RectMode if on else pg.ViewBox.PanMode))
        self.btn_reset.clicked.connect(self.reset_view)
        self.btn_ring.toggled.connect(self.ring.setVisible)
        self.ring.jump.connect(self._ring_jump)
        self.p_sens.scene().sigMouseClicked.connect(self._on_click)
        self.p_sens.scene().sigMouseMoved.connect(self._on_move)
        self.glw.installEventFilter(self)
        self.glw.viewport().installEventFilter(self)
        self.p_sens.sigXRangeChanged.connect(lambda *_: self._update_next_bend())
        for key, fn in (("M", lambda: self.btn_mark.toggle()), ("PgDown", lambda: self.step_file(1)),
                        ("PgUp", lambda: self.step_file(-1)), ("Ctrl+Z", self.undo)):
            QShortcut(QKeySequence(key), self, activated=fn)

    def display_panel(self):
        """Display options (shown in a dock by the main window)."""
        w = QWidget()
        f = QFormLayout(w)
        self.cmb_signal = QComboBox()
        self.cmb_signal.addItems(["Normal", "Amplified"])
        self.sp_gain = QDoubleSpinBox(); self.sp_gain.setRange(0.5, 100); self.sp_gain.setValue(4.0)
        self.sp_window = QSpinBox(); self.sp_window.setRange(10, 100000); self.sp_window.setValue(2000)
        self.sp_window.setToolTip("Moving-average window (samples) for Amplified mode and anomaly dots")
        self.sp_scale = QDoubleSpinBox(); self.sp_scale.setRange(1, 1e6); self.sp_scale.setValue(1500)
        self.sp_scale.setToolTip("Sensor counts that equal one line spacing")
        self.chk_auto = QCheckBox("Auto Y scale (8 x typical sensor noise = 1 line)")
        self.chk_auto.setChecked(True)
        self.chk_repair = QCheckBox("Repair dead / NOT USED sensors (display only)")
        self.chk_repair.setChecked(True)
        self.chk_dots = QCheckBox("Red-dot anomaly highlight")
        self.sp_nstd = QDoubleSpinBox(); self.sp_nstd.setRange(1, 20); self.sp_nstd.setValue(3.0)
        self.sp_width = QDoubleSpinBox(); self.sp_width.setRange(0.5, 6); self.sp_width.setValue(1.0)
        self.cmb_axis = QComboBox(); self.cmb_axis.addItems(["Counter", "Distance (m)"])
        self.chk_turn = QCheckBox("Turn strip (roll / pitch / yaw)"); self.chk_turn.setChecked(True)
        f.addRow("Signal", self.cmb_signal)
        f.addRow("Gain", self.sp_gain)
        f.addRow("Window", self.sp_window)
        f.addRow("Y scale", self.sp_scale)
        f.addRow(self.chk_auto)
        f.addRow("Line width", self.sp_width)
        f.addRow(self.chk_repair)
        f.addRow(self.chk_dots)
        f.addRow("Dots > N×std", self.sp_nstd)
        f.addRow("X axis", self.cmb_axis)
        f.addRow(self.chk_turn)
        btn = QPushButton("Apply")
        f.addRow(btn)
        btn.clicked.connect(self.redraw)
        for s in (self.cmb_signal, self.cmb_axis):
            s.currentIndexChanged.connect(self.redraw)
        for c in (self.chk_repair, self.chk_dots, self.chk_turn, self.chk_auto):
            c.toggled.connect(self.redraw)
        self.lbl_health = QLabel("")
        self.lbl_health.setWordWrap(True)
        f.addRow(self.lbl_health)
        return w

    # ------------------------------------------------------------------ data
    def set_run(self, run, store, dist, pipebook):
        self.run, self.store, self.dist, self.pipebook = run, store, dist, pipebook
        self._launch_roll = None
        self.reload_odo()
        self._ring_reset()
        self.cmb_file.clear()
        for f in run.files:
            tag = "" if f.get("odo_status") == "OK" else f"  [{f.get('odo_status')}]"
            self.cmb_file.addItem(f"Data log {f['n']}  ({f['rows']:,} rows){tag}", f["n"])
        names = run.sensor_columns
        for c in self.curves:
            self.p_sens.removeItem(c)
        self.curves = []
        mcu_of = {}
        for i, m in enumerate(run.profile.mcus):
            for c in m.kept:
                mcu_of[c] = i
        nu = run.profile.not_used
        for k, nm in enumerate(names):
            col = QColor(MCU_COLOURS[mcu_of.get(nm, k // 16) % len(MCU_COLOURS)])
            if nm in nu:
                col = QColor("#9a9a9a")
            c = pg.PlotDataItem(pen=pg.mkPen(col, width=1.0))
            c.setDownsampling(auto=True, method="peak")
            c.setClipToView(True)
            self.p_sens.addItem(c)
            self.curves.append(c)
        sp = 1.0
        self.p_sens.getAxis("left").setTicks([[(k * sp, n) for k, n in enumerate(names)]])
        lf = run.profile.run_opts.get("launcher_file")
        start = lf if lf in run.file_numbers else (run.file_numbers[0] if run.files else None)
        self.overview_mode = False
        self.btn_over.setChecked(False)
        if start is not None:
            self.show_file(start)

    def reload_odo(self):
        """(Re)read the run's odometer distance table; called when a run is opened and after the motion data was rebuilt."""
        self.odo = None
        if self.run is not None:
            try:
                self.odo = motion_builder.load_odo(self.run.dir)
            except Exception as e:                       # a damaged table must never stop the viewer
                log.warning("odometer distance table not loaded: %s", e)
        if getattr(self, "ring", None) is not None and self.df is not None:      # the distance changed: build the ring again
            self._ring_reset()

    def _needed(self):
        p = self.run.profile
        cols = list(self.run.sensor_columns)
        cols += [c for c in (p.imu.get("roll"), p.imu.get("pitch"), p.imu.get("yaw")) if c]
        cols += self.dist.needed_columns() if self.dist else []
        return cols

    def show_file(self, n):
        if self.run is None or n is None:
            return
        self.overview_mode = False
        self.btn_over.blockSignals(True); self.btn_over.setChecked(False); self.btn_over.blockSignals(False)
        self.cur_file = n
        i = self.cmb_file.findData(n)
        if i >= 0:
            self.cmb_file.setCurrentIndex(i)
        self.df = self.run.load_file(n, self._needed())
        self.redraw(reset=True)

    def set_overview(self, on):
        if self.run is None:
            return
        self.overview_mode = on
        if on:
            self.df = self.run.overview(self._needed())
            self.redraw(reset=True)
        elif self.cur_file is not None:
            self.show_file(self.cur_file)

    def step_file(self, d):
        if self.run is None:
            return
        nums = self.run.file_numbers
        if self.cur_file not in nums:
            return
        i = nums.index(self.cur_file) + d
        if 0 <= i < len(nums):
            self.show_file(nums[i])

    def goto_counter(self, counter, width=None):
        n, _ = self.run.locate(counter)
        if self.overview_mode or n != self.cur_file:
            self.show_file(n)
        w = width or 3000
        self.p_sens.setXRange(counter - w, counter + w, padding=0)

    def reset_view(self):
        if self.df is not None and len(self.df):
            x = self.df["COUNTER"].to_numpy()
            self.p_sens.setXRange(x[0], x[-1], padding=0.01)
            ns = len(self.curves)
            self.p_sens.setYRange(-1.5, ns + 0.5, padding=0)

    # ------------------------------------------------------------------ drawing
    def _sensor_matrix(self):
        names = self.run.sensor_columns
        S = np.empty((len(self.df), len(names)), np.float64, order="F")        # ours alone: repaired in place; made column by column,
        for k, nm in enumerate(names):                                          # not through a copy of the whole frame (67 MB more)
            S[:, k] = self.df[nm].to_numpy()
        txt = ""
        if self.chk_repair.isChecked() and S.shape[1]:
            unused = [n in self.run.profile.not_used for n in names]
            S, code, events = sproc.repair(S, unused, self.run.profile.ring_closed,
                                           block=max(200, min(sproc.BLOCK, len(S) // 4 or 1)), inplace=True)
            bad = sorted({names[k] for k, b, s, r in events if r != "NOT USED"})
            txt = f"Repaired for display: {len(bad)} dead sensor(s)" + (f": {', '.join(bad[:12])}" if bad else "")
        self.lbl_health.setText(txt)
        return S

    @staticmethod
    def _typical_noise(S):
        """Typical noise of the sensor lines (75th percentile of their robust spread over the shown part): 8 x it = one line."""
        with np.errstate(all="ignore"):
            step = max(1, len(S) // 40000)
            sub = S[::step]
            blk = max(50, len(sub) // 16)
            mads = []
            for b in range(0, len(sub), blk):
                xb = sub[b:b + blk]
                if len(xb) > 10:
                    mads.append(sproc.fast_nanmedian(np.abs(xb - sproc.fast_nanmedian(xb, axis=0)), axis=0) * 1.4826)
            mad = np.concatenate(mads) if mads else np.array([1.0])
            mad = mad[np.isfinite(mad) & (mad > 0)]
            return float(np.percentile(mad, 75)) if len(mad) else 1.0

    def _stats(self):
        """{"med": median of every sensor line, "sw": typical noise} of the drawn matrix, each None until worked out.

        Both depend only on the shown frame and on what is done to the numbers before they are drawn (repair, amplify), so they
        are kept while only the line width, the dots, the Y scale or the marks change: those redraws skip two passes over the
        whole frame (about 110 ms for a data log)."""
        p = self.run.profile
        key = (self.chk_repair.isChecked(), p.ring_closed, tuple(sorted(p.not_used)), self.cmb_signal.currentText(),
               self.sp_gain.value(), self.sp_window.value(), self.overview_mode)
        c = self._stat_cache
        if c is None or c["df"] is not self.df or c["key"] != key:
            c = self._stat_cache = {"df": self.df, "key": key, "med": None, "sw": None}
        return c

    def redraw(self, *_, reset=False):
        if self.df is None or self.run is None:
            return
        df = self.df
        x = df["COUNTER"].to_numpy(np.float64)
        S = self._sensor_matrix()
        if self.cmb_signal.currentText() == "Amplified" and S.shape[1]:
            win = self.sp_window.value() // (self.run.profile.run_opts.get("overview_step", 40) if self.overview_mode else 1)
            S = sproc.amplify(S, self.sp_gain.value(), max(5, win))
        stats = self._stats()
        if self.chk_auto.isChecked() and S.shape[1]:
            if stats["sw"] is None:
                stats["sw"] = self._typical_noise(S)
            self.sp_scale.blockSignals(True)
            self.sp_scale.setValue(max(1.0, round(stats["sw"] * 8, 1)))
            self.sp_scale.blockSignals(False)
        scale = self.sp_scale.value()
        if stats["med"] is None:
            with np.errstate(all="ignore"):
                stats["med"] = sproc.fast_nanmedian(S, axis=0) if S.shape[1] else []
        med = stats["med"]
        w = self.sp_width.value()
        for k, c in enumerate(self.curves):
            y = S[:, k] - med[k]                      # = k + (S - median) / scale, in place instead of three new arrays
            y /= scale
            y += k
            pen = c.opts["pen"]
            pen.setWidthF(w)
            c.setPen(pen)
            c.setData(x, y, connect="finite")
        # anomaly dots
        if self.chk_dots.isChecked() and S.shape[1]:
            m = sproc.anomalies(S, self.sp_nstd.value(), max(10, self.sp_window.value() // 4))
            r, k = np.nonzero(m)
            if len(r) > 30000:
                sel = np.linspace(0, len(r) - 1, 30000).astype(int)
                r, k = r[sel], k[sel]
            self.dots.setData(x[r], k + (S[r, k] - med[k]) / scale)
        else:
            self.dots.setData([], [])
        self._draw_turn(x)
        self._update_axis()
        self._draw_pipebook(x)
        self.draw_marks()
        if reset:
            self.reset_view()
        self._update_next_bend()

    def _draw_turn(self, x):
        p = self.run.profile.imu
        self.p_turn.setVisible(self.chk_turn.isChecked())
        cols = {"roll": "#2ca02c", "pitch": "#ff7f0e", "yaw": "#1f77b4"}
        for key, colr in cols.items():
            c = p.get(key)
            if not c or c not in self.df:
                continue
            y = self.df[c].to_numpy(np.float64)
            if key in ("yaw", "roll"):
                y = detect._unwrap_deg(y)
            ok = ~np.isnan(y)
            if ok.any():
                y = y - y[ok][0]
            name = f"{key} (change from start, deg)"
            if key not in self.turn_curves:
                cc = self.p_turn.plot(pen=pg.mkPen(colr, width=1.2), name=name)
                cc.setDownsampling(auto=True, method="peak")
                cc.setClipToView(True)
                self.turn_curves[key] = cc
            self.turn_curves[key].setData(x, y, connect="finite")

    def _dist_key(self):
        d = self.dist
        return (d.method, tuple(d.anchors), d.extrapolate, d.odo_choice, d.table() if d.method == "table" else None)

    def _dist_arrays(self):
        """(counter, metres) of the shown data, metres made monotonic, or None.

        Worked out once for the shown data and the distance settings: the pointer asks for it on every move, and for the whole
        run view that is 350,000 rows (9 ms a move before, well under 1 ms now)."""
        if not (self.dist and self.dist.available) or self.df is None:
            return None
        key, hit = self._dist_key(), self._dist_cache
        if hit is not None and hit[0] is self.df and hit[1] == key:
            return hit[2]
        x = self.df["COUNTER"].to_numpy(np.float64)
        d = self.dist.distance_m(self.df)
        ok = ~np.isnan(d)
        arr = (x[ok], np.maximum.accumulate(d[ok])) if ok.sum() >= 2 else None
        self._dist_cache = (self.df, key, arr)
        return arr

    def _update_axis(self):
        arr = self._dist_arrays()
        if arr is not None and self.cmb_axis.currentText().startswith("Distance"):
            cx, dm = arr
            if self.dist.method == "anchors":
                self.ax_bottom.mapper = lambda v: self.dist.anchors_m(v)
            else:
                self.ax_bottom.mapper = lambda v: np.interp(v, cx, dm, left=np.nan, right=np.nan)
            self.ax_bottom.mode = "distance"
        else:
            self.ax_bottom.mode = "counter"
        self.ax_bottom.picture = None
        self.ax_bottom.update()

    def _metres_to_counter(self, metres):
        arr = self._dist_arrays()
        if arr is None:
            return None
        cx, dm = arr
        if metres < dm[0] or metres > dm[-1]:
            return None
        return float(np.interp(metres, dm, cx))

    def _draw_pipebook(self, x):
        for it in self._pb_items:
            self.p_pb.removeItem(it)
        self._pb_items = []
        self.p_pb.setVisible(self.pipebook is not None)
        if self.pipebook is None or self._dist_arrays() is None:
            return
        segs_x, segs_y = [], []
        for it in self.pipebook.items:
            s, e = self.pipebook.rel(it)
            c0, c1 = self._metres_to_counter(s), self._metres_to_counter(e)
            if c0 is None or c1 is None:
                continue
            if it.kind == "BEND":
                r = pg.LinearRegionItem((c0, max(c1, c0 + 1)), movable=False,
                                        brush=pg.mkBrush(170, 60, 200, 90), pen=pg.mkPen("#7a2a9a"))
                self.p_pb.addItem(r)
                t = pg.TextItem(f"{it.ref} {it.text}", color="#5a1a7a", anchor=(0, 0))
                t.setFont(QFont("Arial", 7))
                t.setPos(c0, 1.0)
                self.p_pb.addItem(t)
                self._pb_items += [r, t]
            elif it.kind == "WELD":
                segs_x += [c0, c0]
                segs_y += [0.0, 0.45]
        if segs_x:
            w = pg.PlotDataItem(segs_x, segs_y, connect="pairs", pen=pg.mkPen("#444", width=1))
            self.p_pb.addItem(w)
            self._pb_items.append(w)

    def _update_next_bend(self):
        self.lbl_next.setVisible(self.pipebook is not None)
        if self.pipebook is None or not (self.dist and self.dist.available) or self.df is None:
            self.lbl_next.setText("" if self.pipebook is None else "Pipe book loaded: set up distance (Tools > Distance) to see the next bend")
            return
        (x0, x1) = self.p_sens.viewRange()[0]
        c = (x0 + x1) / 2
        try:
            d = float(self.dist.anchors_m([c])[0]) if self.dist.method == "anchors" else \
                float(np.interp(c, *self._dist_arrays()))
        except Exception:
            return
        b, ahead = self.pipebook.next_bend(d)
        if b is None:
            self.lbl_next.setText(f"View centre {d:,.1f} m - no pipe book bend ahead")
        else:
            self.lbl_next.setText(f"View centre {d:,.1f} m  →  next pipe book bend {b.ref} ({b.text}) in {ahead:,.1f} m")

    # ------------------------------------------------------------------ marks
    def draw_marks(self):
        for it in self._mark_items:
            self.p_sens.removeItem(it)
        self._mark_items = []
        if self.store is None or self.df is None or not len(self.df):
            return
        x = self.df["COUNTER"].to_numpy()
        for m in self.store.in_range(x[0], x[-1]):
            col = MARK_COLOURS.get(m.type, "#7a2a9a" if m.is_bend else "#0060c0")
            lab = f"{m.type}{(' ' + m.pipebook_ref) if m.pipebook_ref else ''}"
            if m.counter_end is not None:
                it = pg.LinearRegionItem((m.counter, m.counter_end), brush=pg.mkBrush(QColor(col).red(), QColor(col).green(),
                                         QColor(col).blue(), 40), pen=pg.mkPen(col, width=1.5))
                it.sigRegionChangeFinished.connect(lambda r, mid=m.id: self._moved_region(mid, r))
                t = pg.InfiniteLine(pos=m.mid_counter, angle=90, pen=pg.mkPen(None), label=lab,
                                    labelOpts={"position": 0.97, "color": col, "fill": (255, 255, 255, 180)})
                self.p_sens.addItem(it)
                self.p_sens.addItem(t)
                self._mark_items += [it, t]
            else:
                it = pg.InfiniteLine(pos=m.counter, angle=90, movable=True, pen=pg.mkPen(col, width=1.5),
                                     label=lab, labelOpts={"position": 0.97, "color": col,
                                                            "fill": (255, 255, 255, 180)})
                it.sigPositionChangeFinished.connect(lambda ln, mid=m.id: self._moved_line(mid, ln))
                self.p_sens.addItem(it)
                self._mark_items.append(it)

    def _moved_line(self, mid, ln):
        self.store.update(mid, counter=int(round(ln.value())))
        self._after_mark_change()

    def _moved_region(self, mid, r):
        a, b = r.getRegion()
        self.store.update(mid, counter=int(round(a)), counter_end=int(round(b)))
        self._after_mark_change()

    def _after_mark_change(self):
        lm = self.store.first("LAUNCHER")
        if lm is not None:
            self.run.set("launcher_counter", int(lm.counter))
        self.marks_changed.emit()
        self.draw_marks()

    def undo(self):
        if self.store and self.store.undo():
            self._after_mark_change()

    def _set_mark_mode(self, on):
        self.mark_mode = on
        self._span_start = None
        self.status.emit("Mark mode ON: click on the chart to place the selected feature" if on else "Mark mode OFF")

    def current_mark_type(self):
        return getattr(self, "mark_type_getter", lambda: "CUSTOM")()

    def current_comment(self):
        return getattr(self, "mark_comment_getter", lambda: "")()

    def _on_click(self, ev):
        if not self.mark_mode or self.run is None or ev.button() != Qt.LeftButton:
            return
        vb = self.p_sens.getViewBox()
        if not vb.sceneBoundingRect().contains(ev.scenePos()):
            return
        pt = vb.mapSceneToView(ev.scenePos())
        c = int(round(pt.x()))
        t = self.current_mark_type()
        if t in SPAN_TYPES:
            if self._span_start is None:
                self._span_start = c
                self.status.emit(f"{t}: start at counter {c:,}. Click the end of the {t.lower()}.")
                return
            a, b = sorted((self._span_start, c))
            self._span_start = None
            self.add_mark(t, a, b, sensor_y=pt.y())
        else:
            self.add_mark(t, c, None, sensor_y=pt.y())

    def _new_mark(self, t, c, c_end=None, sensor_y=None, comment=None, source="manual"):
        """The Mark for a feature at counter c (not stored yet) and the data log and raw counter it falls in."""
        n, rc = self.run.locate(c)
        m = Mark(type=t, counter=int(c), counter_end=None if c_end is None else int(c_end),
                 comment=comment if comment is not None else self.current_comment(),
                 file_no=n, raw_counter=rc, source=source)
        if sensor_y is not None:
            m.clock = self.clock_at(int(c), int(round(sensor_y)))
        if self.dist and self.dist.available:
            d = self.dist.at_counter(m.mid_counter)
            m.distance_m = None if d != d else round(d, 3)
            if m.is_bend and self.pipebook is not None and m.distance_m is not None:
                b, dd = self.pipebook.nearest_bend(m.distance_m)
                if b is not None:
                    m.comment = (m.comment + f" (nearest pipe book bend {b.ref}, {dd:.0f} m)").strip()
        return m, n, rc

    def add_mark(self, t, c, c_end=None, sensor_y=None, comment=None, source="manual"):
        m, n, rc = self._new_mark(t, c, c_end, sensor_y, comment, source)
        self.store.add(m)
        self._after_mark_change()
        self.status.emit(f"Marked {t} at counter {c:,} (data log {n}, raw counter {rc})")
        return m

    def add_marks(self, items, source="manual"):
        """Many marks in one step, items = [(type, counter, counter_end or None, comment)]: the marks add_mark makes one by one,
        with one save, one undo step and one redraw (accepting 200 suggestions one by one took 10 s)."""
        new = [self._new_mark(t, c, c_end, None, comment, source)[0] for t, c, c_end, comment in items]
        if not new:
            return []
        self.store.add_many(new)
        self._after_mark_change()
        self.status.emit(f"Marked {len(new)} features")
        return new

    def clock_at(self, counter, sensor_index):
        names = self.run.sensor_columns
        if not names:
            return ""
        sensor_index = int(np.clip(sensor_index, 0, len(names) - 1))
        cfg = self.run.get("clock", {}) or {}
        top = cfg.get("top_sensor") or names[0]
        top_i = names.index(top) if top in names else 0
        rc = self.run.profile.imu.get("roll")
        roll = 0.0
        if rc and self.df is not None and rc in self.df:
            x = self.df["COUNTER"].to_numpy()
            j = int(np.clip(np.searchsorted(x, counter), 0, len(x) - 1))
            v = self.df[rc].to_numpy(float)[j]
            roll = 0.0 if v != v else float(v)
        if self._launch_roll is None:
            self._launch_roll = 0.0
            try:
                lc = self.run.launcher_counter()
                n, r = self.run.locate(lc)
                if rc:
                    d = self.run.load_file(n, [rc])
                    v = d[rc].to_numpy(float)[min(r, len(d) - 1)]
                    self._launch_roll = 0.0 if v != v else float(v)
            except Exception:
                pass
        return detect.clock_position(sensor_index, len(names), roll, self._launch_roll, top_i,
                                     bool(cfg.get("reversed", False)))

    NO_ODO = "odo: not built yet (Tool motion tab > Build)"

    def odo_text(self, counter):
        """The odometer distance at a COUNTER for the pointer readout, e.g. 'odo 1,234.56 m'; None when there is none.

        It comes from the wheel counters (built with the Tool motion data); without that table the distance model's
        value is used when the run has one.
        """
        if self.odo is not None:
            return f"odo {float(self.odo.at(counter)):,.2f} m"
        arr = self._dist_arrays()
        if arr is not None:
            d = float(self.dist.anchors_m([counter])[0]) if self.dist.method == "anchors" else float(np.interp(counter, *arr))
            return f"distance {d:,.2f} m"
        return None

    def _hide_cursor(self):
        for _, line, label in self._cursor.values():
            line.setVisible(False)
            label.setVisible(False)

    def eventFilter(self, obj, ev):
        if obj in (self.glw, self.glw.viewport()) and ev.type() == QEvent.Leave:       # the pointer left the charts: no stale readout
            self._hide_cursor()
        return super().eventFilter(obj, ev)

    # ------------------------------------------------------------------------------------------ 2D bend view
    def _ring_reset(self):
        self._ring_model = None
        self._ring_token += 1                       # a model still being built for the old state is dropped when it arrives
        self.ring.clear("Preparing the sensor model for the whole run ..." if self.run is not None else "Open a run to see the sensors.")
        if self.run is not None and not self._ring_pending:
            self._ring_pending = True
            QTimer.singleShot(300, self._ring_prepare)

    def _ring_prepare(self):
        """Build the sensor model of the whole run on a helper thread (about a second), so the window never freezes."""
        self._ring_pending = False
        if self.run is None:
            return
        self._ring_token += 1
        token, run, odo, dist = self._ring_token, self.run, self.odo, self.dist
        if not os.path.exists(os.path.join(run.dir, "overview.parquet")):       # making the overview is not for a helper thread
            self._ring_finish(token, *safe_build(run, odo, dist))
            return

        def work():
            model, text = safe_build(run, odo, dist)
            try:
                self._ring_done.emit(token, model, text)
            except RuntimeError:                    # the window was closed while the model was being built
                pass
        threading.Thread(target=work, name="bend-ring-model", daemon=True).start()

    def _ring_finish(self, token, model, text):
        if token != self._ring_token or self.run is None:
            return                                  # the run changed while the model was being built
        self._ring_model = model
        if model is None:
            self.ring.clear(text)
        else:
            self.ring.set_model(model)

    def _ring_jump(self, metres):
        if self._ring_model is None:
            return
        c = self._ring_model.field.counter_at(metres)
        self.goto_counter(c, 15000)
        n, _ = self.run.locate(c)
        self.ring.show_counter(c, f"data log {n}")

    def _on_move(self, pos):
        if self.run is None or self.df is None:
            return
        # which chart is the pointer on: the sensor lines, or the IMU strip below them
        hit = None
        for key, (plot, line, label) in self._cursor.items():
            if plot.isVisible() and plot.getViewBox().sceneBoundingRect().contains(pos):
                hit = key
                break
        if hit is None:
            self._hide_cursor()
            return
        plot = self._cursor[hit][0]
        pt = plot.getViewBox().mapSceneToView(pos)
        c = int(round(pt.x()))
        if c < 0 or c >= max(1, self.run.total_rows):
            self._hide_cursor()
            return
        n, rc = self.run.locate(c)
        if self._ring_model is not None:
            self.ring.show_counter(c)
        odo = self.odo_text(c)
        for key, (p, line, label) in self._cursor.items():
            line.setValue(c)
            line.setVisible(p.isVisible() and odo is not None)
            label.setVisible(key == hit and odo is not None)
        if odo is not None:
            _, _, label = self._cursor[hit]
            label.setText(odo)
            label.setPos(pt.x(), pt.y())
        txt = f"COUNTER {c:,} | data log {n} raw {rc:,}"
        arr = self._dist_arrays()
        if arr is not None:
            d = float(self.dist.anchors_m([c])[0]) if self.dist.method == "anchors" else float(np.interp(c, *arr))
            txt += f" | {d:,.2f} m"
        txt += f" | {odo or self.NO_ODO}"
        if hit == "sens":
            k = int(round(pt.y()))
            names = self.run.sensor_columns
            sname = names[k] if 0 <= k < len(names) else ""
            if sname:
                txt += f" | {sname}{' (NOT USED)' if sname in self.run.profile.not_used else ''} | clock {self.clock_at(c, k)}"
        self.status.emit(txt)

    # ------------------------------------------------------------------------------------------ suggestions
    def _metres_df(self, df):
        """Distance (m) of every row of a frame that has COUNTER (and the columns the distance method needs), or None.

        The distance model of the run decides (odometer table, odometer column or anchors); without one, the Tool motion
        odometer is used when it was built."""
        d = self.dist
        if d is not None and d.available:
            return np.asarray(d.distance_m(df), float)
        if self.odo is not None:
            return np.asarray(self.odo.at(df["COUNTER"].to_numpy(float)), float)
        return None

    def _distance_columns(self):
        d = self.dist
        return list(d.needed_columns()) if d is not None and d.available and d.method == "odometer" else []

    def metres_at_counter(self, counter):
        """Distance (m) of one COUNTER, or None when the run has no distance."""
        d = self.dist
        if d is not None and d.available:
            v = float(d.at_counter(counter))
        elif self.odo is not None:
            v = float(self.odo.at(counter))
        else:
            return None
        return None if v != v else v

    def _imu_events(self):
        """(turns found along the odometer, counter_at(metres)) or None when the Tool motion data has not been built."""
        m = self._ring_model
        if m is not None and m.events is not None:
            return m.events, m.field.counter_at
        try:
            from ..model.runmodel import RunModel
            rm = RunModel.from_motion(self.run)
            return list(rm.bends), rm.counter_at
        except Exception as e:
            log.info("no IMU turns along the odometer (%s): bends are suggested log by log", e)
            return None

    def suggest_bends(self, k=5.0):
        """Bend suggestions for the shown data.  With the Tool motion data built they are the turns found along the odometer
        (bend, possible bend, gentle turn); without it, the turn rate of the shown data log against its own usual level."""
        if self.df is None or self.run is None:
            return []
        x = self.df["COUNTER"].to_numpy()
        found = self._imu_events()
        if found is not None:
            events, counter_at = found
            lo, hi = int(x.min()), int(x.max())
            return [c for c in detect.bend_candidates_from_events(events, counter_at) if lo <= c.mid <= hi]
        p = self.run.profile.imu
        if not (p.get("yaw") and p.get("pitch")):
            return []
        step = self.run.profile.run_opts.get("overview_step", 40) if self.overview_mode else 1
        return detect.bend_candidates(x, self.df[p["yaw"]].to_numpy(float), self.df[p["pitch"]].to_numpy(float),
                                      k=k, lag=max(5, 1500 // step), smooth=max(3, 500 // step),
                                      min_len=max(3, 300 // step))

    def suggest_welds(self):
        """Girth weld suggestions for the shown data log: the places where nearly every working arm kicks together while the
        tool moves, with the spacing checked on the odometer when there is one.  Welds that are already marked are left out."""
        if self.df is None or self.overview_mode:
            return []
        names = weldrun.working_sensors(self.run)
        x = self.df["COUNTER"].to_numpy()
        rate = float(self.run.profile.raw.get("sample_rate_hz") or 1500)
        c = detect.weld_candidates(x, self.df[names].to_numpy(np.float64), metres=self._metres_df(self.df), rate=rate)
        return weldrun.without_marked(c, self.store.marks if self.store is not None else (), tol=int(round(rate)))

    def suggest_welds_run(self, progress=None, cancel=None):
        """The same for every data log of the run (runs on a helper thread: it only reads the run and the odometer table)."""
        return weldrun.suggest_run(self.run, self._metres_df, self._distance_columns(),
                                   self.store.marks if self.store is not None else (), progress, cancel)
