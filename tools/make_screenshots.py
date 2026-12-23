"""Regenerate the manual screenshots (offscreen).  python tools/make_screenshots.py <real run> <demo dir>"""
import os, sys, json
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PySide6.QtWidgets import QApplication
app = QApplication([])
app.setStyle("Fusion")
from vdt_studio.gui.main_window import MainWindow
from vdt_studio.gui import dialogs
from vdt_studio.profiles import profile as prof
from vdt_studio.stitch.stitcher import stitch_run
from vdt_studio.features.marks import Mark
from vdt_studio.features.pipebook import Pipebook
import make_sample_run

IMG = os.path.join(ROOT, "docs", "img")
os.makedirs(IMG, exist_ok=True)
real, demo = sys.argv[1], sys.argv[2]


def pump(n=5):
    for _ in range(n):
        app.processEvents()


def shot(w, name):
    pump(); w.grab().save(os.path.join(IMG, name)); print("saved", name)


w = MainWindow(); w.resize(1600, 950); w.show(); pump()
# 1-2 real data
if os.path.exists(os.path.join(real, "run.json")):
    w.open_run(real); w.viewer.show_file(202); shot(w, "01_viewer_real.png")
    w.viewer.cmb_signal.setCurrentText("Amplified"); w.viewer.chk_dots.setChecked(True); w.viewer.redraw()
    w.viewer.p_sens.setXRange(w.run.counter_of(202, 20000), w.run.counter_of(202, 32000), padding=0)
    shot(w, "02_viewer_amplified.png")
    w.viewer.cmb_signal.setCurrentText("Normal"); w.viewer.chk_dots.setChecked(False)

# demo run with pipe book, marks and distance
src = os.path.join(demo, "RAW"); rd = os.path.join(demo, "DEMO_RUN")
if not os.path.exists(os.path.join(rd, "run.json")):
    make_sample_run.make(src, "egp26", nfiles=4, rows=20000, odo_files=3)
    stitch_run(prof.load(prof.BUILTIN_DIR / "egp26_raw.json"), src, rd, workers=2)
pbp = os.path.join(demo, "DEMO_PIPEBOOK_BENDS.csv")
with open(pbp, "w") as fh:
    fh.write("PIPEBOOK_BEND_NO,BEND_TYPE,BEND_DIRECTION,TOTAL_ANGLE_DEG,START_DIST_M,END_DIST_M,MID_DIST_M\n"
             "B01,FIELD,RIGHT,20.0,47.0,58.0,52.5\nB02,FIELD,LEFT,8.0,150.0,162.0,156.0\n")
import shutil
shutil.copy(pbp, os.path.join(rd, "pipebook_demo.csv"))
r = json.load(open(os.path.join(rd, "run.json")))
r["pipebook"] = {"path": "pipebook_demo.csv", "launcher_at_m": 0.0}
r["distance"] = {"method": "anchors", "anchors": [[0, 0.0], [22500, 52.5], [80000, 190.0]], "extrapolate": True}
json.dump(r, open(os.path.join(rd, "run.json"), "w"), indent=1)
if os.path.exists(os.path.join(rd, "marks.json")):
    os.remove(os.path.join(rd, "marks.json"))
w.open_run(rd)
st = w.store
st.add(Mark("LAUNCHER", 0, comment="tool start"))
st.add(Mark("BEND_FIELD", 21500, 23500, pipebook_ref="B01", pipebook_m=52.5, clock="", comment="HL 20 deg"))
for c in (21200, 23700, 26200):
    st.add(Mark("GIRTH_WELD", c, file_no=2))
st.add(Mark("VALVE", 31000, comment="MLV-01", clock="12:00"))
w.marks_changed()
w.viewer.cmb_axis.setCurrentText("Distance (m)")
w.viewer.show_file(2)
shot(w, "03_viewer_marks_pipebook.png")

d = dialogs.DistanceDialog(w.run, w.store, w.dist, w.pipebook, w); d.show(); d._from_marks(); shot(d, "04_distance_dialog.png"); d.close()
cands = w.viewer.suggest_bends()
sd = dialogs.SuggestionsDialog(w.viewer, cands, "BEND", w); sd.show(); shot(sd, "05_bend_suggestions.png"); sd.close()
wc = w.viewer.suggest_welds()
sd = dialogs.SuggestionsDialog(w.viewer, wc, "GIRTH_WELD", w); sd.show(); shot(sd, "06_weld_suggestions.png"); sd.close()

im = dialogs.ImportDialog(w); im.show()
im.cmb_profile.setCurrentIndex(max(0, im.cmb_profile.findText("26in EGP (AEGP) - raw MCU logs  [built-in]")))
im.ed_src.setText(src); im._scan(); im.ed_run.setText(rd)
im.log.appendPlainText(f"Stitching {src}\n -> {rd}\n profile: 26in EGP (AEGP) - raw MCU logs\n4 files to stitch (0 already done)\n"
                       "file 1: 20000 rows, OK (0.6 s)\nfile 2: 20000 rows, OK (0.6 s)\nfile 3: 20000 rows, OK (0.6 s)\n"
                       "file 4: 20000 rows, ODO NOT WORKING missing=ODO (0.5 s)\n\nDONE: 4 files, 80,000 rows")
im.bar.setMaximum(4); im.bar.setValue(4)
shot(im, "07_import_dialog.png"); im.close()
pe = dialogs.ProfileEditor(w); pe.show(); shot(pe, "08_profile_editor.png")
wz = dialogs.ProfileWizard(pe); wz.show(); shot(wz, "09_profile_wizard.png"); wz.close(); pe.close()
ed = dialogs.ExportDialog(w.run, w.store, w); ed.show(); shot(ed, "10_export_dialog.png"); ed.close()
print("all screenshots done")
