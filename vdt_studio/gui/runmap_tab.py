"""Run map: the whole run on one screen, by odometer distance.

Lanes (all share the distance axis, so a turn, a weld mark and a pipe book bend at the same place line up):
  speed          average speed over every 5 m (a dip is a stop or slow running)
  heading        how far the tool turned, sideways and up / down, within 12 m around each point
  bumps          strongest all-sensor bump in every metre (what a girth weld looks like)
  features       weld marks coloured by their distance to the previous mark, turns found, pipe book bends, stops

Mouse: wheel zooms along the line, drag moves, double-click opens that place in the data viewer.
The list on the right holds the turns, stops and weld gaps; click a row to centre the map, double-click to open the data viewer.
"""
from __future__ import annotations

import logging

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel,
                               QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..model import events as ev
from ..model.runmodel import NotBuilt, RunModel

log = logging.getLogger("vdt.runmap")

VERDICT_COLOURS = {"bend": "#2ca02c", "possible bend": "#e6a700", "after a long stop": "#8e44ad",
                   "jolt": "#8c8c8c", "gentle turn": "#b5b5b5", "run start": "#b5b5b5"}
JOINT_COLOURS = {"close": "#d62728", "short": "#ff7f0e", "pipe": "#2ca02c", "long": "#ff7f0e", "gap": "#7f7f7f", "first": "#2ca02c"}
JOINT_TEXT = {"close": "closer than 8 m: probably a false bump or a double hit", "short": "8 to 10 m: shorter than a pipe",
              "pipe": "one pipe apart", "long": "14 to 18 m: longer than a pipe", "gap": "18 m or more: a joint was probably missed",
              "first": "first mark"}
HEAD_CLIP = 60.0            # deg: the heading lane is clipped here so the 100 deg launch elbow does not flatten the rest
HEAD_VIEW = 24.0
BUMP_LINE = 4.5             # the Tool motion tab's all-sensor detector threshold (times the quiet level)
OPEN_SPAN = 6000            # COUNTER rows each side shown when a place is opened in the data viewer


class MetresAxis(pg.AxisItem):
    def tickStrings(self, values, scale, spacing):
        return [f"{v:,.0f}" if spacing >= 1 else f"{v:,.1f}" for v in values]


def _ticks(p, rows):
    p.getAxis("left").setTicks([[(y, t) for y, t in rows]])


class RunMapTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.run = self.store = self.pipebook = None
        self.model: RunModel | None = None
        self._dirty = False
        self._built_items = {}                      # group name -> [items] that the check boxes show and hide
        self._lines = []                            # crosshair lines, one per plot
        self._focus = []
        self._rows = []                             # (counter, metres) of the list rows
        self.weld_rows = []                         # (counter, metres, gap to the previous mark, class) of the weld marks
        self._scale_note = ""
        self._scale = 1.0                           # odometer metres per pipe book metre, as drawn on this map
        self._hc = self._hc_model = None
        self._build()

    # ------------------------------------------------------------------------------------------ layout
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Go to"))
        self.sp_go = QDoubleSpinBox()
        self.sp_go.setRange(0, 1e6)
        self.sp_go.setDecimals(1)
        self.sp_go.setSuffix(" m")
        self.sp_go.setKeyboardTracking(False)
        self.sp_go.setToolTip("Odometer metres from the start of the run")
        bar.addWidget(self.sp_go)
        b = QPushButton("Show")
        b.clicked.connect(lambda: self.centre(self.sp_go.value(), 60))
        bar.addWidget(b)
        b = QPushButton("Open in data viewer")
        b.clicked.connect(lambda: self.open_at(self.sp_go.value()))
        bar.addWidget(b)
        bar.addSpacing(18)
        self.chk = {}
        for key, text in (("welds", "Weld marks"), ("turns", "Turns"), ("pipebook", "Pipe book"), ("stops", "Stops")):
            c = QCheckBox(text)
            c.setChecked(True)
            c.toggled.connect(lambda on, k=key: self._show_group(k, on))
            bar.addWidget(c)
            self.chk[key] = c
        bar.addSpacing(18)
        self.lbl_scale = QLabel("Pipe book scale")
        bar.addWidget(self.lbl_scale)
        self.sp_scale = QDoubleSpinBox()
        self.sp_scale.setRange(0.5, 1.5)
        self.sp_scale.setDecimals(3)
        self.sp_scale.setSingleStep(0.001)
        self.sp_scale.setValue(1.0)
        self.sp_scale.setKeyboardTracking(False)
        self.sp_scale.setToolTip("Odometer metres per pipe book metre.  The odometer reads a little short of the pipe book, "
                                 "so the pipe book bends are moved by this factor.")
        self.sp_scale.valueChanged.connect(self._scale_edited)
        bar.addWidget(self.sp_scale)
        self.btn_fit = QPushButton("Fit")
        self.btn_fit.setToolTip("Find the scale that puts the pipe book bends closest to the turns found")
        self.btn_fit.clicked.connect(self.fit_scale)
        bar.addWidget(self.btn_fit)
        self.btn_pb = QPushButton("Load pipe book…")
        self.btn_pb.clicked.connect(lambda: self.main.load_pipebook())
        bar.addWidget(self.btn_pb)
        bar.addStretch(1)
        self.btn_reload = QPushButton("Reload")
        self.btn_reload.setToolTip("Read the Tool motion data again (after a rebuild there)")
        self.btn_reload.clicked.connect(self.reload)
        bar.addWidget(self.btn_reload)
        lay.addLayout(bar)
        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        lay.addWidget(self.lbl_info)

        split = QSplitter(Qt.Horizontal)
        self.gl = pg.GraphicsLayoutWidget()
        self.gl.setBackground("w")
        split.addWidget(self.gl)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        r = QHBoxLayout()
        r.addWidget(QLabel("List"))
        self.cmb_list = QComboBox()
        self.cmb_list.addItems(["Turns", "Stops", "Weld spacing to check"])
        self.cmb_list.currentIndexChanged.connect(self._fill_list)
        r.addWidget(self.cmb_list, 1)
        sl.addLayout(r)
        self.tbl = QTableWidget(0, 5)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.cellClicked.connect(self._row_clicked)
        self.tbl.cellDoubleClicked.connect(self._row_opened)
        sl.addWidget(self.tbl, 1)
        self.lbl_row = QLabel("")
        self.lbl_row.setWordWrap(True)
        sl.addWidget(self.lbl_row)
        split.addWidget(side)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setSizes([1100, 380])
        lay.addWidget(split, 1)
        self.lbl_read = QLabel("Move the mouse over the lanes.  Wheel: zoom along the line.  Double-click: open that place in the data viewer.")
        self.lbl_read.setStyleSheet("font-family: Consolas, monospace;")
        lay.addWidget(self.lbl_read)

        self.plots = []
        specs = [("speed", "Speed (m/s), average over 5 m", 2), ("head", "Turn within 12 m (deg): sideways, up / down", 3),
                 ("bump", "All-sensor bump (times the quiet level), strongest in each metre", 2), ("feat", "", 3)]
        for i, (key, title, stretch) in enumerate(specs):
            axes = {"bottom": MetresAxis(orientation="bottom")} if key == "feat" else None
            p = self.gl.addPlot(row=i, col=0, axisItems=axes) if axes else self.gl.addPlot(row=i, col=0)
            p.setMenuEnabled(False)
            p.showGrid(x=True, y=True, alpha=0.18)
            p.setMouseEnabled(x=True, y=False)
            p.getAxis("left").setWidth(74)
            if title:
                p.setTitle(f"<span style='font-size:8pt;color:#444'>{title}</span>")
            if key != "feat":
                p.getAxis("bottom").setStyle(showValues=False)
            else:
                p.setLabel("bottom", "odometer (m from the start of the run)")
            self.gl.ci.layout.setRowStretchFactor(i, stretch)
            ln = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#666", width=1, style=Qt.DashLine))
            ln.setZValue(50)
            p.addItem(ln, ignoreBounds=True)
            ln.setVisible(False)
            self._lines.append(ln)
            fl = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#ff7f0e", width=2))
            fl.setZValue(40)
            p.addItem(fl, ignoreBounds=True)
            fl.setVisible(False)
            self._focus.append(fl)
            self.plots.append(p)
        self.p_speed, self.p_head, self.p_bump, self.p_feat = self.plots
        for p in self.plots[1:]:
            p.setXLink(self.p_speed)
        self.gl.scene().sigMouseMoved.connect(self._moved)
        self.gl.scene().sigMouseClicked.connect(self._clicked)
        self._message(None)

    # ------------------------------------------------------------------------------------------ run
    def set_run(self, run, store, pipebook):
        self.run, self.store, self.pipebook = run, store, pipebook
        self._scale, self._scale_note = 1.0, ""
        self.model = None
        self._dirty = True
        if self.isVisible():
            self.reload()
        else:
            self._message("")

    def set_pipebook(self, pipebook):
        if pipebook is not self.pipebook:
            self._scale, self._scale_note = 1.0, ""      # a different pipe book: its own scale
        self.pipebook = pipebook
        if self.model is not None:
            self._pipebook_changed()

    def _shared(self):
        """True while the Studio's own distance IS the odometer table.  Only then the pipe book of the data viewer, the marks
        table and Auto-match takes the odometer scale; with another distance method (anchors, an odometer column) their pipe
        book positions stay as they are and the scale is used on this map only."""
        d = getattr(self.main, "dist", None)
        return d is not None and getattr(d, "method", None) == "table"

    def sync_scale(self):
        """The distance method changed: give the shared pipe book the map's scale (or take it away) and redraw the viewer."""
        if self.pipebook is not None:
            self.pipebook.scale = self._scale if self._shared() else 1.0
            self.main.viewer.redraw()

    def showEvent(self, e):
        super().showEvent(e)
        if self._dirty and self.run is not None:
            self.reload()

    def _message(self, text):
        """Shows `text` instead of the map (None: a run is loaded and the map shows)."""
        self.gl.setVisible(text is None)
        if text is not None:
            self.lbl_info.setText(text or "No run open.")

    def reload(self):
        self._dirty = False
        if self.run is None:
            self._message("")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.model = RunModel.from_motion(self.run)
        except NotBuilt as e:
            self.model = None
            self._message(str(e))
            return
        except Exception as e:                                    # a broken data file must not take the window down
            log.exception("run model")
            self.model = None
            self._message(f"The run map could not be built: {e}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._message(None)
        self._draw()

    # ------------------------------------------------------------------------------------------ drawing
    def _clear_items(self):
        for p in self.plots:
            for it in list(p.items):
                if isinstance(it, pg.InfiniteLine) and (it in self._lines or it in self._focus):
                    continue
                p.removeItem(it)
        self._built_items = {}

    # the user's own bend marks are shown and hidden together with the turns found
    _BOX = {"marks_bends": "turns"}

    def _group(self, key, plot, item):
        plot.addItem(item)
        self._built_items.setdefault(key, []).append(item)
        item.setVisible(self.chk[self._BOX.get(key, key)].isChecked())

    def _show_group(self, box, on):
        for key, it_box in [(k, self._BOX.get(k, k)) for k in self._built_items]:
            if it_box == box:
                for it in self._built_items[key]:
                    it.setVisible(on)

    def _draw(self):
        m = self.model
        self._clear_items()
        total = m.total_m
        for p in self.plots:
            p.setLimits(xMin=-total * 0.02, xMax=total * 1.02)
        self.p_speed.setXRange(0, total, padding=0.01)

        # speed
        xs, secs, speed, _ = m.binned(5.0)
        top = max(4.0, float(np.percentile(speed[speed > 0], 99)) * 1.15) if (speed > 0).any() else 4.0
        c = pg.PlotCurveItem(np.r_[xs, xs[-1] + 5.0], np.minimum(speed, top), stepMode="center", fillLevel=0,
                             brush=pg.mkBrush(31, 119, 180, 90), pen=pg.mkPen("#1f77b4", width=1))
        self.p_speed.addItem(c)
        self.p_speed.setYRange(0, top, padding=0)
        self.p_speed.setLimits(yMin=0, yMax=top)
        for f in self.run.files:                                  # data log numbers along the top: every 10th log
            if f["n"] % 10 == 0:
                x = float(m.metres_at(f["offset"]))
                t = pg.TextItem(f"log {f['n']}", color="#8a8a8a", anchor=(0, 1))
                t.setFont(QFont("Arial", 7))
                t.setPos(x, top)
                self.p_speed.addItem(t)
                self.p_speed.addItem(pg.InfiniteLine(pos=x, angle=90, pen=pg.mkPen("#cfcfcf", width=1)), ignoreBounds=True)

        # heading
        s, dy, dp = m.heading12()
        self.p_head.addItem(pg.PlotCurveItem(s, np.clip(dy, -HEAD_CLIP, HEAD_CLIP), pen=pg.mkPen("#1f77b4", width=1.4), connect="finite"))
        self.p_head.addItem(pg.PlotCurveItem(s, np.clip(dp, -HEAD_CLIP, HEAD_CLIP), pen=pg.mkPen("#ff7f0e", width=1.4), connect="finite"))
        for y, st in ((6, Qt.DashLine), (-6, Qt.DashLine), (0, Qt.SolidLine)):
            self.p_head.addItem(pg.InfiniteLine(pos=y, angle=0, pen=pg.mkPen("#999", width=1, style=st)), ignoreBounds=True)
        self.p_head.setYRange(-HEAD_VIEW, HEAD_VIEW, padding=0)
        self.p_head.setLimits(yMin=-HEAD_VIEW, yMax=HEAD_VIEW)
        leg = pg.TextItem(html="<span style='color:#1f77b4'>&#9632; sideways (yaw)</span> &nbsp; "
                               "<span style='color:#ff7f0e'>&#9632; up / down (pitch)</span> &nbsp; "
                               "<span style='color:#888'>dashed: 6 deg</span>", anchor=(1, 0))
        leg.setFont(QFont("Arial", 8))
        self.p_head.addItem(leg)
        self._legend = leg
        self.p_head.sigXRangeChanged.connect(self._place_legend)

        # bumps
        bx, _, _, bb = m.binned(1.0)
        self.p_bump.addItem(pg.PlotCurveItem(np.r_[bx, bx[-1] + 1.0], np.minimum(bb, 30.0), stepMode="center", fillLevel=0,
                                             brush=pg.mkBrush(214, 98, 0, 110), pen=pg.mkPen("#d65f00", width=1)))
        self.p_bump.addItem(pg.InfiniteLine(pos=BUMP_LINE, angle=0, pen=pg.mkPen("#555", width=1, style=Qt.DashLine)), ignoreBounds=True)
        self.p_bump.setYRange(0, 16, padding=0)
        self.p_bump.setLimits(yMin=0, yMax=30)

        # features lane
        self.p_feat.setYRange(-0.7, 3.7, padding=0)
        self.p_feat.setLimits(yMin=-0.7, yMax=3.7)
        _ticks(self.p_feat, [(3, "weld marks"), (2, "turns found"), (1, "pipe book"), (0, "stops")])
        self._draw_marks()
        self._draw_turns_and_stops()
        self._draw_pipebook()
        self.sp_go.setMaximum(total)
        self._place_legend()
        if self.pipebook is not None:
            self._pipebook_changed()
        else:
            self._draw_pipebook()
            self._fill_info()
        self._fill_list()

    def _place_legend(self, *_):
        if self.model is None:
            return
        x0, x1 = self.p_head.viewRange()[0]
        self._legend.setPos(x1, HEAD_VIEW)

    def _draw_marks(self):
        """Weld marks coloured by the distance to the previous mark, and the user's bend marks."""
        for it in self._built_items.pop("welds", []):
            self.p_feat.removeItem(it)
        for it in self._built_items.pop("marks_bends", []):
            self.p_feat.removeItem(it)
        self.weld_rows = []
        m, st = self.model, self.store
        if st is None or m is None:
            return
        welds = sorted(st.of_type("GIRTH_WELD"), key=lambda w: w.counter)
        if welds:
            wc = np.array([w.counter for w in welds])
            wm = np.asarray(m.metres_at(wc), float)
            gaps = ev.weld_gaps(wm)
            cls = [ev.joint_class(None if g != g else float(g)) for g in gaps]
            self.weld_rows = [(int(c), float(x), None if g != g else float(g), k) for c, x, g, k in zip(wc, wm, gaps, cls)]
            brushes = [pg.mkPen(JOINT_COLOURS[k], width=2) for k in cls]
            sp = pg.ScatterPlotItem(x=wm, y=np.full(len(wm), 3.0), symbol="|", size=18, pen=brushes, brush=None)
            self._group("welds", self.p_feat, sp)
            ix = [i for i, k in enumerate(cls) if k == "gap"]
            if ix:
                xs, ys = [], []
                for i in ix:
                    xs += [wm[i - 1], wm[i]]
                    ys += [2.72, 2.72]
                self._group("welds", self.p_feat, pg.PlotDataItem(xs, ys, connect="pairs", pen=pg.mkPen(214, 39, 40, 120, width=5)))
        bm = [x for x in st.marks if x.is_bend]
        if bm:
            bx = np.asarray(m.metres_at([x.mid_counter for x in bm]), float)
            self._group("marks_bends", self.p_feat, pg.ScatterPlotItem(x=bx, y=np.full(len(bx), 2.45), symbol="d", size=13,
                                                                      pen=pg.mkPen("k", width=2), brush=pg.mkBrush("#ffffff")))
            for x, mk in zip(bx, bm):
                t = pg.TextItem(f"{mk.type.replace('BEND_', '')} (yours)", color="#000", anchor=(0.5, 1))
                t.setFont(QFont("Arial", 7))
                t.setPos(x, 2.9)
                self._group("marks_bends", self.p_feat, t)

    def _draw_turns_and_stops(self):
        m = self.model
        for it in self._built_items.pop("turns", []):
            self.p_feat.removeItem(it)
        for it in self._built_items.pop("stops", []):
            self.p_feat.removeItem(it)
        b = m.bends
        if b:
            xs = [e.metres for e in b]
            self._group("turns", self.p_feat, pg.ScatterPlotItem(
                x=xs, y=np.full(len(xs), 2.0), symbol="o", size=[13 if e.verdict in ("bend", "possible bend", "after a long stop") else 8 for e in b],
                pen=pg.mkPen("#333", width=1), brush=[pg.mkBrush(VERDICT_COLOURS[e.verdict]) for e in b]))
            for e in b:
                if e.verdict in ("bend", "possible bend", "after a long stop"):
                    t = pg.TextItem(f"{e.angle:+.0f}\u00b0", color=VERDICT_COLOURS[e.verdict] if e.verdict != "possible bend" else "#a07400",
                                    anchor=(0.5, 1.3 if e.plane == "yaw" else 0.0))
                    t.setFont(QFont("Arial", 8, QFont.Bold))
                    t.setPos(e.metres, 2.0)
                    self._group("turns", self.p_feat, t)
            # the same dots on the heading lane, so the turn and its number sit together
            hs = pg.ScatterPlotItem(x=xs, y=[float(np.clip(e.angle, -HEAD_VIEW + 1, HEAD_VIEW - 1)) for e in b], symbol="o", size=9,
                                    pen=pg.mkPen("#333", width=1), brush=[pg.mkBrush(VERDICT_COLOURS[e.verdict]) for e in b])
            self._group("turns", self.p_head, hs)
        st = m.stops
        if st:
            xs = [s.metres for s in st]
            sizes = [float(np.clip(6 + 3 * np.log2(max(s.seconds, 30.0) / 30.0), 6, 22)) for s in st]
            self._group("stops", self.p_feat, pg.ScatterPlotItem(x=xs, y=np.zeros(len(xs)), symbol="s", size=sizes,
                                                                 pen=pg.mkPen("#555", width=1), brush=pg.mkBrush(120, 120, 120, 170)))
            for s in st:
                if s.seconds >= 300:
                    t = pg.TextItem(_dur(s.seconds), color="#444", anchor=(0.5, 0.0))
                    t.setFont(QFont("Arial", 8))
                    t.setPos(s.metres, -0.25)
                    self._group("stops", self.p_feat, t)

    def _expected_bends(self):
        pb = self.pipebook
        if pb is None:
            return []
        out = []
        for b in pb.bends():
            s, e = (v * self._scale for v in pb.rel(b))
            if -20.0 <= (s + e) / 2 <= self.model.total_m + 20.0:
                out.append((b, s, e))
        return out

    def _draw_pipebook(self):
        for it in self._built_items.pop("pipebook", []):
            self.p_feat.removeItem(it)
        if self.model is None:
            return
        exp = self._expected_bends()
        groups = []
        for b, s, e in exp:
            reg = pg.LinearRegionItem((s, max(e, s + 0.5)), movable=False, brush=pg.mkBrush(31, 119, 180, 45),
                                      pen=pg.mkPen(31, 119, 180, 160, width=1))
            self._group("pipebook", self.p_feat, reg)
            if groups and s - groups[-1][-1][2] <= 30.0:
                groups[-1].append((b, s, e))
            else:
                groups.append([(b, s, e)])
        for gi, g in enumerate(groups):                           # pipe book bends close together get one label
            nums = ", ".join(b.ref.replace("PIPE ", "") for b, _, _ in g)
            degs = "+".join(b.text.replace(" deg bend", "") for b, _, _ in g)
            lab = pg.TextItem(f"pipe{'s' if len(g) > 1 else ''} {nums}: {degs}\u00b0", color="#1f5f99", anchor=(0.5, 0.0))
            lab.setFont(QFont("Arial", 7))
            lab.setPos((g[0][1] + g[-1][2]) / 2, 0.8 if gi % 2 == 0 else 0.35)      # every other label lower: they do not overlap
            self._group("pipebook", self.p_feat, lab)
        self.lbl_scale.setEnabled(self.pipebook is not None)
        self.sp_scale.setEnabled(self.pipebook is not None)
        self.btn_fit.setEnabled(self.pipebook is not None)

    def _pipebook_changed(self):
        """A pipe book was loaded or its scale changed: take the saved scale, or fit one, then redraw its lane."""
        pb = self.pipebook
        if pb is not None and self.model is not None:
            saved = (self.run.get("pipebook") or {}).get("scale")
            self.sp_scale.blockSignals(True)
            if saved:
                self._scale = float(saved)
                self._scale_note = "saved scale"
            elif self._scale == 1.0:
                self._fit(save=False)
            pb.scale = self._scale if self._shared() else 1.0
            self.sp_scale.setValue(self._scale)
            self.sp_scale.blockSignals(False)
        self._draw_pipebook()
        self._fill_info()
        self.main.viewer.redraw()

    def _fit(self, save):
        pb = self.pipebook
        found = [e.metres for e in self.model.bends if e.verdict in ("bend", "possible bend", "after a long stop") and e.metres > 100]
        exp = [(b.start_m + b.end_m) / 2 - pb.launcher_at_m for b in pb.bends()]
        r = ev.fit_scale(exp, found)
        if r is None:
            self._scale_note = "no turns to fit to"
            return
        sc, mean_d, hit, n = r
        self._scale = sc
        if self._shared():
            pb.scale = sc
        self._scale_note = f"fitted: {hit} of {n} pipe book bends within 15 m of a turn found (mean {mean_d:.0f} m)"
        self.sp_scale.blockSignals(True)
        self.sp_scale.setValue(sc)
        self.sp_scale.blockSignals(False)
        if save:
            self._save_scale()

    def fit_scale(self):
        if self.pipebook is None or self.model is None:
            return
        self._fit(save=True)
        self._pipebook_changed_after_scale()

    def refresh_marks(self):
        """The marks changed (a mark was added, moved or deleted): draw the weld and bend marks and the lists again."""
        if self.model is not None:
            self._draw_marks()
            self._fill_info()
            self._fill_list()

    def _scale_edited(self, v):
        if self.pipebook is None:
            return
        self._scale = float(v)
        if self._shared():
            self.pipebook.scale = self._scale
        self._scale_note = "set by hand"
        self._save_scale()
        self._pipebook_changed_after_scale()

    def _pipebook_changed_after_scale(self):
        self._draw_pipebook()
        self._fill_info()
        self.main.viewer.redraw()

    def _save_scale(self):
        pbm = dict(self.run.get("pipebook") or {})
        pbm["scale"] = float(self._scale)
        self.run.set("pipebook", pbm)

    # ------------------------------------------------------------------------------------------ texts and list
    def _fill_info(self):
        m = self.model
        txt = f"<b>{m.name}</b>: {m.summary()}."
        rows = self.weld_rows
        if rows:
            cnt = {k: sum(1 for r in rows if r[3] == k) for k in JOINT_COLOURS}
            txt += (f"  {len(rows)} weld marks: {cnt['pipe']} one pipe apart (10 to 14 m), {cnt['close']} closer than 8 m, "
                    f"{cnt['short']} between 8 and 10 m, {cnt['long']} between 14 and 18 m, {cnt['gap']} after a gap of 18 m or more.")
        if self.pipebook is not None:
            exp = self._expected_bends()
            txt += f"  Pipe book: {len(exp)} bends in this run at scale {self._scale:.3f} ({self._scale_note or 'default'})."
        self.lbl_info.setText(txt)

    def _fill_list(self, *_):
        m = self.model
        if m is None:
            return
        which = self.cmb_list.currentIndex()
        self._rows = []
        t = self.tbl
        t.setRowCount(0)
        if which == 0:
            heads = ["Metres", "Log", "What", "Angle", "Direction"]
            data = [(e.metres, e.counter, [f"{e.metres:,.1f}", str(e.log), e.verdict, f"{e.angle:+.1f}\u00b0",
                                           "sideways" if e.plane == "yaw" else "up / down"], VERDICT_COLOURS[e.verdict], e.note) for e in m.bends]
        elif which == 1:
            heads = ["Metres", "Log", "Stopped for", "Pieces", "Longest"]
            data = [(s.metres, s.counter, [f"{s.metres:,.1f}", str(s.log), _dur(s.seconds), str(s.pieces), _dur(s.longest)],
                     "#b5b5b5", f"Stood still at {s.metres:,.1f} m for {_dur(s.seconds)}, in {s.pieces} piece(s).") for s in m.stops]
        else:
            heads = ["Metres", "Log", "Spacing", "To previous", ""]
            data = []
            for c, x, g, k in self.weld_rows:
                if k in ("close", "short", "long", "gap"):
                    data.append((x, c, [f"{x:,.1f}", str(m.log_at(c)), k, "" if g is None else f"{g:.1f} m", ""], JOINT_COLOURS[k], JOINT_TEXT[k]))
        t.setColumnCount(len(heads))
        t.setHorizontalHeaderLabels(heads)
        for x, c, cells, colour, note in data:
            i = t.rowCount()
            t.insertRow(i)
            for j, v in enumerate(cells):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, note)
                if j == 2:
                    q = QColor(colour)
                    q.setAlpha(70)
                    it.setBackground(q)
                t.setItem(i, j, it)
            self._rows.append((int(c), float(x)))
        t.resizeColumnsToContents()
        self.lbl_row.setText("")

    # ------------------------------------------------------------------------------------------ interaction
    def centre(self, metres, half=60.0):
        self.p_speed.setXRange(metres - half, metres + half, padding=0)
        for fl in self._focus:
            fl.setPos(metres)
            fl.setVisible(True)
        self.sp_go.blockSignals(True)
        self.sp_go.setValue(max(0.0, metres))
        self.sp_go.blockSignals(False)

    def open_at(self, metres):
        if self.model is not None:
            self.main.open_in_viewer(self.model.counter_at(metres))

    def _row_clicked(self, r, c):
        if 0 <= r < len(self._rows):
            self.centre(self._rows[r][1], 60.0)
            it = self.tbl.item(r, 0)
            self.lbl_row.setText(it.data(Qt.UserRole) or "")

    def _row_opened(self, r, c):
        if 0 <= r < len(self._rows):
            self.main.open_in_viewer(self._rows[r][0])

    def _plot_at(self, pos):
        for p in self.plots:
            if p.vb.sceneBoundingRect().contains(pos):
                return p
        return None

    def _moved(self, pos):
        m = self.model
        p = self._plot_at(pos)
        if m is None or p is None:
            return
        x = p.vb.mapSceneToView(pos).x()
        for ln in self._lines:
            ln.setPos(x)
            ln.setVisible(True)
        c = m.counter_at(max(0.0, x))
        secs = c / m.rate
        txt = f"{x:9,.1f} m | COUNTER {c:>11,} | data log {m.log_at(c):>3} | {int(secs // 3600)}:{int(secs % 3600 // 60):02d}:{int(secs % 60):02d} into the run"
        s, dy, dp = self._head_cache()
        if len(s):
            j = int(np.clip(np.searchsorted(s, x), 0, len(s) - 1))
            if dy[j] == dy[j]:
                txt += f" | turn within 12 m: sideways {dy[j]:+5.1f}\u00b0, up/down {dp[j]:+5.1f}\u00b0"
        self.lbl_read.setText(txt)

    def _head_cache(self):
        if getattr(self, "_hc", None) is None or self._hc_model is not self.model:
            self._hc, self._hc_model = self.model.heading12(), self.model
        return self._hc

    def _clicked(self, ev_):
        if ev_.double() and self.model is not None:
            p = self._plot_at(ev_.scenePos())
            if p is not None:
                self.open_at(max(0.0, p.vb.mapSceneToView(ev_.scenePos()).x()))


def _dur(sec):
    return f"{sec:.0f} s" if sec < 120 else f"{sec / 60:.1f} min" if sec < 7200 else f"{sec / 3600:.1f} h"
