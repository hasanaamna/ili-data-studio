"""The whole-file reader of the raw MCU logs must give exactly what the line by line reader gives, for every kind of file:
the plain ones (read whole, about ten times faster) and the odd ones (declined, read line by line)."""
import json
import os
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from vdt_studio.profiles import profile as prof
from vdt_studio.readers import raw_txt

NV = 4
KEEP = [0, 1, 3]


def line(counter, vals=(1, 2, 3, 4), pre="$", suf="#", delim=","):
    return pre + delim.join([str(counter)] + [str(v) for v in vals]) + suf


def lines(n=50, **kw):
    return [line(i, (1000 + i, 2000 + 2 * i, 3, 4000 - i), **kw) for i in range(n)]


def put(tmp_path, data, name="f.txt"):
    p = tmp_path / name
    p.write_bytes(data if isinstance(data, bytes) else data.encode("latin-1"))
    return str(p)


def same(a, b):
    return (np.array_equal(a[0], b[0]) and a[0].dtype == b[0].dtype and a[1].shape == b[1].shape and a[1].dtype == b[1].dtype
            and np.array_equal(a[1], b[1]) and a[2] == b[2])


def check(tmp_path, data, whole, keep=KEEP, nv=NV, prefix="$", suffix="#", delim=",", encoding="latin-1"):
    """Both readers on the same file: the answers are identical, and the file is read whole (or not) as expected."""
    p = put(tmp_path, data)
    old = raw_txt.read_mcu_file_by_lines(p, nv, keep, prefix, suffix, delim, encoding)
    got = raw_txt._read_whole(p, nv, keep, prefix, suffix, delim, encoding)
    assert (got is not None) == whole
    if got is not None:
        assert same(got, old)
    assert same(raw_txt.read_mcu_file(p, nv, keep, prefix, suffix, delim, encoding), old)
    return old


def test_plain_files_are_read_whole_and_give_the_same_numbers(tmp_path):
    ls = lines()
    c, v, st = check(tmp_path, "\n".join(ls) + "\n", True)
    assert len(c) == 50 and v.shape == (50, 3) and st == {"lines": 50, "bad": 0, "dup": 0}
    assert v[7].tolist() == [1007.0, 2014.0, 3993.0]
    check(tmp_path, "\r\n".join(ls) + "\r\n", True)                                   # Windows line ends, as the real logs have
    check(tmp_path, "\n".join(ls), True)                                              # no line end after the last line
    check(tmp_path, "\r\n".join(ls), True)
    check(tmp_path, "\n".join(lines(pre="", suf="")) + "\n", True, prefix="", suffix="")        # no marks at all
    check(tmp_path, "\n".join(lines(pre="", suf="")) + "\n", True)                    # marks wanted but none in the file
    check(tmp_path, "\n".join(lines(pre="@", suf=";", delim="|")) + "\n", True, prefix="@", suffix=";", delim="|")
    check(tmp_path, "\n".join(ls) + "\n", True, keep=[3, 0, 3, 1])                    # any order, repeats
    check(tmp_path, "\n".join(ls) + "\n", True, encoding="cp1252")
    check(tmp_path, "\n".join(ls) + "\n", True, encoding="utf-8")
    check(tmp_path, line(5) + "\n", True)                                             # one line


def test_numbers_with_sign_decimals_zeros_and_repeated_counters(tmp_path):
    rows = [line(0, (6.84, -0.95, 41.31, 1.0)), line(1, (-154.08, 3.63, -80.0, 0.01)), line(2, ("007", "-0", "0.5", "123456789012")),
            line(2, (9, 9, 9, 9)), line(1, (8, 8, 8, 8)), line(10, (0.1, 0.2, 0.3, 0.30000000000000004)), line("0003", (1, 2, 3, 4))]
    c, v, st = check(tmp_path, "\r\n".join(rows) + "\r\n", True)
    assert c.tolist() == [0, 1, 2, 2, 1, 10, 3] and st["dup"] == 2 and v[0].tolist() == [6.84, -0.95, 1.0] and v[2, 1] == 0.0
    big = [line(i, (i * 1.5, -i, 2, 3)) for i in range(2000)]
    check(tmp_path, "\n".join(big) + "\n", True)


def test_a_value_outside_the_kept_columns_is_not_looked_at_as_long_as_the_file_is_plain(tmp_path):
    rows = lines(10)
    rows[3] = line(3, (5, 6, "12345678901234567890", 7))                              # a huge number in a column that is not kept
    check(tmp_path, "\n".join(rows) + "\n", True)


