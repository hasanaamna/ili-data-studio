"""Main window of VDT ILI Data Studio."""
from __future__ import annotations

import json
import logging
import os
import shutil

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDockWidget, QFileDialog, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from .. import APP_NAME, COMPANY, __version__
from ..features.marks import FEATURE_TYPES, MarkStore
from ..features.pipebook import Pipebook
from ..processing.distance import DistanceModel
from ..storage.run import Run
from . import dialogs
from .motion_tab import MotionTab
from .runmap_tab import OPEN_SPAN, RunMapTab
from .viewer import Viewer

log = logging.getLogger("vdt.gui")
RES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "resources")


class MarksPanel(QWidget):
    COLS = ["Type", "Data log", "Raw counter", "Distance m", "Clock", "Pipe book ref", "PB m", "Comment"]

    def __init__(self, main):
        super().__init__()
        self.main = main
        lay = QVBoxLayout(self)
        r = QHBoxLayout()
        self.cmb_type = QComboBox(); self.cmb_type.addItems(FEATURE_TYPES); self.cmb_type.setCurrentText("BEND_FIELD")
        self.ed_comment = QLineEdit(); self.ed_comment.setPlaceholderText("comment for the next mark")
        r.addWidget(QLabel("Feature:")); r.addWidget(self.cmb_type, 1)
        lay.addLayout(r)
        lay.addWidget(self.ed_comment)
        lay.addWidget(QLabel("Mark mode (M) + click on the chart. Bends, casings and sleeves take a start and an "
                             "end click. Drag a mark line to move it. Ctrl+Z undoes."))
        lay.itemAt(lay.count() - 1).widget().setWordWrap(True)
        self.tbl = QTableWidget(0, len(self.COLS))
        self.tbl.setHorizontalHeaderLabels(self.COLS)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.verticalHeader().setVisible(False)
        lay.addWidget(self.tbl, 1)
        rb = QHBoxLayout()
        for txt, fn in (("Go to", self.goto), ("Delete", self.delete), ("Auto-match bends", self.auto_match),
                        ("Undo", lambda: self.main.viewer.undo())):
            b = QPushButton(txt); b.clicked.connect(fn); rb.addWidget(b)
        lay.addLayout(rb)
        self.tbl.cellDoubleClicked.connect(lambda r, c: self.goto() if c in (1, 2, 3) else None)
        self.tbl.itemChanged.connect(self._edited)
        self._filling = False

    def refresh(self):
        st = self.main.store
        self._filling = True
        self.tbl.setRowCount(0)
        if st is not None:
            dist = self.main.dist
            for m in st.marks:
                i = self.tbl.rowCount(); self.tbl.insertRow(i)
                n, rc = self.main.run.locate(m.counter)
                d = dist.at_counter(m.mid_counter) if dist and dist.available else float("nan")
                vals = [m.type, str(n), f"{rc:,}" + (f" (+{m.counter_end - m.counter:,})" if m.counter_end else ""),
                        "" if d != d else f"{d:,.2f}", m.clock, m.pipebook_ref,
                        "" if m.pipebook_m is None else f"{m.pipebook_m:.2f}", m.comment]
                for j, v in enumerate(vals):
                    it = QTableWidgetItem(v)
                    it.setData(Qt.UserRole, m.id)
                    if j in (1, 2, 3):
                        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                    self.tbl.setItem(i, j, it)
        self.tbl.resizeColumnsToContents()
        self._filling = False

    def _sel_id(self):
        r = self.tbl.currentRow()
        it = self.tbl.item(r, 0) if r >= 0 else None
        return it.data(Qt.UserRole) if it else None

    def _edited(self, it):
        if self._filling:
            return
        mid = it.data(Qt.UserRole)
        col = self.COLS[it.column()]
        v = it.text().strip()
        st, pb = self.main.store, self.main.pipebook
        if col == "Type":
            v = v.upper()
            if v not in FEATURE_TYPES:
                QMessageBox.warning(self, "Type", "Use one of:\n" + ", ".join(FEATURE_TYPES)); self.refresh(); return
            st.update(mid, type=v)
        elif col == "Clock":
            st.update(mid, clock=v)
        elif col == "Comment":
            st.update(mid, comment=v)
        elif col == "Pipe book ref":
            kw = {"pipebook_ref": v}
            if v and pb is not None:
                item = pb.find(v)
                if item is None:
                    QMessageBox.information(self, "Pipe book", f"'{v}' is not in the pipe book; only the text is kept.")
                else:
                    s, e = pb.rel(item)
                    kw["pipebook_m"] = round((s + e) / 2, 3)
            if not v:
                kw["pipebook_m"] = None
            st.update(mid, **kw)
        elif col == "PB m":
            try:
                st.update(mid, pipebook_m=float(v) if v else None)
            except ValueError:
                QMessageBox.warning(self, "PB m", "Enter metres from the launcher, e.g. 1234.5")
        self.main.marks_changed()

    def goto(self):
        mid = self._sel_id()
        m = next((x for x in self.main.store.marks if x.id == mid), None) if mid else None
        if m:
            self.main.viewer.goto_counter(m.mid_counter, max(3000, (m.counter_end or m.counter) - m.counter))

    def delete(self):
        mid = self._sel_id()
        if mid:
            self.main.store.remove(mid)
            self.main.marks_changed()

    def auto_match(self):
        """Match bend marks to pipe book bends (nearest by distance, or in order without distance)."""
        st, pb, dist = self.main.store, self.main.pipebook, self.main.dist
        if pb is None:
            QMessageBox.information(self, "Auto-match", "Load a pipe book first (File > Load pipe book)."); return
        bends = [m for m in st.bends()]
        pbb = pb.bends()
        if not bends or not pbb:
            QMessageBox.information(self, "Auto-match", "Needs bend marks and pipe book bends."); return
        used, n, updates = set(), 0, []
        for m in bends:
            if dist.available:
                d = dist.at_counter(m.mid_counter)
                cand = sorted(((abs((sum(pb.odo_rel(b)) / 2) - d), b) for b in pbb if b.ref not in used), key=lambda t: t[0])
                if not cand or cand[0][0] > 300:
                    continue
                b = cand[0][1]
            else:
                rest = [b for b in pbb if b.ref not in used]
                if not rest:
                    break
                b = rest[0]
            used.add(b.ref)
            s, e = pb.rel(b)
            updates.append((m.id, {"pipebook_ref": b.ref, "pipebook_m": round((s + e) / 2, 3)}))
            n += 1
        st.update_many(updates)                                  # one save and one undo step for all the matches
        self.main.marks_changed()
        QMessageBox.information(self, "Auto-match", f"{n} of {len(bends)} bend marks matched. Check them in the "
                                "table, then Tools > Distance calibration > Rebuild from marks.")


