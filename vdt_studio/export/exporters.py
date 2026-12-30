"""Exports: stitched CSV, feature list, bend list, distance anchors, stitch report, PDF summary.

Every export folder gets EXPORT_INFO.json with the software version, profile,
run, distance method and time, and the PDF carries the version in its footer.
Raw data is exported as stitched (sensor repair is display only).
"""
from __future__ import annotations

import csv
import json
import os
import time

import numpy as np
import pandas as pd

from .. import APP_NAME, COMPANY, __version__
from ..processing.distance import DistanceModel
from ..stitch.stitcher import FILEMISS_BIT, FILLED_BIT, GAP_BIT


def mcu_names(run):
    return [m.name for m in run.profile.mcus] if run.profile.fmt == "raw_mcu_txt" else ["CSV"]


def flag_texts(run, flags):
    """FLAGS -> REMARKS text (same wording as the original EGP26 stitcher)."""
    names = mcu_names(run)
    odo = run.profile.odo_mcu
    cache = {}
    out = np.empty(len(flags), dtype=object)
    for u in np.unique(flags):
        u = int(u)
        filled = [nm for i, nm in enumerate(names) if u >> (FILLED_BIT + i) & 1]
        miss = [nm for i, nm in enumerate(names) if u >> (FILEMISS_BIT + i) & 1]
        gone = [nm for i, nm in enumerate(names) if u >> (GAP_BIT + i) & 1]
        r = []
        if filled:
            r.append("FILLED: " + " ".join(filled))
        mm = [m for m in miss + gone if m != odo]
        if mm:
            r.append("DATA MISSING: " + " ".join(mm))
        cache[u] = "; ".join(r)
    for u, txt in cache.items():
        out[flags == u] = txt
    return out


def stitched_frame(run, n, dist: DistanceModel | None = None):
    """One raw file as the legacy stitched layout:
    COUNTER, FILE_NO, RAW_COUNTER, <data columns>, DISTANCE_MM, ODO_STATUS, REMARKS."""
    df = run.load_file(n, cache=False)                  # an export reads every log once: nothing to keep
    cols = run.columns
    out = df[["COUNTER", "FILE_NO", "RAW_COUNTER"]].copy()
    for c in cols:
        v = df[c]
        if v.dtype == np.float32:
            v = v.astype(np.float64).round(6)
        out[c] = v
    if dist is not None and dist.available:
        out["DISTANCE_MM"] = np.round(dist.distance_m(df) * 1000.0, 1)
    else:
        out["DISTANCE_MM"] = np.nan
    out["ODO_STATUS"] = np.where(df["ODO_OK"].to_numpy() > 0, "OK", "ODO NOT WORKING")
    out["REMARKS"] = flag_texts(run, df["FLAGS"].to_numpy())
    return out


def whole_numbers_as_ints(df):
    """The frame with every float column that holds only whole numbers (sensor counts, flags, wheel counts) as int64.

    The text written is the same ("%.10g" of 1231.0 is 1231) but pandas writes integers many times faster than floats with a
    format: a data log of 90,000 rows takes 1.5 s instead of 10 s.  A column with a missing value, a fraction, a value of
    10 digits or more or a negative zero stays as it is, so every cell reads exactly as before."""
    out = df.copy(deep=False)
    for c in df.columns:
        v = df[c]
        if v.dtype.kind != "f":
            continue
        a = v.to_numpy()
        with np.errstate(all="ignore"):
            if len(a) and np.isfinite(a).all() and np.abs(a).max() < 1e10 and np.array_equal(a, np.rint(a)) \
                    and not (np.signbit(a) & (a == 0)).any():
                out[c] = a.astype(np.int64)
    return out


