"""The suggestions list and the whole-run weld search (offscreen)."""
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from vdt_studio.processing import detect


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _viewer(marked, has_distance=True):
    def add_marks(items, source="manual"):
        for t, c, c_end, comment in items:                                 # the same record as one add_mark call leaves
            marked.append(((t, c, c_end), {"comment": comment, "source": source}))
    return SimpleNamespace(run=SimpleNamespace(locate=lambda c: (7, c)),
                           metres_at_counter=(lambda c: c / 1000.0) if has_distance else (lambda c: None),
                           add_mark=lambda *a, **k: marked.append((a, k)), add_marks=add_marks, goto_counter=lambda *a, **k: None)


def test_the_list_hides_weak_suggestions_and_accept_all_takes_only_the_shown_ones():
    _app()
    from vdt_studio.gui import dialogs
    marked = []
    cands = [detect.Candidate("GIRTH_WELD", 12000, 12000, 95.0, "auto weld HIGH"),
             detect.Candidate("GIRTH_WELD", 24000, 24000, 30.0, "auto weld LOW: close"),
             detect.Candidate("GIRTH_WELD", 36000, 36000, 60.0, "auto weld MEDIUM")]
    d = dialogs.SuggestionsDialog(_viewer(marked), cands, "GIRTH_WELD")
    d.show()
    assert d.tbl.rowCount() == 2 and "1 weak ones hidden" in d.windowTitle() and "girth weld" in d.windowTitle()
    assert d.tbl.horizontalHeaderItem(3).text() == "Distance m" and d.tbl.item(0, 3).text() == "12.0"
    d.chk_weak.setChecked(True)
    assert d.tbl.rowCount() == 3 and d.tbl.item(1, 5).text() == "auto weld LOW: close"
    d.chk_weak.setChecked(False)
    d._accept_all()
    assert [a[0][1] for a in marked] == [12000, 36000]                     # the weak one was not marked
    assert marked[0][1]["comment"] == "suggested 95%: auto weld HIGH" and marked[0][1]["source"] == "suggested"
    assert d.tbl.rowCount() == 0 and len(d.cands) == 1 and not d.isHidden()
    d.chk_weak.setChecked(True)
    d.tbl.selectRow(0)
    d._accept()
    assert len(marked) == 3 and d.cands == []
    d.close()


def test_the_list_has_no_distance_column_without_a_distance():
    _app()
    from vdt_studio.gui import dialogs
    d = dialogs.SuggestionsDialog(_viewer([], has_distance=False), [detect.Candidate("BEND", 100, 900, 85.0, "x")], "BEND")
    assert d.tbl.columnCount() == 5 and not d.chk_weak.isVisibleTo(d)
    d.tbl.selectRow(0)
    d._reject()
    assert d.cands == [] and d.tbl.rowCount() == 0


def test_the_whole_run_search_runs_on_a_helper_thread_and_can_be_cancelled():
    import threading
    from PySide6.QtCore import QTimer
    _app()
    from vdt_studio.gui import dialogs
    seen = {}

    def search(progress=None, cancel=None):
        seen["thread"] = threading.current_thread() is threading.main_thread()
        for i in range(3):
            progress(i, 3, f"data log {i}")
        return [detect.Candidate("GIRTH_WELD", 5, 5, 90.0, "")]
    d = dialogs.WeldRunDialog(SimpleNamespace(suggest_welds_run=search))
    QTimer.singleShot(8000, d.reject)                                  # the safety net of the test
    assert d.exec() == dialogs.QDialog.Accepted
    assert seen["thread"] is False and len(d.cands) == 1 and d.bar.maximum() == 3

    release = threading.Event()

    def slow(progress=None, cancel=None):
        progress(0, 5, "data log 1")
        while not cancel.is_set():
            release.wait(0.01)
        return []
    d = dialogs.WeldRunDialog(SimpleNamespace(suggest_welds_run=slow))
    QTimer.singleShot(300, d.reject)                                   # the close button asks it to stop first
    QTimer.singleShot(8000, release.set)
    assert d.exec() == dialogs.QDialog.Rejected and d.cands is None
