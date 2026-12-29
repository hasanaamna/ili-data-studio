"""Dialogs: import (stitch), export, profile editor + wizard, distance calibration, suggestions."""
from __future__ import annotations

import json
import os
import shutil

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..cli import parse_range
from ..profiles import profile as prof
from .workers import Job, start_job


def _browse_dir(parent, edit, title):
    d = QFileDialog.getExistingDirectory(parent, title, edit.text() or "")
    if d:
        edit.setText(os.path.normpath(d))


# ====================================================================== import / stitch
class ImportDialog(QDialog):
    """Pick a tool profile and a raw data folder, stitch it into a run folder."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import raw data (stitch a run)")
        self.resize(820, 620)
        self.run_dir = None
        self.job = None
        lay = QVBoxLayout(self)
        f = QFormLayout()
        self.cmb_profile = QComboBox()
        self._load_profiles()
        self.ed_src = QLineEdit()
        b1 = QPushButton("Browse…")
        b1.clicked.connect(lambda: (_browse_dir(self, self.ed_src, "Raw data folder"), self._scan()))
        self.ed_src.editingFinished.connect(self._scan)
        r1 = QHBoxLayout(); r1.addWidget(self.ed_src, 1); r1.addWidget(b1)
        self.ed_run = QLineEdit()
        b2 = QPushButton("Browse…")
        b2.clicked.connect(lambda: _browse_dir(self, self.ed_run, "Run folder (output)"))
        r2 = QHBoxLayout(); r2.addWidget(self.ed_run, 1); r2.addWidget(b2)
        self.ed_files = QLineEdit(); self.ed_files.setPlaceholderText("all files   (or e.g. 49-120,200)")
        self.sp_workers = QSpinBox(); self.sp_workers.setRange(1, 32)
        self.sp_workers.setValue(max(1, min(4, (os.cpu_count() or 2) - 1)))
        self.sp_fill = QSpinBox(); self.sp_fill.setRange(0, 10_000_000); self.sp_fill.setValue(1500)
        self.chk_odo = QCheckBox("Override odometer last file:")
        self.sp_odo = QSpinBox(); self.sp_odo.setRange(0, 1_000_000); self.sp_odo.setEnabled(False)
        self.chk_odo.toggled.connect(self.sp_odo.setEnabled)
        r3 = QHBoxLayout(); r3.addWidget(self.chk_odo); r3.addWidget(self.sp_odo); r3.addStretch(1)
        self.chk_force = QCheckBox("Re-stitch files already done (otherwise the import resumes)")
        f.addRow("Tool profile", self.cmb_profile)
        f.addRow("Raw data folder", r1)
        f.addRow("Run folder (output)", r2)
        f.addRow("Files", self.ed_files)
        f.addRow("Parallel workers", self.sp_workers)
        f.addRow("Max forward-fill rows", self.sp_fill)
        f.addRow(r3)
        f.addRow(self.chk_force)
        lay.addLayout(f)
        self.lbl_scan = QLabel("")
        self.lbl_scan.setWordWrap(True)
        lay.addWidget(self.lbl_scan)
        self.bar = QProgressBar()
        lay.addWidget(self.bar)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        lay.addWidget(self.log, 1)
        bb = QHBoxLayout()
        self.btn_start = QPushButton("Start stitching")
        self.btn_cancel = QPushButton("Cancel job"); self.btn_cancel.setEnabled(False)
        self.btn_close = QPushButton("Close")
        bb.addStretch(1); bb.addWidget(self.btn_start); bb.addWidget(self.btn_cancel); bb.addWidget(self.btn_close)
        lay.addLayout(bb)
        self.btn_start.clicked.connect(self._start)
        self.btn_cancel.clicked.connect(lambda: self.job and self.job.cancel.set())
        self.btn_close.clicked.connect(self.reject)
        self.cmb_profile.currentIndexChanged.connect(self._profile_changed)
        self._profile_changed()

    def _load_profiles(self):
        self.cmb_profile.clear()
        for label, path in prof.list_profiles():
            self.cmb_profile.addItem(label, path)

    def profile(self):
        return prof.load(self.cmb_profile.currentData())

    def _profile_changed(self):
        try:
            p = self.profile()
        except Exception:
            return
        self.sp_fill.setValue(int(p.run_opts.get("max_fill_rows", 1500)))
        if p.odo_last_file is not None:
            self.sp_odo.setValue(int(p.odo_last_file))
        self._scan()

    def _scan(self):
        src = self.ed_src.text().strip()
        if not src or not os.path.isdir(src):
            return
        try:
            p = self.profile()
            from ..stitch.stitcher import discover_files
            nums = discover_files(p, src)
            txt = f"{len(nums)} files found" + (f" (numbers {nums[0]}..{nums[-1]})" if nums else "")
            if p.fmt == "raw_mcu_txt":
                per = []
                for m in p.mcus:
                    d = os.path.join(src, m.folder)
                    k = len([x for x in os.listdir(d) if p.file_regex().match(x)]) if os.path.isdir(d) else 0
                    per.append(f"{m.folder}: {k}")
                txt += " | " + ", ".join(per)
            if not nums:
                txt += f"\nNo '{p.file_pattern}' files found. Check the folder and the profile's MCU folder names."
            self.lbl_scan.setText(txt)
            if not self.ed_run.text():
                self.ed_run.setText(os.path.normpath(src.rstrip("\\/") + "_VDT_RUN"))
        except Exception as e:
            self.lbl_scan.setText(f"Scan failed: {e}")

    def _start(self):
        src, run = self.ed_src.text().strip(), self.ed_run.text().strip()
        if not os.path.isdir(src):
            QMessageBox.warning(self, "Import", "Choose the raw data folder first."); return
        if not run:
            QMessageBox.warning(self, "Import", "Choose a run folder for the output."); return
        p = self.profile()
        errs = prof.validate(p.raw)
        if errs:
            QMessageBox.warning(self, "Profile problems", "\n".join(errs)); return
        try:
            files = parse_range(self.ed_files.text().strip())
        except ValueError:
            QMessageBox.warning(self, "Import", "Files must look like 49-120,200"); return
        from ..stitch.stitcher import stitch_run
        self.job = Job(stitch_run, p, src, run, files=files, workers=self.sp_workers.value(),
                       max_fill=self.sp_fill.value(),
                       odo_last_file=self.sp_odo.value() if self.chk_odo.isChecked() else "profile",
                       force=self.chk_force.isChecked())
        self.job.progress.connect(self._progress)
        self.job.finished.connect(self._done)
        self.job.failed.connect(self._failed)
        self.btn_start.setEnabled(False); self.btn_cancel.setEnabled(True)
        self.log.appendPlainText(f"Stitching {src}\n -> {run}\n profile: {p.name}")
        start_job(self, self.job)

    def _progress(self, d, t, m):
        self.bar.setMaximum(max(1, t)); self.bar.setValue(d)
        self.log.appendPlainText(m)

    def _done(self, run):
        self.btn_start.setEnabled(True); self.btn_cancel.setEnabled(False)
        self.run_dir = run.dir
        self.log.appendPlainText(f"\nDONE: {len(run.files)} files, {run.total_rows:,} rows in {run.dir}")
        QMessageBox.information(self, "Import finished", f"Run ready:\n{run.dir}\n\n{len(run.files)} files, "
                                f"{run.total_rows:,} rows.\nIt will now open in the viewer.")
        self.accept()

    def _failed(self, msg):
        self.btn_start.setEnabled(True); self.btn_cancel.setEnabled(False)
        self.log.appendPlainText("\nFAILED:\n" + msg)
        QMessageBox.critical(self, "Import failed", msg.split("\n\n")[0])


# ====================================================================== export
class ExportDialog(QDialog):
    def __init__(self, run, store, parent=None):
        super().__init__(parent)
        self.run, self.store = run, store
        self.setWindowTitle("Export")
        self.resize(640, 460)
        lay = QVBoxLayout(self)
        f = QFormLayout()
        self.ed_out = QLineEdit(os.path.join(run.dir, "EXPORT"))
        b = QPushButton("Browse…"); b.clicked.connect(lambda: _browse_dir(self, self.ed_out, "Export folder"))
        r = QHBoxLayout(); r.addWidget(self.ed_out, 1); r.addWidget(b)
        f.addRow("Export folder", r)
        self.chk_csv = QCheckBox("Stitched CSV (COUNTER, FILE_NO, RAW_COUNTER, data, DISTANCE_MM, ODO_STATUS, REMARKS)")
        self.chk_csv.setChecked(True)
        self.chk_single = QCheckBox("One single CSV for the whole run (otherwise one CSV per data log)")
        self.ed_files = QLineEdit(); self.ed_files.setPlaceholderText("all files   (or e.g. 49-120)")
        self.chk_feat = QCheckBox("Feature list CSV"); self.chk_feat.setChecked(True)
        self.chk_bend = QCheckBox("Bend list CSV"); self.chk_bend.setChecked(True)
        self.chk_anch = QCheckBox("Distance anchors CSV"); self.chk_anch.setChecked(True)
        self.chk_pdf = QCheckBox("PDF summary report"); self.chk_pdf.setChecked(True)
        for w in (self.chk_csv, self.chk_single):
            f.addRow(w)
        f.addRow("Files", self.ed_files)
        for w in (self.chk_feat, self.chk_bend, self.chk_anch, self.chk_pdf):
            f.addRow(w)
        lay.addLayout(f)
        self.bar = QProgressBar(); lay.addWidget(self.bar)
        self.lbl = QLabel(""); self.lbl.setWordWrap(True); lay.addWidget(self.lbl)
        bb = QHBoxLayout()
        self.btn = QPushButton("Export"); self.btn_c = QPushButton("Close")
        bb.addStretch(1); bb.addWidget(self.btn); bb.addWidget(self.btn_c)
        lay.addLayout(bb)
        self.btn.clicked.connect(self._go)
        self.btn_c.clicked.connect(self.reject)

    def _go(self):
        out = self.ed_out.text().strip()
        try:
            files = parse_range(self.ed_files.text().strip())
        except ValueError:
            QMessageBox.warning(self, "Export", "Files must look like 49-120,200"); return
        os.makedirs(out, exist_ok=True)
        opts = dict(csv=self.chk_csv.isChecked(), single=self.chk_single.isChecked(),
                    files=files, feat=self.chk_feat.isChecked(),
                    bend=self.chk_bend.isChecked(), anch=self.chk_anch.isChecked(), pdf=self.chk_pdf.isChecked())
        self.job = Job(do_export, self.run, self.store, out, opts)
        self.job.progress.connect(lambda d, t, m: (self.bar.setMaximum(max(1, t)), self.bar.setValue(d), self.lbl.setText(m)))
        self.job.finished.connect(lambda res: (self.btn.setEnabled(True), self.lbl.setText(
            "Done:\n" + "\n".join(os.path.basename(x) for x in res[:12]) + ("\n…" if len(res) > 12 else "")),
            QMessageBox.information(self, "Export", f"{len(res)} file(s) written to\n{out}")))
        self.job.failed.connect(lambda m: (self.btn.setEnabled(True), QMessageBox.critical(self, "Export failed", m[:800])))
        self.btn.setEnabled(False)
        start_job(self, self.job)


def do_export(run, store, out, o, progress=None, cancel=None):
    from ..export import exporters as ex
    written = []
    if o["csv"]:
        written += ex.export_stitched_csv(run, out, files=o["files"], single_file=o["single"], progress=progress,
                                          cancel=cancel)
    pre = ex._prefix(run)
    if o["feat"]:
        written.append(ex.export_features_csv(run, store, os.path.join(out, f"{pre}_FEATURES.csv")))
    if o["bend"]:
        written.append(ex.export_features_csv(run, store, os.path.join(out, f"{pre}_BENDS.csv"), bends_only=True))
    if o["anch"]:
        written.append(ex.export_anchors_csv(run, os.path.join(out, f"{pre}_DISTANCE_ANCHORS.csv")))
    if o["pdf"]:
        if progress:
            progress(1, 1, "writing PDF report")
        written.append(ex.export_pdf_report(run, store, os.path.join(out, f"{pre}_RUN_REPORT.pdf")))
    return written


# ====================================================================== profiles
class ProfileWizard(QDialog):
    """New raw-log tool profile from a few numbers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New tool profile")
        self.result_dict = None
        f = QFormLayout(self)
        self.ed_name = QLineEdit("12in EGP - raw MCU logs")
        self.cmb_type = QComboBox(); self.cmb_type.addItems(list(prof.TOOL_TYPES))
        self.sp_size = QDoubleSpinBox(); self.sp_size.setRange(2, 64); self.sp_size.setValue(12)
        self.ed_pattern = QLineEdit("DataLogs-{n}.txt")
        self.ed_daq = QLineEdit("DAC_MAIN_MCU")
        self.ed_daqcols = QLineEdit("ROLL,PITCH,YAW,ODO1,ODO1_SPEED,ODO2,ODO2_SPEED,VELOCITY,BATTERY_PCT,BATTERY_V,TEMP1,TEMP2")
        self.sp_mcus = QSpinBox(); self.sp_mcus.setRange(1, 7); self.sp_mcus.setValue(2)
        self.ed_mcufmt = QLineEdit("FLAPPER_MCU_{i}")
        self.sp_per = QSpinBox(); self.sp_per.setRange(1, 512); self.sp_per.setValue(16)
        self.sp_group = QSpinBox(); self.sp_group.setRange(0, 64); self.sp_group.setValue(4)
        self.sp_gap = QSpinBox(); self.sp_gap.setRange(0, 8); self.sp_gap.setValue(1)
        self.ed_prefix = QLineEdit("F")
        self.sp_arm = QSpinBox(); self.sp_arm.setRange(1, 64); self.sp_arm.setValue(4)
        self.ed_odo = QLineEdit("ODO_MCU")
        self.sp_wheels = QSpinBox(); self.sp_wheels.setRange(0, 8); self.sp_wheels.setValue(4)
        self.sp_ch = QSpinBox(); self.sp_ch.setRange(1, 16); self.sp_ch.setValue(4)
        self.sp_mm = QDoubleSpinBox(); self.sp_mm.setDecimals(4); self.sp_mm.setRange(0, 10000); self.sp_mm.setValue(61.25)
        self.sp_last = QSpinBox(); self.sp_last.setRange(0, 1_000_000); self.sp_last.setSpecialValueText("all files")
        self.ed_nu = QLineEdit(); self.ed_nu.setPlaceholderText("e.g. F4H1,F4H2  (NOT USED sensors)")
        self.sp_rate = QSpinBox(); self.sp_rate.setRange(1, 1_000_000); self.sp_rate.setValue(1500)
        self.sp_launch = QSpinBox(); self.sp_launch.setRange(0, 1_000_000); self.sp_launch.setSpecialValueText("first file")
        rows = [("Profile name", self.ed_name), ("Tool type", self.cmb_type), ("Size (inch)", self.sp_size),
                ("Raw file name pattern", self.ed_pattern), ("DAQ / main MCU folder (blank = none)", self.ed_daq),
                ("DAQ columns (comma separated)", self.ed_daqcols), ("Sensor MCUs", self.sp_mcus),
                ("Sensor MCU folder pattern", self.ed_mcufmt), ("Sensors per MCU", self.sp_per),
                ("Sensors per group (before a 0 gap)", self.sp_group), ("0-gap columns after each group", self.sp_gap),
                ("Arm / module prefix", self.ed_prefix), ("Sensors per arm", self.sp_arm),
                ("Odometer MCU folder (blank = none)", self.ed_odo), ("Odometer wheels", self.sp_wheels),
                ("Channels per wheel", self.sp_ch), ("mm per odometer count", self.sp_mm),
                ("Odometer last good file", self.sp_last), ("NOT USED sensors", self.ed_nu),
                ("Sample rate (Hz)", self.sp_rate), ("Launcher file", self.sp_launch)]
        for a, b in rows:
            f.addRow(a, b)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok); bb.rejected.connect(self.reject)
        f.addRow(bb)

    def _ok(self):
        nu = [s.strip() for s in self.ed_nu.text().split(",") if s.strip()]
        daqc = [s.strip() for s in self.ed_daqcols.text().split(",") if s.strip()]
        d = prof.make_raw_profile(
            self.ed_name.text().strip(), self.cmb_type.currentText(), self.sp_size.value(),
            sensor_mcus=self.sp_mcus.value(), sensors_per_mcu=self.sp_per.value(), group_size=self.sp_group.value(),
            gap_after_group=self.sp_gap.value(), arm_prefix=self.ed_prefix.text().strip() or "F",
            sensors_per_arm=self.sp_arm.value(), mcu_folder_fmt=self.ed_mcufmt.text().strip(),
            daq_folder=self.ed_daq.text().strip() or None, daq_columns=daqc,
            odo_folder=self.ed_odo.text().strip() or None, odo_wheels=self.sp_wheels.value(),
            odo_channels_per_wheel=self.sp_ch.value(), mm_per_count=self.sp_mm.value(),
            odo_last_file=self.sp_last.value() or None, not_used=nu, file_pattern=self.ed_pattern.text().strip(),
            sample_rate_hz=self.sp_rate.value(), launcher_file=self.sp_launch.value() or None)
        errs = prof.validate(d)
        if errs:
            QMessageBox.warning(self, "Profile", "\n".join(errs)); return
        self.result_dict = d
        self.accept()