def write_csv(df, path, header=True, append=False):
    """df.to_csv(path, index=False, float_format="%.10g") - the same bytes, several times faster for a data log.

    The header is written by pandas.  The rows are written by Arrow's CSV writer (1 s instead of 3 s for 90,000 rows of 82
    columns) with the numbers made into text the way the float format of pandas does it.  Anything the Arrow route cannot do
    exactly - a column that is not a number or a text, a text that would need quotes, a failure of any kind - is written by
    pandas, so the file is never different, only slower."""
    mode = "a" if append else "w"
    df.head(0).to_csv(path, mode=mode, header=header, index=False)
    try:
        body = _csv_rows_arrow(df, path)
    except Exception:
        body = None
    if body is None:
        df.to_csv(path, mode="a", header=False, index=False, float_format="%.10g")
    else:
        with open(path, "ab") as f:
            f.write(body)


def _csv_rows_arrow(df, path):
    """The rows of df as CSV bytes (header not included), or None when they cannot be made exactly as pandas makes them."""
    import pyarrow as pa
    import pyarrow.csv as pacsv
    if df.shape[1] < 2 or not len(df):                  # a row of one empty field is written as "" by pandas
        return None
    cols = {}
    for name in df.columns:
        v = df[name]
        k = v.dtype.kind
        if k in "iu":
            cols[str(name)] = pa.array(v.to_numpy())
        elif k == "f":
            cols[str(name)] = pa.array(["" if x != x else "%.10g" % x for x in v.to_numpy().tolist()], type=pa.string())
        elif k in "OUS" or str(v.dtype) in ("str", "string"):
            cols[str(name)] = pa.array([None if x is None or x != x else str(x) for x in v.tolist()], type=pa.string())
        else:
            return None                                  # booleans, dates, ...: pandas spells them its own way
    if len(cols) != df.shape[1]:
        return None
    with open(path, "rb") as f:                          # the line ending pandas used for the header just written
        f.seek(0, os.SEEK_END)
        end = f.tell()
        f.seek(max(0, end - 2))
        tail = f.read()
    eol = "\r\n" if tail.endswith(b"\r\n") else "\n"
    import io
    sink = io.BytesIO()
    pacsv.write_csv(pa.table(cols), sink, pacsv.WriteOptions(include_header=False, quoting_style="none", eol=eol))
    return sink.getvalue()


def write_info(folder, run, what, extra=None):
    d = DistanceModel(run)
    info = {"software": APP_NAME, "version": __version__, "company": COMPANY,
            "exported": time.strftime("%Y-%m-%d %H:%M:%S"), "what": what, "run_folder": run.dir,
            "source": run.get("source"), "profile": run.profile.name, "distance_method": d.describe(),
            "launcher_counter": run.launcher_counter()}
    if extra:
        info.update(extra)
    p = os.path.join(folder, "EXPORT_INFO.json")
    old = []
    if os.path.exists(p):
        try:
            old = json.load(open(p)).get("history", [])
        except Exception:
            old = []
    info["history"] = (old + [{"time": info["exported"], "what": what}])[-50:]
    json.dump(info, open(p, "w"), indent=2)


def export_stitched_csv(run, folder, files=None, single_file=False, prefix=None, progress=None, cancel=None):
    os.makedirs(folder, exist_ok=True)
    dist = DistanceModel(run)
    prefix = prefix or _prefix(run)
    nums = [n for n in run.file_numbers if files is None or n in set(files)]
    written = []
    single = os.path.join(folder, f"{prefix}_STITCHED.csv") if single_file else None
    first = True
    for i, n in enumerate(nums):
        if cancel is not None and cancel.is_set():
            break
        df = whole_numbers_as_ints(stitched_frame(run, n, dist))
        if single:
            write_csv(df, single, header=first, append=not first)
            first = False
        else:
            p = os.path.join(folder, f"{prefix}_LOG_{n:03d}.csv")
            write_csv(df, p)
            written.append(p)
        if progress:
            progress(i + 1, len(nums), f"exported file {n}")
    if single:
        written = [single]
    export_column_map(run, folder, prefix)
    export_stitch_report(run, os.path.join(folder, f"{prefix}_STITCH_REPORT.csv"))
    write_info(folder, run, "stitched csv", {"files": len(nums), "single_file": single_file})
    return written