@pytest.mark.parametrize("name,rows", [
    ("a line with too few fields", lines(8)[:4] + ["$4,1,2#"] + lines(8)[5:]),
    ("a line with too many fields", lines(8)[:4] + ["$4,1,2,3,4,5#"] + lines(8)[5:]),
    ("a letter in a kept value", lines(8)[:4] + ["$4,1,x,3,4#"] + lines(8)[5:]),
    ("a letter in a value that is not kept", lines(8)[:4] + ["$4,1,2,x,4#"] + lines(8)[5:]),
    ("an exponent", lines(8)[:4] + ["$4,1e3,2,3,4#"] + lines(8)[5:]),
    ("a plus sign", lines(8)[:4] + ["$4,+1,2,3,4#"] + lines(8)[5:]),
    ("a space in a number", lines(8)[:4] + ["$4, 1,2,3,4#"] + lines(8)[5:]),
    ("a space before the line", lines(8)[:4] + [" $4,1,2,3,4#"] + lines(8)[5:]),
    ("an empty value", lines(8)[:4] + ["$4,1,,3,4#"] + lines(8)[5:]),
    ("a decimal point at the end of a number", lines(8)[:4] + ["$4,1.,2,3,4#"] + lines(8)[5:]),
    ("a decimal point at the start of a number", lines(8)[:4] + ["$4,.5,2,3,4#"] + lines(8)[5:]),
    ("a decimal point after a minus sign", lines(8)[:4] + ["$4,-.5,2,3,4#"] + lines(8)[5:]),
    ("two decimal points", lines(8)[:4] + ["$4,1.2.3,2,3,4#"] + lines(8)[5:]),
    ("a minus sign inside a number", lines(8)[:4] + ["$4,1-2,2,3,4#"] + lines(8)[5:]),
    ("a lonely minus sign", lines(8)[:4] + ["$4,-,2,3,4#"] + lines(8)[5:]),
    ("a negative counter", lines(8)[:4] + ["$-4,1,2,3,4#"] + lines(8)[5:]),
    ("a counter with a decimal point", lines(8)[:4] + ["$4.5,1,2,3,4#"] + lines(8)[5:]),
    ("a counter that is not a number", lines(8)[:4] + ["$4x,1,2,3,4#"] + lines(8)[5:]),
    ("a blank line in the middle", lines(8)[:4] + [""] + lines(8)[5:]),
    ("a line of spaces", lines(8)[:4] + ["   "] + lines(8)[5:]),
    ("only the marks on a line", lines(8)[:4] + ["$#"] + lines(8)[5:]),
    ("the start mark missing on one line", lines(8)[:4] + ["4,1,2,3,4#"] + lines(8)[5:]),
    ("the end mark missing on one line", lines(8)[:4] + ["$4,1,2,3,4"] + lines(8)[5:]),
    ("a start mark inside a line", lines(8)[:4] + ["$4,1,$2,3,4#"] + lines(8)[5:]),
    ("an end mark inside a line", lines(8)[:4] + ["$4,1,2#,3,4#"] + lines(8)[5:]),
    ("a byte above 127 in a value that is not kept", lines(8)[:4] + ["$4,1,2,\xb23,4#"] + lines(8)[5:]),
    ("text instead of data", ["Counter,Roll,Pitch", "abc"]),
])
def test_odd_files_are_declined_and_read_line_by_line_with_the_same_answer(tmp_path, name, rows):
    for end in ("\n", "\r\n"):
        check(tmp_path, end.join(rows) + end, False)


def test_a_lone_carriage_return_and_empty_files(tmp_path):
    ls = lines(6)
    check(tmp_path, "\r".join(ls) + "\r", False)                                      # a line end for the line reader
    check(tmp_path, ls[0] + "\r\n" + ls[1] + "\r" + ls[2] + "\n", False)
    check(tmp_path, b"", False)
    check(tmp_path, "\n\n  \n", False)
    check(tmp_path, "\n".join(ls) + "\n\n\n", False)                                  # blank lines at the end are skipped by the line reader


def test_settings_the_whole_file_reader_does_not_cover(tmp_path):
    ls = "\n".join(lines()) + "\n"
    check(tmp_path, ls, False, encoding="cp437")                                     # reads the same text, but is not on the list
    check(tmp_path, ls, False, keep=[])
    assert raw_txt._read_whole(put(tmp_path, ls), NV, [0, 7], "$", "#", ",", "latin-1") is None      # a column the profile does not have
    check(tmp_path, ls, False, prefix="$$")
    check(tmp_path, ls, False, delim=",,")
    check(tmp_path, ls, False, prefix="1")
    check(tmp_path, ls, False, prefix=",")
    check(tmp_path, ls, False, delim=".")


