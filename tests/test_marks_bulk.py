"""Marks stored many at a time: Accept all shown makes one save and one redraw, and the same marks as accepting one by one."""
import json
import os
from dataclasses import asdict
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from vdt_studio.features.marks import Mark, MarkStore, _as_dict
from vdt_studio.processing import detect


def plain(store):
    """The marks of a store without what differs between two stores (id and time of creation)."""
    return [{k: v for k, v in _as_dict(m).items() if k not in ("id", "created")} for m in store.marks]


def sample_marks():
    return [Mark("GIRTH_WELD", 900, comment="a", source="suggested"), Mark("GIRTH_WELD", 100, comment="b", source="suggested"),
            Mark("BEND_FIELD", 500, 700, comment="c", pipebook_ref="B1", pipebook_m=12.5), Mark("GIRTH_WELD", 100, comment="same counter"),
            Mark("LAUNCHER", 5), Mark("RECEIVER", 1000), Mark("LAUNCHER", 7, comment="the second launcher")]


def test_the_file_is_written_as_before_without_the_deep_copy(tmp_path):
    st = MarkStore(str(tmp_path / "marks.json"))
    for m in sample_marks()[:4]:
        st.add(m)
    old_way = json.dumps({"marks": [asdict(m) for m in st.marks]}, indent=1)         # what save() wrote with dataclasses.asdict
    assert open(tmp_path / "marks.json", encoding="utf-8").read() == old_way
    assert [m.counter for m in MarkStore(str(tmp_path / "marks.json")).marks] == [100, 100, 500, 900]


def test_add_many_gives_the_marks_add_gives_one_by_one(tmp_path):
    one = MarkStore(str(tmp_path / "one.json"))
    for m in sample_marks():
        one.add(m)
    many = MarkStore(str(tmp_path / "many.json"))
    got = many.add_many(sample_marks())
    assert len(got) == 7 and plain(many) == plain(one)                    # same order (ties in the order added), same launcher / receiver
    assert [m.type for m in many.marks if m.type in ("LAUNCHER", "RECEIVER")] == ["LAUNCHER", "RECEIVER"]
    assert [m.comment for m in many.marks if m.type == "LAUNCHER"] == ["the second launcher"]
    again = MarkStore(str(tmp_path / "many.json"))                         # and the file holds them
    assert plain(again) == plain(one)


def test_add_many_is_one_undo_step_and_an_empty_list_changes_nothing(tmp_path):
    st = MarkStore(str(tmp_path / "m.json"))
    st.add(Mark("GIRTH_WELD", 50))
    before = open(tmp_path / "m.json", encoding="utf-8").read()
    assert st.add_many([]) == [] and open(tmp_path / "m.json", encoding="utf-8").read() == before and len(st._undo) == 1
    st.add_many(sample_marks())
    assert len(st.marks) == 7 and len(st._undo) == 2                      # 1 + 6: the second launcher replaced the first
    assert st.undo() and [m.counter for m in st.marks] == [50]             # the whole batch is undone at once
    assert not st.undo() or len(st.marks) == 0


def test_a_snapshot_is_not_changed_by_later_edits(tmp_path):
    st = MarkStore(str(tmp_path / "m.json"))
    m = Mark("GIRTH_WELD", 50, comment="first")
    st.add(m)
    st.update(m.id, comment="second")
    assert st.undo() and st.marks[0].comment == "first" and st.marks[0] is not m
    st.update(st.marks[0].id, comment="third")
    st.add_many([Mark("GIRTH_WELD", 60)])
    assert st.undo() and [x.comment for x in st.marks] == ["third"]


def test_update_many_is_update_for_each(tmp_path):
    a, b = MarkStore(str(tmp_path / "a.json")), MarkStore(str(tmp_path / "b.json"))
    ms = [Mark("BEND_FIELD", 100 * i, 100 * i + 50, id=f"id{i}") for i in range(1, 6)]
    for st in (a, b):
        for m in ms:
            st.add(Mark(**asdict(m)))
    ups = [("id2", {"pipebook_ref": "B2", "pipebook_m": 20.0}), ("id5", {"pipebook_ref": "B5", "pipebook_m": 50.5}), ("nope", {"comment": "x"})]
    for mid, kw in ups:
        a.update(mid, **kw)
    n_undo = len(b._undo)
    b.update_many(ups)
    assert plain(a) == plain(b) and len(b._undo) == n_undo + 1
    b.update_many([])
    assert len(b._undo) == n_undo + 1
    assert b.undo() and all(m.pipebook_ref == "" for m in b.marks)


def test_accept_all_in_the_window_marks_the_same_as_accepting_one_by_one(tmp_path, monkeypatch):
    """The real window on a sample run: Accept all shown against add_mark for each suggestion."""
    import shutil
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    import make_sample_run
    from vdt_studio.gui import dialogs, main_window as mw
    from vdt_studio.profiles import profile as prof
    from vdt_studio.stitch.stitcher import stitch_run
    src = tmp_path / "raw"
    make_sample_run.make(str(src), "egp26", nfiles=3, rows=4000, odo_files=2)
    base = stitch_run(prof.load(prof.BUILTIN_DIR / "egp26_raw.json"), str(src), str(tmp_path / "base"), workers=1)
    ini = str(tmp_path / "settings.ini")
    monkeypatch.setattr(mw, "QSettings", lambda *a: QSettings(ini, QSettings.IniFormat))
    cands = [detect.Candidate("GIRTH_WELD", 1000 + 700 * i, 1000 + 700 * i, 90.0 - i, f"auto weld {i}") for i in range(12)]
    cands += [detect.Candidate("GIRTH_WELD", 9000, 9000, 20.0, "weak one")]
    cands += [detect.Candidate("BEND", 3000, 3600, 70.0, "a bend")]

    def run_in(name, bulk):
        rd = tmp_path / name
        shutil.copytree(base.dir, rd)
        w = mw.MainWindow(open_path=str(rd))
        v, changed = w.viewer, []
        v.marks_changed.connect(lambda: changed.append(1))
        saves = []
        real_save = MarkStore.save
        monkeypatch.setattr(MarkStore, "save", lambda self: (saves.append(1), real_save(self))[1])
        d = dialogs.SuggestionsDialog(v, list(cands), "GIRTH_WELD")
        d.cmb_type.setCurrentText("GIRTH_WELD")
        if bulk:
            d._accept_all()
        else:
            for c in list(d._rows):
                d._mark(c)                                                  # one add_mark per suggestion, as before
        monkeypatch.setattr(MarkStore, "save", real_save)
        out = plain(w.store), len(saves), len(changed), list(w.store.marks), open(rd / "marks.json", encoding="utf-8").read()
        w.close()
        return out

    marks_bulk, saves_bulk, changes_bulk, objs, text = run_in("bulk", True)
    marks_each, saves_each, changes_each, _, _ = run_in("each", False)
    assert marks_bulk == marks_each and len(marks_bulk) == 13               # 12 welds and the bend, not the weak one
    assert saves_bulk == 1 and saves_each == 13 and changes_bulk == 1 and changes_each == 13
    assert all(m.source == "suggested" and m.file_no is not None and m.comment.startswith("suggested") for m in objs)
    assert json.loads(text)["marks"][0]["type"] in ("GIRTH_WELD", "BEND_FIELD")