class MainWindow(QMainWindow):
    def __init__(self, open_path=None):
        """open_path: the run folder to open (the one named on the command line); without it the last run is reopened."""
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{__version__}")
        self.resize(1500, 920)
        self.settings = QSettings("VDT", "ILI Data Studio")
        self.run = self.store = self.dist = self.pipebook = None
        self.viewer = Viewer(self)
        self.motion = MotionTab(self)
        self.runmap = RunMapTab(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.runmap, "Run map")
        self.tabs.addTab(self.viewer, "Data viewer")
        self.tabs.addTab(self.motion, "Tool motion (2D / 3D)")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)
        self._dock_state = (True, True)
        self.viewer.status.connect(lambda t: self.statusBar().showMessage(t))
        self.viewer.marks_changed.connect(self.marks_changed)
        # the 2D bend view remembers its two choices between sessions
        self.viewer.ring.chk.setChecked(self.settings.value("bend_ring/up_closed", True, type=bool))
        self.viewer.btn_ring.setChecked(self.settings.value("bend_ring/shown", True, type=bool))
        self.viewer.ring.chk.toggled.connect(lambda on: self.settings.setValue("bend_ring/up_closed", bool(on)))
        self.viewer.btn_ring.toggled.connect(lambda on: self.settings.setValue("bend_ring/shown", bool(on)))
        # docks
        self.d_disp = QDockWidget("Display", self)
        self.d_disp.setWidget(self.viewer.display_panel())
        self.addDockWidget(Qt.LeftDockWidgetArea, self.d_disp)
        self.marks = MarksPanel(self)
        self.d_marks = QDockWidget("Features / marks", self)
        self.d_marks.setWidget(self.marks)
        self.addDockWidget(Qt.RightDockWidgetArea, self.d_marks)
        self.viewer.mark_type_getter = self.marks.cmb_type.currentText
        self.viewer.mark_comment_getter = self.marks.ed_comment.text
        self.info = QLabel("No run open. File > Import raw data… or File > Open run…")
        self.statusBar().addPermanentWidget(self.info)
        self._menus()
        self._tab_changed(self.tabs.currentIndex())              # the first tab is the whole-window Run map
        first = open_path or self.settings.value("last_run", "")
        if first and os.path.exists(os.path.join(first, "run.json")):
            try:
                self.open_run(first)
            except Exception as e:
                log.warning("could not open the run at start: %s", e)
        elif open_path:
            log.warning("run folder from the command line has no run.json: %s", open_path)

    # ------------------------------------------------------------------ menus
    def _menus(self):
        mb = self.menuBar()

        def act(menu, text, fn, key=None):
            a = QAction(text, self)
            if key:
                a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            menu.addAction(a)
            return a

        m = mb.addMenu("&File")
        act(m, "Import raw data (stitch)…", self.import_data, "Ctrl+I")
        act(m, "Open run…", self.open_run_dialog, "Ctrl+O")
        act(m, "Re-index run (after adding files)", self.reindex)
        m.addSeparator()
        act(m, "Load pipe book CSV…", self.load_pipebook)
        act(m, "Export…", self.export, "Ctrl+E")
        act(m, "Backup marks (JSON)…", self.backup_marks)
        act(m, "Restore marks (JSON)…", self.restore_marks)
        m.addSeparator()
        act(m, "Exit", self.close, "Ctrl+Q")
        v = mb.addMenu("&View")
        act(v, "Run map (whole run by distance)", lambda: self.tabs.setCurrentWidget(self.runmap), "Ctrl+1")
        act(v, "Data viewer", lambda: self.tabs.setCurrentWidget(self.viewer), "Ctrl+2")
        act(v, "Tool motion replay (2D / 3D)", lambda: self.tabs.setCurrentWidget(self.motion), "Ctrl+3")
        v.addSeparator()
        self.act_next = act(v, "Next data log", lambda: self.viewer.step_file(1), "Right")
        self.act_prev = act(v, "Previous data log", lambda: self.viewer.step_file(-1), "Left")
        act(v, "Go to data log…", self.goto_file, "Ctrl+G")
        act(v, "Go to counter…", self.goto_counter)
        self.act_chart = act(v, "Chart only (hide panels)", self.chart_only, "C")
        act(v, "Full screen", lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen(), "F11")
        t = mb.addMenu("&Tools")
        act(t, "Tool profiles…", self.profiles, "Ctrl+P")
        act(t, "Distance calibration…", self.distance, "Ctrl+D")
        act(t, "Suggest bends (shown data)", self.suggest_bends, "Ctrl+B")
        act(t, "Suggest girth welds (this data log)", self.suggest_welds, "Ctrl+W")
        act(t, "Suggest girth welds (whole run)", self.suggest_welds_run, "Ctrl+Shift+W")
        act(t, "Clock settings…", self.clock_settings)
        act(t, "Open log folder", self.open_logs)
        h = mb.addMenu("&Help")
        act(h, "User manual", self.manual, "F1")
        act(h, "Open manual PDF", self.manual_pdf)
        act(h, "About", self.about)

    # ------------------------------------------------------------------ run
    def import_data(self):
        d = dialogs.ImportDialog(self)
        if d.exec() == QDialog.Accepted and d.run_dir:
            self.open_run(d.run_dir)

    def open_run_dialog(self):
        d = QFileDialog.getExistingDirectory(self, "Open run folder (contains run.json)", self.settings.value("last_run", ""))
        if d:
            self.open_run(d)

    def open_run(self, path):
        try:
            self.run = Run(path)
        except Exception as e:
            QMessageBox.critical(self, "Open run", str(e)); return
        self.store = MarkStore(self.run.marks_path)
        self.dist = DistanceModel(self.run)
        self.pipebook = None
        pbm = self.run.get("pipebook") or {}
        if pbm.get("path") and os.path.exists(os.path.join(self.run.dir, pbm["path"])):
            try:
                self.pipebook = Pipebook.load(os.path.join(self.run.dir, pbm["path"]), pbm.get("launcher_at_m", 0.0))
                if self.dist.method == "table" and pbm.get("scale"):
                    self.pipebook.scale = float(pbm["scale"])
            except Exception as e:
                log.warning("pipebook not loaded: %s", e)
        self.settings.setValue("last_run", self.run.dir)
        self.viewer.set_run(self.run, self.store, self.dist, self.pipebook)
        self.motion.set_run(self.run)
        self.runmap.set_run(self.run, self.store, self.pipebook)
        self.marks.refresh()
        self._info()
        log.info("opened run %s", self.run.dir)

    def _tab_changed(self, i):
        """The tool motion tab needs the whole window and the arrow keys; the data viewer's panels come back afterwards."""
        on_motion = self.tabs.widget(i) in (self.motion, self.runmap)
        for a in (self.act_next, self.act_prev, self.act_chart):
            a.setEnabled(not on_motion)
        if on_motion:
            self._dock_state = (self.d_disp.isVisible(), self.d_marks.isVisible())
            self.d_disp.hide()
            self.d_marks.hide()
        else:
            self.d_disp.setVisible(self._dock_state[0])
            self.d_marks.setVisible(self._dock_state[1])

    def closeEvent(self, e):
        self.motion.shutdown()
        super().closeEvent(e)

    def _info(self):
        r = self.run
        if r is None:
            return
        self.info.setText(f"{r.profile.name} | {len(r.files)} logs | {r.total_rows:,} rows | distance: {self.dist.describe()}"
                          + (f" | pipe book: {len(self.pipebook.items)} items" if self.pipebook else ""))
        self.setWindowTitle(f"{APP_NAME} v{__version__} - {r.dir}")

    def reindex(self):
        if self._need_run():
            self.run.rebuild_index()
            self.open_run(self.run.dir)

    def _need_run(self):
        if self.run is None:
            QMessageBox.information(self, APP_NAME, "Open or import a run first.")
            return False
        return True

    def marks_changed(self):
        self.marks.refresh()
        self.viewer.draw_marks()
        self.runmap.refresh_marks()

    def open_in_viewer(self, counter):
        """Show a place of the run (a COUNTER) in the data viewer."""
        self.tabs.setCurrentWidget(self.viewer)
        self.viewer.goto_counter(int(counter), OPEN_SPAN)

    # ------------------------------------------------------------------ pipe book / distance
    def load_pipebook(self):
        if not self._need_run():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Pipe book CSV", "", "CSV (*.csv)")
        if not path:
            return
        try:
            pb = Pipebook.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Pipe book", str(e)); return
        dst = "pipebook_" + os.path.basename(path)
        shutil.copy(path, os.path.join(self.run.dir, dst))
        at, ok = QInputDialog.getDouble(self, "Pipe book", "Where is the launcher in pipe book metres?\n"
                                        "(0 = the launcher is at the start of the pipe book)", 0.0, -1e7, 1e7, 2)
        pb.launcher_at_m = at if ok else 0.0
        self.run.set("pipebook", {"path": dst, "launcher_at_m": pb.launcher_at_m})
        self.pipebook = pb
        self.viewer.pipebook = pb
        self.runmap.set_pipebook(pb)
        self.viewer.redraw()
        self._info()
        QMessageBox.information(self, "Pipe book", f"{len(pb.items)} items loaded ({len(pb.bends())} bends).")

    def distance(self):
        if not self._need_run():
            return
        d = dialogs.DistanceDialog(self.run, self.store, self.dist, self.pipebook, self)
        if d.exec() == QDialog.Accepted:
            self.runmap.sync_scale()                       # the pipe book takes the odometer scale only for the odometer table
            self.viewer.redraw()
            self.marks.refresh()
            self._info()

    def suggest_bends(self):
        if not self._need_run():
            return
        c = self.viewer.suggest_bends()
        if not c:
            QMessageBox.information(self, "Bends", "No bend suggestions in the shown data (or no yaw/pitch columns)."); return
        dialogs.SuggestionsDialog(self.viewer, c, "BEND", self).show()

    def suggest_welds(self):
        if not self._need_run():
            return
        c = self.viewer.suggest_welds()
        if not c:
            QMessageBox.information(self, "Welds", "No new weld suggestions in this data log (open one data log, not the whole "
                                    "run; the welds that are already marked are left out)."); return
        dialogs.SuggestionsDialog(self.viewer, c, "GIRTH_WELD", self).show()

    def suggest_welds_run(self):
        if not self._need_run():
            return
        dlg = dialogs.WeldRunDialog(self.viewer, self)
        if dlg.exec() != QDialog.Accepted or dlg.cands is None:
            return
        if not dlg.cands:
            QMessageBox.information(self, "Welds", "No new weld suggestions: every strong bump of the run already has a girth weld mark.")
            return
        dialogs.SuggestionsDialog(self.viewer, dlg.cands, "GIRTH_WELD", self).show()

    def clock_settings(self):
        if not self._need_run():
            return
        names = self.run.sensor_columns
        cfg = self.run.get("clock", {}) or {}
        top, ok = QInputDialog.getItem(self, "Clock", "Sensor at 12:00 at the launcher:", names,
                                       names.index(cfg.get("top_sensor")) if cfg.get("top_sensor") in names else 0, False)
        if not ok:
            return
        rev = QMessageBox.question(self, "Clock", "Is the roll sign reversed (clock moves the other way)?") == QMessageBox.Yes
        self.run.set("clock", {"top_sensor": top, "reversed": rev})
        self.viewer._launch_roll = None

    # ------------------------------------------------------------------ navigation
    def goto_file(self):
        if not self._need_run():
            return
        nums = self.run.file_numbers
        n, ok = QInputDialog.getInt(self, "Go to", "Data log number:", self.viewer.cur_file or nums[0], nums[0], nums[-1])
        if ok:
            if n in nums:
                self.viewer.show_file(n)
            else:
                QMessageBox.information(self, "Go to", f"Data log {n} is not in this run.")

    def goto_counter(self):
        if not self._need_run():
            return
        c, ok = QInputDialog.getInt(self, "Go to", "Global COUNTER:", 0, 0, max(0, self.run.total_rows - 1))
        if ok:
            self.viewer.goto_counter(c)

    def chart_only(self):
        vis = not self.d_disp.isVisible()
        self.d_disp.setVisible(vis)
        self.d_marks.setVisible(vis)

    # ------------------------------------------------------------------ export / backup
    def export(self):
        if self._need_run():
            dialogs.ExportDialog(self.run, self.store, self).exec()

    def backup_marks(self):
        if not self._need_run():
            return
        p, _ = QFileDialog.getSaveFileName(self, "Backup marks", os.path.join(self.run.dir, "marks_backup.json"), "JSON (*.json)")
        if p:
            shutil.copy(self.run.marks_path, p) if os.path.exists(self.run.marks_path) else json.dump({"marks": []}, open(p, "w"))

    def restore_marks(self):
        if not self._need_run():
            return
        p, _ = QFileDialog.getOpenFileName(self, "Restore marks", self.run.dir, "JSON (*.json)")
        if p and QMessageBox.question(self, "Restore", "Replace the current marks with this file?") == QMessageBox.Yes:
            shutil.copy(p, self.run.marks_path)
            self.store.load()
            self.marks_changed()

    # ------------------------------------------------------------------ misc
    def profiles(self):
        dialogs.ProfileEditor(self).exec()

    def open_logs(self):
        from ..logsetup import log_dir
        QDesktopServices.openUrl(QUrl.fromLocalFile(log_dir()))

    def manual(self):
        html = os.path.join(RES, "manual", "USER_MANUAL.html")
        w = QDialog(self)
        w.setWindowTitle(f"{APP_NAME} - user manual")
        w.resize(1000, 800)
        lay = QVBoxLayout(w)
        tb = QTextBrowser()
        tb.setOpenExternalLinks(True)
        if os.path.exists(html):
            tb.setSearchPaths([os.path.dirname(html)])
            tb.setSource(QUrl.fromLocalFile(html))
        else:
            tb.setText("Manual not found next to the program.")
        lay.addWidget(tb)
        w.show()

    def manual_pdf(self):
        pdf = os.path.join(RES, "manual", "VDT_ILI_Data_Studio_User_Manual.pdf")
        if os.path.exists(pdf):
            QDesktopServices.openUrl(QUrl.fromLocalFile(pdf))
        else:
            QMessageBox.information(self, "Manual", "PDF manual not found.")

    def about(self):
        QMessageBox.about(self, "About", f"<b>{APP_NAME}</b> v{__version__}<br>{COMPANY}<br><br>"
                          "Offline software for in-line inspection tool data (EGP / caliper / MFL):<br>"
                          "import and stitch raw logs of any tool size, view, mark features, calibrate distance "
                          "and export.<br><br>Runs fully offline. Logs: Tools > Open log folder.")