class ProfileEditor(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tool profiles")
        self.resize(1000, 700)
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        self.lst = QListWidget()
        left.addWidget(QLabel("Profiles (built-in are read-only; save a copy to change one)"))
        left.addWidget(self.lst, 1)
        for txt, fn in (("New (wizard)…", self._new), ("Import JSON…", self._import), ("Delete user profile", self._delete),
                        ("Open profiles folder", self._open_folder)):
            b = QPushButton(txt); b.clicked.connect(fn); left.addWidget(b)
        lay.addLayout(left, 1)
        right = QVBoxLayout()
        self.lbl_path = QLabel("")
        self.lbl_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.ed = QPlainTextEdit(); self.ed.setFont(QFont("Consolas", 9))
        self.lbl_err = QLabel(""); self.lbl_err.setWordWrap(True)
        right.addWidget(self.lbl_path); right.addWidget(self.ed, 1); right.addWidget(self.lbl_err)
        rb = QHBoxLayout()
        for txt, fn in (("Validate", self._validate), ("Save", self._save), ("Save as user profile…", self._save_as)):
            b = QPushButton(txt); b.clicked.connect(fn); rb.addWidget(b)
        rb.addStretch(1)
        c = QPushButton("Close"); c.clicked.connect(self.accept); rb.addWidget(c)
        right.addLayout(rb)
        lay.addLayout(right, 3)
        self.lst.currentRowChanged.connect(self._show)
        self._reload()

    def _reload(self, select=None):
        self.items = prof.list_profiles()
        self.lst.clear()
        for label, path in self.items:
            self.lst.addItem(label)
        idx = 0
        if select:
            for i, (_, p) in enumerate(self.items):
                if os.path.normpath(p) == os.path.normpath(select):
                    idx = i
        if self.items:
            self.lst.setCurrentRow(idx)

    def _cur(self):
        i = self.lst.currentRow()
        return self.items[i][1] if 0 <= i < len(self.items) else None

    def _is_builtin(self, path):
        return os.path.normpath(str(prof.BUILTIN_DIR)) in os.path.normpath(path)

    def _show(self, *_):
        p = self._cur()
        if not p:
            return
        self.lbl_path.setText(p + ("   (built-in, read-only)" if self._is_builtin(p) else ""))
        self.ed.setPlainText(open(p, encoding="utf-8").read())
        self._validate()

    def _parsed(self):
        try:
            return json.loads(self.ed.toPlainText())
        except json.JSONDecodeError as e:
            self.lbl_err.setText(f"<span style='color:#c00'>JSON error: {e}</span>")
            return None

    def _validate(self):
        d = self._parsed()
        if d is None:
            return False
        errs = prof.validate(d)
        if errs:
            self.lbl_err.setText("<span style='color:#c00'>" + "<br>".join(errs) + "</span>")
            return False
        n = len(d.get("sensors", {}).get("ring_order", []))
        self.lbl_err.setText(f"<span style='color:#080'>Profile OK: {n} sensors, "
                             f"{len(d.get('sensors', {}).get('not_used', []))} NOT USED, format {d.get('input', {}).get('format')}</span>")
        return True

    def _save(self):
        p = self._cur()
        if not p or self._is_builtin(p):
            return self._save_as()
        if self._validate():
            prof.save(self._parsed(), p)
            self._reload(p)

    def _save_as(self):
        d = self._parsed()
        if d is None or not self._validate():
            return
        name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in d.get("name", "profile"))[:60]
        path, _ = QFileDialog.getSaveFileName(self, "Save profile", str(prof.user_profile_dir() / f"{name}.json"),
                                              "Profile (*.json)")
        if path:
            prof.save(d, path)
            self._reload(path)

    def _new(self):
        w = ProfileWizard(self)
        if w.exec() == QDialog.Accepted and w.result_dict:
            self.ed.setPlainText(json.dumps(w.result_dict, indent=2))
            self.lbl_path.setText("(new profile, not saved yet: press 'Save as user profile…')")
            self._validate()

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import profile", "", "Profile (*.json)")
        if path:
            dst = prof.user_profile_dir() / os.path.basename(path)
            shutil.copy(path, dst)
            self._reload(str(dst))

    def _delete(self):
        p = self._cur()
        if not p or self._is_builtin(p):
            QMessageBox.information(self, "Profiles", "Built-in profiles cannot be deleted."); return
        if QMessageBox.question(self, "Delete", f"Delete {os.path.basename(p)}?") == QMessageBox.Yes:
            os.remove(p)
            self._reload()

    def _open_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(prof.user_profile_dir())))


