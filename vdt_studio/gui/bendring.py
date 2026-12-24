"""2D bend view, the panel at the right of the Data viewer: a ring with all the working sensors that follows the pointer.

Every working sensor is a dot on a circle (the pipe wall, seen along the pipe, in the tool's own ring order).  A bar pointing
inwards is an arm pressed closed, a bar pointing outwards an arm open outwards - each against that sensor's own level in
the pipe 20 to 60 m before and after (see processing/bendfield.py).  In a bend about half of the arms should close and half
should open.  Which direction of the counts means closed is a setting (default: counts up = closed, because at the girth
welds the counts go up on every sensor).
"""
from __future__ import annotations

import logging
import re

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QCheckBox, QComboBox, QFrame, QLabel, QSizePolicy, QVBoxLayout

from ..processing.bendfield import CLOSED, INSIDE, NODATA, OPEN, QUIET, REF, STOP, Z, BendField

log = logging.getLogger("vdt.bendring")
C_CLOSED, C_OPEN, C_QUIET = "#d95f02", "#1b6ca8", "#8a8a8a"
STATE_WORDS = {CLOSED: "pressed closed", OPEN: "open outwards", QUIET: "quiet", STOP: "on its end stop",
               NODATA: "no value to compare here"}
IMU_NEAR = 25.0          # metres: an IMU event this close to the pointer is named in the readout
SKIP_STOP_S = 300.0      # after a stop this long the sensors are not themselves for a while: left out of the lean list
PLANES = {"yaw": "sideways", "pitch": "up or down"}


class RingUnavailable(Exception):
    """The ring cannot be built for this run; the message tells the user why."""


class RingModel:
    """The sensor field of a run, its IMU events and what is needed to name places."""

    def __init__(self, field, used, ring, events, stops, note, locate):
        self.field, self.used, self.ring = field, list(used), list(ring)
        self.events, self.stops, self.note, self.locate = events, list(stops or []), note, locate

    def skip_zones(self):
        end = self.field.nb * self.field.step
        zones = [(0.0, 15.0), (end - 15.0, end)]
        zones += [(s.metres - 40.0, s.metres + 130.0) for s in self.stops if s.seconds >= SKIP_STOP_S]
        return zones

    def nearest_event(self, metres, within=IMU_NEAR):
        if not self.events:
            return None
        e = min(self.events, key=lambda e: abs(e.metres - metres))
        return e if abs(e.metres - metres) <= within else None


def build_model(run, odo=None, dist=None) -> RingModel:
    prof = run.profile
    ring = list(prof.sensors)
    used = [s for s in ring if s in run.columns and s not in prof.not_used]
    if len(used) < 10:
        raise RingUnavailable("The 2D bend view needs at least 10 working sensors.")
    need = list(used)
    if odo is None and dist is not None and dist.available:
        need += list(dist.needed_columns())
    ov = run.overview(need)
    counter = ov["COUNTER"].to_numpy()
    if odo is not None:
        metres = np.asarray(odo.at(counter), float)
    elif dist is not None and dist.available:
        metres = np.asarray(dist.distance_m(ov), float)
    else:
        raise RingUnavailable("The 2D bend view compares each sensor with the pipe before and after it, so it needs a "
                              "distance: open the Tool motion tab and press Build, or set a distance method.")
    rate = float(prof.raw.get("sample_rate_hz") or 1500)
    step = float(prof.run_opts.get("overview_step", 40))
    try:
        field = BendField(counter, metres, ov[used].to_numpy(np.float32), [ring.index(s) for s in used], step / rate, len(ring))
    except ValueError as e:
        raise RingUnavailable(f"The 2D bend view could not use the distance of this run ({e}).")
    events, stops, note = None, [], ""
    try:
        from ..model.runmodel import RunModel
        model = RunModel.from_motion(run)
        events, stops = list(model.bends), list(model.stops)
    except Exception as e:                                          # the sensor part works without the IMU events
        note = ("The IMU bends need the Tool motion data: open the Tool motion tab and press Build."
                if type(e).__name__ == "NotBuilt" else f"The IMU bends could not be read ({e}).")
        log.warning("bend ring without IMU events: %s", e)

    def locate(m):
        return run.locate(field.counter_at(m))[0]
    return RingModel(field, used, ring, events, stops, note, locate)


