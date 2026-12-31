"""Command line interface (batch use, no GUI).

  vdt-studio-cli profiles
  vdt-studio-cli validate <profile.json>
  vdt-studio-cli stitch --profile <json> --src <raw folder> --run <run folder> [--files 49-60] [--workers 4]
  vdt-studio-cli info <run folder>
  vdt-studio-cli export <run folder> --out <folder> [--single] [--files 49-60] [--pdf] [--features]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from . import APP_NAME, __version__
from .profiles import profile as prof


def parse_range(s):
    """File numbers of a text like "49-120,200"; None (all files) for no text, ValueError for a wrong one."""
    if not s:
        return None
    out = set()
    for part in s.split(","):
        part = part.strip()
        if "-" in part:
            a, b = (int(x) for x in part.split("-"))
            if a > b:
                raise ValueError(f"the range {part} runs backwards")
            out.update(range(a, b + 1))
        elif part:
            out.add(int(part))
    if not out:
        raise ValueError("no file number in the text")
    return sorted(out)


def files_arg(s):
    """parse_range for --files: a wrong text ends in a usage message, not a traceback."""
    try:
        return parse_range(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} must look like 49-120,200") from None


def open_run(path):
    """The run in a folder; a folder that is not a run ends in its message and exit code 1, not a traceback."""
    from .storage.run import Run
    try:
        return Run(path)
    except FileNotFoundError as x:
        sys.exit(str(x))


def main(argv=None):
    from .logsetup import setup_logging
    setup_logging()
    ap = argparse.ArgumentParser(prog="vdt-studio-cli", description=f"{APP_NAME} v{__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("profiles")
    v = sub.add_parser("validate"); v.add_argument("profile")
    s = sub.add_parser("stitch")
    s.add_argument("--profile", required=True); s.add_argument("--src", required=True)
    s.add_argument("--run", required=True); s.add_argument("--files", type=files_arg)
    s.add_argument("--workers", type=int); s.add_argument("--max-fill", type=int)
    s.add_argument("--odo-last-file", type=int); s.add_argument("--force", action="store_true")
    i = sub.add_parser("info"); i.add_argument("run")
    e = sub.add_parser("export"); e.add_argument("run"); e.add_argument("--out", required=True)
    e.add_argument("--single", action="store_true"); e.add_argument("--files", type=files_arg)
    e.add_argument("--pdf", action="store_true"); e.add_argument("--features", action="store_true")
    e.add_argument("--no-csv", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "profiles":
        for label, path in prof.list_profiles():
            print(f"{label}\n    {path}")
    elif a.cmd == "validate":
        try:
            with open(a.profile, encoding="utf-8") as fh:
                errs = prof.validate(json.load(fh))
        except OSError as x:
            errs = [f"The file cannot be read: {x.strerror or x}"]
        except ValueError as x:                            # a JSON mistake (with its line and column) or not UTF-8 text
            errs = [f"The file is not valid JSON: {x}"]
        print("OK" if not errs else "\n".join("- " + x for x in errs))
        return 1 if errs else 0
    elif a.cmd == "stitch":
        from .stitch.stitcher import stitch_run
        p = prof.load(a.profile)
        errs = prof.validate(p.raw)
        if errs:
            print("Profile has problems:\n" + "\n".join("- " + x for x in errs)); return 1
        run = stitch_run(p, a.src, a.run, files=a.files, workers=a.workers, max_fill=a.max_fill,
                         odo_last_file=a.odo_last_file if a.odo_last_file is not None else "profile",
                         force=a.force, progress=lambda d, t, m: print(f"[{d}/{t}] {m}", flush=True))
        print(f"run ready: {run.dir}  files={len(run.files)} rows={run.total_rows:,}")
    elif a.cmd == "info":
        r = open_run(a.run)
        print(json.dumps({k: r.meta.get(k) for k in ("app_version", "source", "total_rows", "indexed")}, indent=1))
        print("profile:", r.profile.name, "| files:", len(r.files), "| columns:", len(r.columns))
    elif a.cmd == "export":
        from .features.marks import MarkStore
        from .export import exporters as ex
        import os
        r = open_run(a.run)
        os.makedirs(a.out, exist_ok=True)
        if not a.no_csv:
            ex.export_stitched_csv(r, a.out, files=a.files, single_file=a.single,
                                   progress=lambda d, t, m: print(f"[{d}/{t}] {m}", flush=True))
        st = MarkStore(r.marks_path)
        if a.features:
            ex.export_features_csv(r, st, os.path.join(a.out, "FEATURES.csv"))
            ex.export_features_csv(r, st, os.path.join(a.out, "BENDS.csv"), bends_only=True)
            ex.export_anchors_csv(r, os.path.join(a.out, "DISTANCE_ANCHORS.csv"))
        if a.pdf:
            ex.export_pdf_report(r, st, os.path.join(a.out, "RUN_REPORT.pdf"))
        print("export done:", a.out)
    return 0


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