# ====================================================================== distance
class DistanceDialog(QDialog):
    def __init__(self, run, store, dist, pipebook, parent=None):
        super().__init__(parent)
        self.run, self.store, self.dist, self.pipebook = run, store, dist, pipebook
        self.setWindowTitle("Distance calibration")
        self.resize(760, 620)
        lay = QVBoxLayout(self)
        g = QGroupBox("Method")
        gl = QVBoxLayout(g)
        self.rb_none = QRadioButton("None (charts use COUNTER)")
        self.rb_odo = QRadioButton("Odometer: (value - value at launcher) x mm per count")
        self.rb_table = QRadioButton("Odometer table of the Tool motion build (fastest wheel, only while the arms move)")
        self.rb_table.setEnabled(dist.table() is not None)
        self.rb_anch = QRadioButton("Anchors: launcher = 0 m, bends / welds matched to the pipe book, linear by counter")
        self.cmb_odo = QComboBox()
        self.cmb_odo.addItems(dist.odo_choices() or ["(this profile has no odometer distance columns)"])
        if dist.odo_choice in dist.odo_choices():
            self.cmb_odo.setCurrentText(dist.odo_choice)
        self.rb_odo.setEnabled(bool(dist.odo_choices()))
        for w in (self.rb_none, self.rb_table, self.rb_odo):
            gl.addWidget(w)
        r = QHBoxLayout(); r.addSpacing(24); r.addWidget(QLabel("Odometer column:")); r.addWidget(self.cmb_odo, 1)
        gl.addLayout(r)
        gl.addWidget(self.rb_anch)
        {"none": self.rb_none, "table": self.rb_table, "odometer": self.rb_odo,
         "anchors": self.rb_anch}.get(dist.method, self.rb_none).setChecked(True)
        lay.addWidget(g)
        f = QFormLayout()
        lc = run.launcher_counter()
        n, rc = run.locate(lc)
        self.lbl_launch = QLabel(f"COUNTER {lc:,} (data log {n}, raw counter {rc}).  Mark a LAUNCHER feature to move it.")
        f.addRow("Launcher (0 m)", self.lbl_launch)
        self.sp_pb = QDoubleSpinBox(); self.sp_pb.setRange(-1e7, 1e7); self.sp_pb.setDecimals(2)
        self.sp_pb.setValue(pipebook.launcher_at_m if pipebook else 0.0)
        self.sp_pb.setEnabled(pipebook is not None)
        f.addRow("Launcher at pipe book m", self.sp_pb)
        self.chk_ext = QCheckBox("Extrapolate before the first / after the last anchor")
        self.chk_ext.setChecked(dist.extrapolate)
        f.addRow(self.chk_ext)
        lay.addLayout(f)
        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["COUNTER", "Data log", "Raw counter", "Distance m", "From"])
        self.tbl.setEditTriggers(QAbstractItemView.DoubleClicked)
        lay.addWidget(QLabel("Anchors (edit Distance m, or rebuild from marks that have a pipe book m):"))
        lay.addWidget(self.tbl, 1)
        rb = QHBoxLayout()
        for txt, fn in (("Rebuild from marks", self._from_marks), ("Add receiver = pipe book end", self._receiver),
                        ("Delete row", self._del)):
            b = QPushButton(txt); b.clicked.connect(fn); rb.addWidget(b)
        rb.addStretch(1)
        lay.addLayout(rb)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save); bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fill([(c, m, "saved") for c, m in dist.anchors])

    def _fill(self, rows):
        self.tbl.setRowCount(0)
        for c, m, src in rows:
            i = self.tbl.rowCount()
            self.tbl.insertRow(i)
            n, rc = self.run.locate(c)
            for j, v in enumerate([str(c), str(n), str(rc), f"{m:.3f}", src]):
                it = QTableWidgetItem(v)
                if j != 3:
                    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.tbl.setItem(i, j, it)

    def _rows(self):
        out = []
        for i in range(self.tbl.rowCount()):
            try:
                out.append((int(self.tbl.item(i, 0).text()), float(self.tbl.item(i, 3).text()), self.tbl.item(i, 4).text()))
            except (ValueError, AttributeError):
                pass
        return out

    def _from_marks(self):
        rows = [(self.run.launcher_counter(), 0.0, "LAUNCHER")]
        for m in self.store.marks:
            if m.pipebook_m is not None:
                rows.append((m.mid_counter, float(m.pipebook_m), f"{m.type} {m.pipebook_ref}".strip()))
        rc = self.store.first("RECEIVER")
        if rc is not None and rc.pipebook_m is not None:
            rows.append((rc.counter, rc.pipebook_m, "RECEIVER"))
        self._fill(sorted(rows))
        if len(rows) < 2:
            QMessageBox.information(self, "Anchors", "Only the launcher is an anchor. In the marks table, type a "
                                    "pipe book reference (e.g. B07) or a pipe book m for bends, welds or the RECEIVER.")

    def _receiver(self):
        rc = self.store.first("RECEIVER")
        if rc is None or self.pipebook is None or not self.pipebook.items:
            QMessageBox.information(self, "Receiver", "Needs a RECEIVER mark and a loaded pipe book."); return
        end = max(i.end_m for i in self.pipebook.items) - self.sp_pb.value()
        rows = [r for r in self._rows() if r[2] != "RECEIVER"] + [(rc.counter, end, "RECEIVER")]
        self._fill(sorted(rows))

    def _del(self):
        r = self.tbl.currentRow()
        if r >= 0:
            self.tbl.removeRow(r)

    def _save(self):
        self.dist.method = ("odometer" if self.rb_odo.isChecked() else "table" if self.rb_table.isChecked()
                            else "anchors" if self.rb_anch.isChecked() else "none")
        if self.rb_odo.isChecked():
            self.dist.odo_choice = self.cmb_odo.currentText()
        self.dist.anchors = sorted({c: m for c, m, _ in self._rows()}.items())
        self.dist.extrapolate = self.chk_ext.isChecked()
        self.dist._launch_vals = None
        if self.dist.method == "anchors" and len(self.dist.anchors) < 2:
            QMessageBox.warning(self, "Distance", "Anchors need at least 2 rows (launcher + one more).")
            return
        self.dist.save()
        if self.pipebook is not None:
            self.pipebook.launcher_at_m = self.sp_pb.value()
            pbm = self.run.get("pipebook", {}) or {}
            pbm["launcher_at_m"] = self.sp_pb.value()
            self.run.set("pipebook", pbm)
        self.accept()