def test_a_run_stitched_with_either_reader_is_the_same(tmp_path, monkeypatch):
    import make_sample_run
    from vdt_studio.stitch.stitcher import stitch_run
    builtin = Path(prof.__file__).parent / "builtin"
    src = tmp_path / "raw"
    make_sample_run.make(str(src), "egp26", nfiles=2, rows=4000)
    p = prof.load(builtin / "egp26_raw.json")
    fast = stitch_run(p, str(src), str(tmp_path / "fast"), workers=1)
    monkeypatch.setattr(raw_txt, "_read_whole", lambda *a, **k: None)                # the line reader only
    slow = stitch_run(p, str(src), str(tmp_path / "slow"), workers=1)
    for f in fast.files:
        a = pq.read_table(os.path.join(fast.parts_dir, "part_%05d.parquet" % f["n"]))
        b = pq.read_table(os.path.join(slow.parts_dir, "part_%05d.parquet" % f["n"]))
        assert a.schema.equals(b.schema) and a.num_rows == b.num_rows == f["rows"]
        for name in a.column_names:                                                    # bit for bit, so missing values (NaN) count too
            assert a.column(name).to_numpy().tobytes() == b.column(name).to_numpy().tobytes(), name
        sa = json.load(open(os.path.join(fast.parts_dir, "stats_%05d.json" % f["n"])))
        sb = json.load(open(os.path.join(slow.parts_dir, "stats_%05d.json" % f["n"])))
        sa.pop("seconds"), sb.pop("seconds")
        assert sa == sb


def test_the_sample_logs_are_read_whole_unless_they_have_corrupt_lines(tmp_path):
    import make_sample_run
    src = tmp_path / "raw"
    make_sample_run.make(str(src), "egp26", nfiles=2, rows=3000)               # the generator writes a few corrupt lines on purpose
    p = prof.load(Path(prof.__file__).parent / "builtin" / "egp26_raw.json")
    inp = p.input
    whole = declined = 0
    for m in p.mcus:
        folder = os.path.join(str(src), m.folder)
        for name in sorted(os.listdir(folder)):
            fp = os.path.join(folder, name)
            got = raw_txt._read_whole(fp, m.nvals, m.keep_idx, inp["line_prefix"], inp["line_suffix"], inp["delimiter"], inp["encoding"])
            plain = b"garbage" not in open(fp, "rb").read()
            assert (got is not None) == plain, (m.name, name)
            old = raw_txt.read_mcu_file_by_lines(fp, m.nvals, m.keep_idx, inp["line_prefix"], inp["line_suffix"], inp["delimiter"], inp["encoding"])
            assert same(raw_txt.read_mcu_file(fp, m.nvals, m.keep_idx, inp["line_prefix"], inp["line_suffix"], inp["delimiter"], inp["encoding"]), old)
            whole += got is not None
            declined += got is None
    assert whole >= 3 and declined >= 1


def test_the_overview_is_the_same_file_whatever_the_number_of_readers(tmp_path, monkeypatch):
    """The overview is written while the next parts are read: the file must not depend on how many are read ahead."""
    import hashlib
    import make_sample_run
    from vdt_studio.stitch.stitcher import stitch_run
    from vdt_studio.storage import run as run_mod
    src = tmp_path / "raw"
    make_sample_run.make(str(src), "egp26", nfiles=5, rows=2500)
    run = stitch_run(prof.load(Path(prof.__file__).parent / "builtin" / "egp26_raw.json"), str(src), str(tmp_path / "run"), workers=1)
    path = os.path.join(run.dir, "overview.parquet")
    md5 = lambda: hashlib.md5(open(path, "rb").read()).hexdigest()
    first = md5()
    got = pq.read_table(path)
    assert got.num_rows == sum(len(range(0, f["rows"], 40)) for f in run.files) and got.column_names[0] == "COUNTER"
    for readers in (1, 2, 7):
        monkeypatch.setattr(run_mod, "OVERVIEW_READERS", readers)
        seen = []
        run.build_overview(progress=lambda i, n, m: seen.append(i))
        assert md5() == first and seen == [0] and not os.path.exists(path + ".tmp")
    c = got.column("COUNTER").to_numpy()
    assert (c[1:] > c[:-1]).all()                                        # in the order of the run