def safe_build(run, odo=None, dist=None):
    """(RingModel, "") or (None, the sentence for the panel): never raises, so it can run on a helper thread."""
    try:
        return build_model(run, odo, dist), ""
    except RingUnavailable as e:
        return None, str(e)
    except Exception:
        log.exception("2D bend view could not be prepared")
        return None, "The 2D bend view could not be prepared for this run (details are in the log file)."


def _bar_segments(r0, r1, sin, cos):
    x = np.empty(2 * len(sin)); y = np.empty(2 * len(sin))
    x[0::2], x[1::2] = r0 * sin, r1 * sin
    y[0::2], y[1::2] = r0 * cos, r1 * cos
    return x, y


class _Square(pg.PlotWidget):
    """A plot that is as tall as it is wide (the ring is a circle)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        sp = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return w

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(280, 280)


class BendRing(QFrame):
    jump = Signal(float)                # odometer metres picked from one of the lists

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.StyledPanel)
        self.model = None
        self.up_closed = True
        self.last = {}
        self._bin = None
        self._where = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(3)
        t = QLabel("<b>2D bend view</b> - all 30 sensors")
        lay.addWidget(t)
        self.pw = _Square(background="w")
        p = self.pw.getPlotItem()
        for a in ("left", "bottom"):
            p.hideAxis(a)
        p.hideButtons()
        p.setMenuEnabled(False)
        p.setMouseEnabled(False, False)
        p.setAspectLocked(True)
        p.setXRange(-1.75, 1.75, padding=0)
        p.setYRange(-1.75, 1.75, padding=0)
        self.pw.setMinimumSize(230, 230)
        self.setMinimumWidth(300)
        self.setMaximumWidth(460)
        lay.addWidget(self.pw)
        key = QLabel("<span style='color:%s'>&#9632;</span> pressed closed (bar in) &nbsp; "
                     "<span style='color:%s'>&#9632;</span> open outwards (bar out)<br>"
                     "<span style='color:%s'>&#9679;</span> quiet &nbsp; &#9675; on its end stop &nbsp; &middot; not used<br>"
                     "Point at a dot to see which sensor it is." % (C_CLOSED, C_OPEN, C_QUIET))
        key.setWordWrap(True)
        key.setStyleSheet("font-size:10px; color:#444;")
        key.setToolTip(f"A sensor counts as moved when its level over the {INSIDE:g} m each side of the pointer differs from its own "
                       f"level {REF[0]:g} to {REF[1]:g} m before and after by more than {Z:g} times its usual scatter.\n"
                       "A weld bead (a few samples) or a slow drift of the whole run does not count.\n"
                       "A sensor on its low end stop can only report closing, so it is drawn hollow and not counted.")
        lay.addWidget(key)
        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        self.lbl.setTextFormat(Qt.RichText)
        self.lbl.setMinimumHeight(96)
        lay.addWidget(self.lbl)
        self.cmb_imu = QComboBox()
        self.cmb_lean = QComboBox()
        for c in (self.cmb_imu, self.cmb_lean):
            c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(18)
            c.view().setMinimumWidth(420)
            c.setVisible(False)
            lay.addWidget(c)
            c.activated.connect(lambda i, c=c: self._picked(c, i))
        self.chk = QCheckBox("Counts up = pressed closed")
        self.chk.setChecked(True)
        self.chk.setToolTip("At your girth welds the counts go up on every sensor, so up is taken as closed.\n"
                            "Untick if on your tool the counts go down when an arm is pressed closed.")
        self.chk.toggled.connect(self._polarity)
        lay.addWidget(self.chk)
        lay.addStretch(1)
        self._static()
        self.clear("Open a run to see the sensors.")

    # ------------------------------------------------------------------------------------------ drawing
    def _static(self):
        p = self.pw.getPlotItem()
        t = np.linspace(0, 2 * np.pi, 160)
        p.plot(np.sin(t), np.cos(t), pen=pg.mkPen("#666", width=1.5))
        p.plot(0.55 * np.sin(t), 0.55 * np.cos(t), pen=pg.mkPen("#ddd", width=1, style=Qt.DotLine))
        self.c_closed = pg.PlotCurveItem(pen=pg.mkPen(C_CLOSED, width=5), connect="pairs")
        self.c_open = pg.PlotCurveItem(pen=pg.mkPen(C_OPEN, width=5), connect="pairs")
        self.arrow = pg.PlotCurveItem(pen=pg.mkPen("#222", width=3), connect="finite")
        # One brush and pen per state, made once: pyqtgraph caches a dot's picture by the identity of its pen and brush, so new
        # ones on every update meant 30 dots painted again each time (4 ms a pointer step, 1 ms now).
        self._styles = {CLOSED: (pg.mkBrush(C_CLOSED), pg.mkPen("#fff", width=0.5)),
                        OPEN: (pg.mkBrush(C_OPEN), pg.mkPen("#fff", width=0.5)),
                        QUIET: (pg.mkBrush(C_QUIET), pg.mkPen("#fff", width=0.5)),
                        STOP: (pg.mkBrush("w"), pg.mkPen("#777", width=1.5)),
                        NODATA: (pg.mkBrush("w"), pg.mkPen("#d0d0d0", width=1.5))}
        self._tipinfo = None
        self.dots = pg.ScatterPlotItem(size=9, hoverable=True, tip=self._tip)
        self.unused = pg.ScatterPlotItem(size=3, pen=None, brush=pg.mkBrush("#c8c8c8"))
        for it in (self.unused, self.c_closed, self.c_open, self.arrow, self.dots):
            p.addItem(it)
        self._labels = []

    def _arm_labels(self):
        p = self.pw.getPlotItem()
        for it in self._labels:
            p.removeItem(it)
        self._labels = []
        ring = self.model.ring if self.model else []
        n = max(1, len(ring))
        arms = {}
        for j, name in enumerate(ring):
            m = re.match(r"(F\d+)", name)
            if m:
                arms.setdefault(m.group(1), []).append(j)
        used = set(self.model.used) if self.model else set()
        for arm, slots in arms.items():
            a = np.deg2rad(np.mean([(j + 0.5) * 360.0 / n for j in slots]))
            live = any(ring[j] in used for j in slots)
            lab = pg.TextItem(arm, color="#333" if live else "#bbb", anchor=(0.5, 0.5))
            lab.setFont(QFont("Arial", 8))
            lab.setPos(1.45 * np.sin(a), 1.45 * np.cos(a))
            p.addItem(lab)
            self._labels.append(lab)

    def _draw_idle(self):
        """All the working sensors in grey, before the pointer has been on the chart."""
        m = self.model
        n = len(m.ring)
        slot = np.array([m.ring.index(s) for s in m.used])
        a = np.deg2rad((slot + 0.5) * 360.0 / n)
        for c in (self.c_closed, self.c_open, self.arrow):
            c.setData([], [])
        self.dots.setData(x=np.sin(a), y=np.cos(a), data=[f"{nm}  (ring slot {sl})" for nm, sl in zip(m.used, slot)],
                          brush=[self._styles[QUIET][0]] * len(slot), pen=[self._styles[QUIET][1]] * len(slot), size=9)

    def clear(self, text):
        self.lbl.setText(text)
        self.last = {}
        self._bin = None
        self._tipinfo = None
        for c in (self.c_closed, self.c_open, self.arrow):
            c.setData([], [])
        self.dots.setData([], [])
        self.unused.setData([], [])
        for c in (self.cmb_imu, self.cmb_lean):
            c.setVisible(False)

    def set_model(self, model):
        self.model = model
        self._arm_labels()
        n = len(model.ring)
        used_slots = {model.ring.index(s) for s in model.used}
        un = np.array([j for j in range(n) if j not in used_slots], int)
        a = np.deg2rad((un + 0.5) * 360.0 / n)
        self.unused.setData(np.sin(a), np.cos(a))
        self.lbl.setText("Move the pointer over the sensor chart.")
        self._draw_idle()
        self._fill_lists()

    # ------------------------------------------------------------------------------------------ the two lists
    def _fill_lists(self):
        m = self.model
        if m is None:
            return
        f = m.field
        self.cmb_imu.clear()
        if m.events is not None:
            bends = [e for e in m.events if e.verdict in ("bend", "possible bend")]
            rows, half = [], 0
            for e in sorted(bends, key=lambda e: e.metres):
                bm, nc, no, ok = f.best_near(e.metres, up_is_closed=self.up_closed)
                half += ok
                rows.append((f"{e.metres:,.0f} m, log {m.locate(e.metres)}: {e.verdict} {abs(e.angle):.0f} deg - "
                             f"{nc} closed / {no} open{'  (half and half)' if ok else ''}", bm))
            self.cmb_imu.addItem(f"IMU bends ({len(rows)}): half and half at {half}", None)
            for text, bm in rows:
                self.cmb_imu.addItem(text, bm)
            self.cmb_imu.setVisible(bool(rows))
        else:
            self.cmb_imu.setVisible(False)
        self.cmb_lean.clear()
        places = f.lean_places(15, skip=m.skip_zones())
        self.cmb_lean.addItem(f"Strongest lean (top {len(places)})", None)
        for pm, pct in places:
            nc, no = f.split_at(pm, self.up_closed)
            e = m.nearest_event(pm, 20.0)
            tag = f" - IMU: {e.verdict}" if e is not None else ""
            self.cmb_lean.addItem(f"{pm:,.0f} m, log {m.locate(pm)}: more than {pct:.0f} % of the run, {nc} closed / {no} open{tag}", pm)
        self.cmb_lean.setVisible(bool(places))

    def _picked(self, combo, i):
        m = combo.itemData(i)
        if m is not None:
            self.jump.emit(float(m))

    def _polarity(self, on):
        self.up_closed = bool(on)
        self._fill_lists()
        if self._bin is not None:
            self._draw(self._bin)

    # ------------------------------------------------------------------------------------------ the pointer
    def show_counter(self, counter, where=""):
        if self.model is None:
            return
        self._where = where
        self.show_metres(self.model.field.metres_at(counter))

    def show_metres(self, metres):
        if self.model is None:
            return
        i = self.model.field.bin_of(metres)
        if i != self._bin:
            self._draw(i)

    def _draw(self, i):
        m = self.model
        f = m.field
        self._bin = i
        dev, st, thr = f.states(i, self.up_closed)
        n = len(m.ring)
        slot = f.ring_idx
        a = np.deg2rad((slot + 0.5) * 360.0 / n)
        s, c = np.sin(a), np.cos(a)
        length = np.clip(np.abs(dev) / f.scale, 0.0, 1.0) * 0.45 + 0.06
        cl, op = st == CLOSED, st == OPEN
        self.c_closed.setData(*_bar_segments(1.0, 1.0 - length[cl], s[cl], c[cl])) if cl.any() else self.c_closed.setData([], [])
        self.c_open.setData(*_bar_segments(1.0, 1.0 + length[op], s[op], c[op])) if op.any() else self.c_open.setData([], [])
        self._tipinfo = (st, dev, f.noise[i], slot)                      # the hover text is made when a dot is hovered
        self.dots.setData(x=s, y=c, data=list(range(len(st))), brush=[self._styles[int(v)][0] for v in st],
                          pen=[self._styles[int(v)][1] for v in st], size=9)
        # the lean arrow: the side of the ring whose arms are pressed in the most
        lean = f.lean[i]
        v = f.lean_vector(i, self.up_closed)
        if np.isfinite(lean) and f.valid[i] and lean >= 0.5:
            u = v / max(np.hypot(*v), 1e-9)
            tip = u * min(0.25 + lean / 8.0, 0.8)
            perp = np.array([-u[1], u[0]])
            h1, h2 = tip - 0.14 * u + 0.08 * perp, tip - 0.14 * u - 0.08 * perp
            self.arrow.setData([0, tip[0], np.nan, tip[0], h1[0], np.nan, tip[0], h2[0]],
                               [0, tip[1], np.nan, tip[1], h1[1], np.nan, tip[1], h2[1]])
        else:
            self.arrow.setData([], [])
        self._readout(i, st, lean)

    def _tip(self, x, y, data):
        """Hover text of a dot: a text (the resting picture) or the index of a sensor of the picture drawn last."""
        if isinstance(data, str) or self._tipinfo is None or self.model is None:
            return data if isinstance(data, str) else ""
        st, dev, noise, slot = self._tipinfo
        try:
            k = int(data)
        except (TypeError, ValueError):
            return ""
        if not 0 <= k < len(st) or k >= len(self.model.used):
            return ""
        return (f"{self.model.used[k]}  (ring slot {slot[k]})\n{STATE_WORDS[int(st[k])]}\n"
                f"deviation {dev[k]:+,.0f} counts (usual scatter {noise[k]:,.0f})")

    def _readout(self, i, st, lean):
        m, f = self.model, self.model.field
        metres = f.metres_of_bin(i)
        nc, no, nq, ns = int((st == CLOSED).sum()), int((st == OPEN).sum()), int((st == QUIET).sum()), int((st == STOP).sum())
        nn = int((st == NODATA).sum())
        head = f"<b>{metres:,.1f} m</b>, data log {m.locate(metres)}"
        if self._where:
            head += f" ({self._where})"
        lines = [head,
                 f"<span style='color:{C_CLOSED}'>&#9632; {nc} pressed closed</span>, "
                 f"<span style='color:{C_OPEN}'>&#9632; {no} open outwards</span>, {nq} quiet, "
                 f"{ns} on the end stop{f', {nn} without a value' if nn else ''} (of {len(st)})."]
        half_all = f.half_share(self.up_closed)
        if f.still[i]:
            lines.append(f"The tool stood still here ({f.dwell[i]:.0f} s in this {f.step:g} m). A sensor is compared with the pipe "
                         "before and after, so there is nothing to compare at a standstill.")
        elif nn == len(st):
            lines.append("No sensor values at this distance (no rows were logged here).")
        elif not f.valid[i]:
            lines.append("Too few working sensors here to judge.")
        else:
            half = bool(f.is_half(nc, no))
            lines.append(("<b>Half closed, half open here.</b>" if half else "Not half and half.") +
                         f" That split is found at {half_all:.1f} % of this run's pipe.")
            if np.isfinite(lean):
                lines.append(f"Lean to one side: more than {f.lean_percent(i):.0f} % of this run's pipe (arrow = side pressed in most).")
        e = m.nearest_event(metres)
        if m.events is None:
            lines.append(f"<i>{m.note}</i>")
        elif e is not None:
            lines.append(f"IMU: {e.verdict}, {abs(e.angle):.0f} deg {PLANES.get(e.plane, e.plane)}, {abs(e.metres - metres):.1f} m away.")
        else:
            lines.append(f"IMU: no turn found within {IMU_NEAR:.0f} m.")
        self.lbl.setText("<br>".join(lines))
        self.last = {"metres": metres, "closed": nc, "open": no, "quiet": nq, "stop": ns, "nodata": nn,
                     "half": bool(f.valid[i] and f.is_half(nc, no)), "lean_pct": f.lean_percent(i)}