# ====================================================================== suggestions
WEAK_BELOW = 40.0           # suggestions scoring under this are only shown when "show the weak ones" is ticked


class SuggestionsDialog(QDialog):
    """List of suggested bends / welds: Go to, Accept (makes a mark), Reject.

    Weak suggestions (score under WEAK_BELOW: a bump close to a stronger one, a guess inside a long gap, a gentle turn) are
    left out of the list and of "Accept all" until the box under the list is ticked."""

    def __init__(self, viewer, cands, kind, parent=None):
        super().__init__(parent)
        self.viewer, self.cands, self.kind = viewer, list(cands), kind
        self._rows = []
        self.resize(900, 480)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Nothing is marked until you press Accept. Double-click a row to see it on the chart."))
        self.has_dist = any(viewer.metres_at_counter(c.mid) is not None for c in self.cands[:5])
        heads = ["Start counter", "End counter", "Data log"] + (["Distance m"] if self.has_dist else []) + ["Score %", "Info"]
        self.tbl = QTableWidget(0, len(heads))
        self.tbl.setHorizontalHeaderLabels(heads)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.tbl, 1)
        self.chk_weak = QCheckBox(f"Also show the weak ones (score under {WEAK_BELOW:.0f}): probably not a real "
                                  f"{kind.lower().replace('_', ' ')}")
        self.chk_weak.setVisible(any(c.score < WEAK_BELOW for c in self.cands))
        self.chk_weak.toggled.connect(self._fill)
        lay.addWidget(self.chk_weak)
        self.cmb_type = QComboBox()
        from ..features.marks import FEATURE_TYPES
        self.cmb_type.addItems(FEATURE_TYPES)
        self.cmb_type.setCurrentText("BEND_FIELD" if kind == "BEND" else "GIRTH_WELD")
        rb = QHBoxLayout()
        rb.addWidget(QLabel("Accept as:")); rb.addWidget(self.cmb_type)
        for txt, fn in (("Go to", self._goto), ("✓ Accept", self._accept), ("✓ Accept all shown", self._accept_all),
                        ("✕ Reject", self._reject)):
            b = QPushButton(txt); b.clicked.connect(fn); rb.addWidget(b)
        rb.addStretch(1)
        c = QPushButton("Close"); c.clicked.connect(self.accept); rb.addWidget(c)
        lay.addLayout(rb)
        self.tbl.cellDoubleClicked.connect(lambda *_: self._goto())
        self._fill()

    def _shown(self):
        return [c for c in self.cands if self.chk_weak.isChecked() or c.score >= WEAK_BELOW]

    def _fill(self, *_):
        self._rows = self._shown()
        self.tbl.setRowCount(0)
        for c in self._rows:
            i = self.tbl.rowCount(); self.tbl.insertRow(i)
            n, _ = self.viewer.run.locate(c.mid)
            vals = [f"{c.start:,}", f"{c.end:,}", str(n)]
            if self.has_dist:
                d = self.viewer.metres_at_counter(c.mid)
                vals.append("" if d is None else f"{d:,.1f}")
            vals += [f"{c.score:.0f}", c.info]
            for j, v in enumerate(vals):
                self.tbl.setItem(i, j, QTableWidgetItem(v))
        hidden = len(self.cands) - len(self._rows)
        self.setWindowTitle(f"Suggested {self.kind.lower().replace('_', ' ')}s ({len(self._rows)}"
                            + (f", {hidden} weak ones hidden" if hidden else "") + ") - confirm or reject")

    def _sel(self):
        r = self.tbl.currentRow()
        return (r, self._rows[r]) if 0 <= r < len(self._rows) else (None, None)

    def _goto(self):
        r, c = self._sel()
        if c:
            self.viewer.goto_counter(c.mid, max(3000, (c.end - c.start) * 2))

    def _accept(self):
        r, c = self._sel()
        if c:
            self._mark(c)
            self.cands.remove(c)
            self._fill()

    def _accept_all(self):
        rows = list(self._rows)
        self.viewer.add_marks([self._mark_args(c) for c in rows], source="suggested")      # one save and one redraw, not one per mark
        for c in rows:
            self.cands.remove(c)
        self._fill()

    def _mark_args(self, c):
        """(type, counter, counter_end or None, comment) of the mark that accepting suggestion c makes."""
        t = self.cmb_type.currentText()
        from ..features.marks import SPAN_TYPES
        note = f"suggested {c.score:.0f}%: {c.info}" if c.info else f"suggested {c.score:.0f}%"
        if t in SPAN_TYPES and c.end > c.start:
            return t, c.start, c.end, note
        return t, c.mid, None, note

    def _mark(self, c):
        t, a, b, note = self._mark_args(c)
        self.viewer.add_mark(t, a, b, comment=note, source="suggested")

    def _reject(self):
        r, c = self._sel()
        if c:
            self.cands.remove(c)
            self._fill()


