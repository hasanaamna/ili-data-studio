# Agreed build prompt (Dec 15, 2026)

Build "VDT ILI Data Studio", an offline desktop software for in-line inspection tool data (EGP/caliper and MFL).
One installable program for Windows laptops with no internet: imports raw logs from any VDT tool size (6" to 56"),
stitches and cleans them, shows the data, lets the user mark features, and exports reports.

1. Codebase: Python + PySide6, NumPy/Pandas, PyQtGraph; PyInstaller + Inno Setup; modular layout; tool profiles
   as JSON with a GUI editor; streaming / per-file processing and Parquet storage with an overview level;
   stitching rules (master COUNTER, FILE_NO, RAW_COUNTER, no skipped counter, forward-fill + REMARKS,
   ODO NOT WORKING); display-only sensor repair; distance from ODO or bend calibration against the pipe book;
   bend suggestions to confirm; unit tests, version on every export, log file.
2. Viewer and features: one data log per screen with Next/Prev, zoom/pan, normal/amplified, red-dot anomalies,
   turn strip, pipe book overlay with next bend and distance ahead; feature marking with clock and comments;
   exports (stitched CSV, feature/bend list, anchors, PDF report).
3. User manual: PDF + built-in help with screenshots.
Acceptance: installs and runs offline on Windows; the 26" EGP 17 km run imports and matches the current stitched
output; a second tool size works through a new profile alone.
