# VDT ILI Data Studio 1.0.0

Offline Windows desktop software for VDT in-line inspection tool data (EGP / caliper / MFL).
VDT Pipeline Integrity Solutions Pvt Ltd.

* Imports raw logs of **any tool size** through **tool profiles** (JSON, no code change; GUI editor + wizard).
* Stitches on the master COUNTER per file (FILE_NO, RAW_COUNTER kept, no counter skipped, forward-fill with
  REMARKS, ODO NOT WORKING rows), one data log at a time, stored as compressed Parquet: **any data size**
  (500+ files / 50M+ rows on an 8 GB laptop).
* Viewer: one data log per screen, Next/Prev, whole-run overview, zoom/pan, normal / amplified signal,
  red-dot anomalies, sensor repair for display, roll/pitch/yaw strip, pipe book lane + next-bend bar.
* 2D bend view (panel at the right of the viewer, follows the pointer): all 30 working sensors on a ring, each against its
  own level in the pipe before and after (closed / open / quiet), how often the half-and-half split occurs in the run, the
  IMU turn nearest to the pointer, and lists that jump to the IMU bends and to the places where the sensors lean most.
* Run map tab (View > Run map, Ctrl+1): the whole run by odometer distance on one screen: speed, how far the heading turned,
  all-sensor bumps, weld marks (coloured by their distance to the previous mark), turns found from yaw / pitch along the
  odometer (bend, possible bend, jolt, after a long stop), pipe book bends moved by a fitted scale, and stops. Click a row or
  double-click the map to open that place in the data viewer. One odometer table for the Run map, the pointer readout, the
  marks table and the exports.
* Tool motion tab (View > Tool motion replay, Ctrl+3): how the tool moved log by log, in 2D and 3D. Speed from the
  odometer wheels, stops and "stuck and shoot" restarts, lurching, the all-sensor bumps and your weld marks, with a
  whole-run overview. Built once per run into `<run>/motion`; the run's own files are never changed. The same build
  writes the odometer distance of every row, which the viewer shows next to the mouse pointer (`odo 660.18 m`).
* Feature marking (launcher, receiver, bends, welds, valves, tees, AGMs, dents, custom) with clock position,
  pipe book matching, bend / weld suggestions to confirm (welds: every working arm kicking together, spacing checked on
  the odometer, also for the whole run; bends: the turns the IMU finds along the odometer).
* Distance from odometer or from anchors (launcher + bends matched to the pipe book).
* Exports: stitched CSV (legacy 82-column layout for the 26in tool), column map, stitch report,
  feature / bend lists, distance anchors, PDF report, EXPORT_INFO.json with the version.
* User manual: `docs/VDT_ILI_Data_Studio_User_Manual.pdf` (also built in: Help > User manual, F1).

## Layout

```
vdt_studio/
  profiles/   profile.py (load, validate, wizard) + builtin/*.json tool profiles
  readers/    raw_txt.py  ($counter,v1..vN# MCU logs; whole-file Arrow reader with the line reader as fallback)
  stitch/     stitcher.py (raw_mcu_txt and csv_export formats, parallel, resumable)
  storage/    run.py      (run folder: run.json, parts/*.parquet, overview.parquet, marks.json, run.log)
  processing/ distance.py, sensors.py (repair, amplify, anomalies), detect.py (bend / weld suggestions, clock)
  features/   marks.py, pipebook.py
  export/     exporters.py (CSV, PDF)
  gui/        main_window.py, viewer.py, runmap_tab.py, motion_tab.py, dialogs.py, workers.py
  model/      runmodel.py (the run as one model: odometer, heading, bumps), events.py (turns, stops, weld spacing, pipe book fit)
  motion/     builder.py (tool motion data of a run), server.py (local read-only page server)
  resources/  manual/ (built-in help), motion/index.html (the 2D / 3D replay page)
  cli.py, app.py, logsetup.py
tests/        pytest suite (synthetic runs for the 26in and 8in profiles, CSV export format)
tools/        make_sample_run.py, compare_with_legacy.py, make_builtin_profiles.py, build_manual.py, make_screenshots.py
build/        build_windows.bat, download_wheels.bat, vdt_studio.spec (PyInstaller), installer.iss (Inno Setup)
docs/         USER_MANUAL.md, VDT_ILI_Data_Studio_User_Manual.pdf, img/
```

## Run from source

```
py -3 -m pip install -r requirements.txt
py run_studio.py                      (GUI)
py run_studio.py --cli stitch --profile vdt_studio\profiles\builtin\egp26_raw.json --src "E:\...\Full_Run" --run "E:\...\EGP26_RUN"
```

## Build the Windows program (one time, on any Windows PC with Python 3.11/3.12 64-bit)

```
build\build_windows.bat               (online)
build\download_wheels.bat             (online PC)  then  build\build_windows.bat offline   (offline PC)
```

Output: `dist\VDT_ILI_Data_Studio\` (portable folder: `VDT_ILI_Data_Studio.exe` GUI + `VDT_ILI_Studio_CLI.exe`)
and, if Inno Setup 6 is installed, `dist\VDT_ILI_Data_Studio_Setup_1.0.0.exe` (per-user install, no admin rights).
The built program never needs the internet.

## Acceptance checks

* `py -m pytest` : 168 tests (stitch rules, fast raw reader against the line reader, fill/gap, resume, ODO NOT WORKING,
  second tool size by profile only, CSV export format, distance, repair, suggestions, bulk marks, exports, PDF,
  tool motion data / kept results / odometer table / server / page).
* `tools\compare_with_legacy.py <new EGP26_LOG_NNN.csv> <old EGP26_LOG_NNN.csv>` : compares an export with the
  earlier EGP26_STITCHED output. Checked on the 17 km run, raw logs 201 and 202 (202 = the log where the ODO MCU
  stops): 82 columns x 90,063 rows identical.