class WeldRunDialog(QDialog):
    """Looks for girth welds in every data log of the run (about 10 s for 154 logs) and keeps the list in `.cands`.

    The search runs on a helper thread; Cancel waits for it to stop, so nothing else touches the run meanwhile."""

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Suggest girth welds - whole run")
        self.setModal(True)
        self.resize(460, 140)
        self.cands = None
        self.job = Job(viewer.suggest_welds_run)
        lay = QVBoxLayout(self)
        self.lbl = QLabel("Looking for welds in every data log…")
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.btn = QPushButton("Cancel")
        self.btn.clicked.connect(self._cancel)
        lay.addWidget(self.lbl); lay.addWidget(self.bar); lay.addWidget(self.btn)
        self.job.progress.connect(self._on_progress)
        self.job.finished.connect(self._on_done)
        self.job.failed.connect(self._on_failed)
        start_job(self, self.job)

    @Slot(int, int, str)
    def _on_progress(self, done, total, msg):
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(done)
        if not self.job.cancel.is_set():
            self.lbl.setText(f"Looking at {msg} ({done} of {total})")

    @Slot(object)
    def _on_done(self, res):
        self.cands = None if self.job.cancel.is_set() else list(res)
        self.accept() if self.cands is not None else self.reject()

    @Slot(str)
    def _on_failed(self, text):
        QMessageBox.critical(self, "Suggest girth welds", text[:800])
        self.reject()

    def _cancel(self):
        self.job.cancel.set()
        self.btn.setEnabled(False)
        self.lbl.setText("Cancelling…")

    def reject(self):
        if self.job.cancel.is_set() or self.cands is not None or not self.btn.isEnabled():
            super().reject()
        else:
            self._cancel()                    # Esc / the close button: stop the search first, close when it has stopped