def _prefix(run):
    p = run.profile
    t = p.tool_type
    s = f"{int(p.size_inch):02d}" if p.size_inch else ""
    return f"{t}{s}"


def export_column_map(run, folder, prefix):
    nu = run.profile.not_used
    rows = [["COLUMN", "SOURCE", "STATUS"]]
    for c in ["COUNTER", "FILE_NO", "RAW_COUNTER"]:
        rows.append([c, "STITCHER", "USED"])
    src = {}
    for m in run.profile.mcus:
        for c in m.kept:
            src[c] = m.folder
    for c in run.columns:
        rows.append([c, src.get(c, "CSV EXPORT"), "NOT USED" if c in nu else "USED"])
    for c in ["DISTANCE_MM", "ODO_STATUS", "REMARKS"]:
        rows.append([c, "STITCHER", "USED"])
    with open(os.path.join(folder, f"{prefix}_COLUMN_MAP.csv"), "w", newline="") as fh:
        csv.writer(fh).writerows(rows)


def export_stitch_report(run, path):
    names = mcu_names(run)
    hdr = ["FILE_NO", "FIRST_COUNTER", "ROWS", "ODO_STATUS", "MISSING"]
    for s in names:
        hdr += [f"{s}_ROWS", f"{s}_BAD", f"{s}_DUP", f"{s}_FILLED", f"{s}_BLANK"]
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(hdr)
        for f in run.files:
            line = [f["n"], f["offset"], f["rows"], f.get("odo_status", ""), " ".join(f.get("missing", []))]
            for s in names:
                d = f.get("mcus", {}).get(s, {})
                if d.get("present"):
                    line += [d.get("rows", ""), d.get("bad", ""), d.get("dup", ""), d.get("filled", ""), d.get("blank", "")]
                else:
                    line += ["", "", "", "", ""]
            w.writerow(line)
    return path


def export_features_csv(run, store, path, bends_only=False):
    dist = DistanceModel(run)
    prof = run.profile
    rows = []
    for m in store.marks:
        if bends_only and not m.is_bend:
            continue
        n, rc = run.locate(m.counter)
        d = dist.at_counter(m.mid_counter) if dist.available else None
        rows.append({
            "TYPE": m.type, "COUNTER": m.counter, "COUNTER_END": m.counter_end if m.counter_end is not None else "",
            "MID_COUNTER": m.mid_counter, "FILE_NO": n, "RAW_COUNTER": rc,
            "DISTANCE_M": "" if d is None or d != d else round(d, 3),
            "CLOCK": m.clock, "PIPEBOOK_REF": m.pipebook_ref,
            "PIPEBOOK_M": "" if m.pipebook_m is None else m.pipebook_m,
            "DIST_MINUS_PIPEBOOK_M": "" if (d is None or d != d or m.pipebook_m is None) else round(d - m.pipebook_m, 3),
            "COMMENT": m.comment, "SOURCE": m.source, "ID": m.id})
    df = pd.DataFrame(rows, columns=["TYPE", "COUNTER", "COUNTER_END", "MID_COUNTER", "FILE_NO", "RAW_COUNTER",
                                     "DISTANCE_M", "CLOCK", "PIPEBOOK_REF", "PIPEBOOK_M", "DIST_MINUS_PIPEBOOK_M",
                                     "COMMENT", "SOURCE", "ID"])
    df.to_csv(path, index=False)
    write_info(os.path.dirname(path) or ".", run, "bend list" if bends_only else "feature list",
               {"marks": len(df), "tool": prof.name})
    return path


def export_anchors_csv(run, path):
    dist = DistanceModel(run)
    rows = []
    for c, m in dist.anchors:
        n, rc = run.locate(c)
        rows.append({"COUNTER": c, "FILE_NO": n, "RAW_COUNTER": rc, "DISTANCE_M": m})
    pd.DataFrame(rows, columns=["COUNTER", "FILE_NO", "RAW_COUNTER", "DISTANCE_M"]).to_csv(path, index=False)
    write_info(os.path.dirname(path) or ".", run, "distance anchors", {"anchors": len(rows)})
    return path


# ---------------------------------------------------------------------- PDF
def export_pdf_report(run, store, path, title=None):
    from xml.sax.saxutils import escape                  # a Paragraph reads its text as markup: "<" in a name is not a tag

    from reportlab.graphics.charts.lineplots import LinePlot
    from reportlab.graphics.shapes import Drawing, String
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    dist = DistanceModel(run)
    p = run.profile
    doc = SimpleDocTemplate(path, pagesize=landscape(A4), leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=title or f"{p.name} run report", author=COMPANY)
    el = [Paragraph(escape(title or f"ILI run summary - {p.name}"), ss["Title"]),
          Paragraph(f"{COMPANY} &middot; {APP_NAME} v{__version__} &middot; {time.strftime('%Y-%m-%d %H:%M')}", ss["Normal"]),
          Spacer(1, 6 * mm)]

    files = run.files
    rows = run.total_rows
    rate = p.raw.get("sample_rate_hz") or 0
    odo_bad = [f["n"] for f in files if f.get("odo_status") != "OK"]
    miss = [(f["n"], ",".join(f.get("missing", []))) for f in files if f.get("missing")]
    info = [["Run folder", run.dir], ["Raw source", run.get("source", "")],
            ["Tool profile", f"{p.name} ({p.tool_type}, {p.size_inch} in)"],
            ["Files", f"{len(files)} (file {files[0]['n']} to {files[-1]['n']})" if files else "0"],
            ["Rows (counters)", f"{rows:,}" + (f"  (~{rows / rate / 3600:.2f} h at {rate} Hz)" if rate else "")],
            ["Sensors", f"{len(run.sensor_columns)} ({len(p.not_used)} NOT USED)"],
            ["Odometer", f"not working in {len(odo_bad)} files" + (f": {_ranges(odo_bad)}" if odo_bad else "")],
            ["Missing MCU files", "; ".join(f"{n}:{m}" for n, m in miss[:30]) or "none"],
            ["Distance method", dist.describe()],
            ["Launcher counter", str(run.launcher_counter())],
            ["Marks", f"{len(store.marks)} ({len(store.bends())} bends)"]]
    el.append(_table(info, [55 * mm, 200 * mm], header=False))
    el.append(Spacer(1, 6 * mm))

    # overview chart: yaw and pitch vs distance or counter
    try:
        imu = [c for c in (p.imu.get("yaw"), p.imu.get("pitch")) if c and c in run.columns]
        ov = run.overview(imu + dist.needed_columns())
        if len(ov) and imu:
            step = max(1, len(ov) // 1500)
            ov = ov.iloc[::step]
            x = dist.distance_m(ov) if dist.available else ov["COUNTER"].to_numpy(float)
            xlab = "distance from launcher (m)" if dist.available else "COUNTER"
            dr = Drawing(260 * mm, 70 * mm)
            lp = LinePlot()
            lp.x, lp.y, lp.width, lp.height = 15 * mm, 10 * mm, 235 * mm, 52 * mm
            data, cols = [], [colors.HexColor("#1f6fb2"), colors.HexColor("#d9822b")]
            for c in imu:
                y = ov[c].to_numpy(float)
                ok = ~(np.isnan(x) | np.isnan(y))
                data.append(list(zip(x[ok].tolist(), y[ok].tolist())) or [(0, 0)])
            lp.data = data
            for i in range(len(data)):
                lp.lines[i].strokeColor = cols[i % 2]
                lp.lines[i].strokeWidth = 0.6
            dr.add(lp)
            dr.add(String(15 * mm, 65 * mm, f"{' / '.join(imu)} (blue / orange) vs {xlab}", fontSize=9))
            el.append(dr)
    except Exception as e:  # chart is optional
        el.append(Paragraph(escape(f"(overview chart not drawn: {e})"), ss["Normal"]))

    turns = _imu_turns(run)
    if turns:
        el.append(PageBreak())
        el.append(Paragraph("Turns found by the IMU along the odometer", ss["Heading2"]))
        el.append(Paragraph(f"{len(turns)} turns of 3 deg or more. A bend stays turned; a jolt comes back; a turn right after a "
                            "long stop may be the tool settling. The distance is the odometer of the Tool motion data.",
                            ss["Normal"]))
        el.append(Spacer(1, 3 * mm))
        t = [["Distance m", "Data log", "Counter", "Verdict", "Turn deg", "Plane", "Width m", "Stopped before (s)", "Note"]]
        for e in turns:
            t.append([f"{e.metres:,.1f}", e.log, f"{e.counter:,}", e.verdict, f"{e.angle:+.1f}",
                      "sideways" if e.plane == "yaw" else "up / down", f"{e.width:.0f}",
                      f"{e.stop_s:.0f}" if e.stop_s else "", (e.note or "")[:70]])
        el.append(_table(t, None))

    if store.marks:
        el.append(PageBreak())
        el.append(Paragraph("Features and bends", ss["Heading2"]))
        t = [["#", "Type", "File", "Raw counter", "Distance m", "Pipebook", "PB m", "Clock", "Comment"]]
        for i, m in enumerate(store.marks, 1):
            n, rc = run.locate(m.counter)
            d = dist.at_counter(m.mid_counter) if dist.available else float("nan")
            t.append([i, m.type, n, rc, "" if d != d else f"{d:.2f}", m.pipebook_ref,
                      "" if m.pipebook_m is None else f"{m.pipebook_m:.2f}", m.clock, (m.comment or "")[:60]])
        el.append(_table(t, None))

    el.append(PageBreak())
    el.append(Paragraph("Stitch statistics per file", ss["Heading2"]))
    names = mcu_names(run)
    t = [["File", "First counter", "Rows", "ODO"] + [f"{s} bad/fill/blank" for s in names]]
    for f in files:
        line = [f["n"], f"{f['offset']:,}", f"{f['rows']:,}", f.get("odo_status", "")]
        for s in names:
            d = f.get("mcus", {}).get(s, {})
            line.append(f"{d.get('bad', 0)}/{d.get('filled', 0)}/{d.get('blank', 0)}" if d.get("present") else "-")
        t.append(line)
    el.append(_table(t, None, small=True))

    def footer(canv, d):
        canv.saveState()
        canv.setFont("Helvetica", 7)
        canv.drawString(14 * mm, 8 * mm, f"{APP_NAME} v{__version__} | {p.name} | {run.dir}")
        canv.drawRightString(landscape(A4)[0] - 14 * mm, 8 * mm, f"page {d.page}")
        canv.restoreState()

    doc.build(el, onFirstPage=footer, onLaterPages=footer)
    write_info(os.path.dirname(path) or ".", run, "pdf report")
    return path


def _imu_turns(run):
    """The turns the IMU found along the odometer (model.events), in order of distance; [] when the Tool motion data of the run
    has not been built or cannot be read."""
    try:
        from ..model.runmodel import RunModel
        return sorted(RunModel.from_motion(run).bends, key=lambda e: e.metres)
    except Exception:
        return []


def _table(rows, widths, header=True, small=False):
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle
    t = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    st = [("FONT", (0, 0), (-1, -1), "Helvetica", 6.5 if small else 8),
          ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
          ("VALIGN", (0, 0), (-1, -1), "TOP")]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#123a5c")),
               ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
               ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 6.5 if small else 8)]
    else:
        st += [("FONT", (0, 0), (0, -1), "Helvetica-Bold", 8)]
    t.setStyle(TableStyle(st))
    return t


def _ranges(nums):
    nums = sorted(nums)
    out, a = [], None
    for i, n in enumerate(nums):
        if a is None:
            a = n
        if i == len(nums) - 1 or nums[i + 1] != n + 1:
            out.append(f"{a}" if a == n else f"{a}-{n}")
            a = None
    return ", ".join(out)
