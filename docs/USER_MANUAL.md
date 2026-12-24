# VDT ILI Data Studio - User Manual

Version 1.0.0 · VDT Pipeline Integrity Solutions Pvt Ltd

VDT ILI Data Studio is offline Windows software for in-line inspection (ILI) tool data: EGP / caliper and MFL. It imports the raw logs of any VDT tool size, stitches them into one run, shows the data, lets you mark features and bends, calibrates distance against the pipe book, and exports CSV files and a PDF report. It needs no internet connection at any time.

## 1. What the software does

| Step | Where | Result |
|---|---|---|
| Describe the tool | Tools > Tool profiles | a profile file (JSON) per tool type / size |
| Import a run | File > Import raw data | a run folder with the stitched data |
| See the whole run | main window, tab Run map | the whole run by odometer distance: speed, turns of the heading, all-sensor bumps, weld marks, bends found, pipe book bends and stops on one screen |
| View the data | main window | one data log (one raw file, about 60 s) per screen, or the whole run |
| See how the tool moved | main window, tab Tool motion (2D / 3D) | speed, stops, lurching and "stuck and shoot" per log, with the all-sensor bumps and your weld marks |
| Mark features | Features / marks panel | launcher, receiver, bends, welds, valves, tees, AGMs, dents ... |
| Calibrate distance | Tools > Distance calibration | metres from the launcher for every counter |
| Export | File > Export | stitched CSV, feature list, bend list, distance anchors, PDF report |

Raw files are only read, never changed. Sensor repair is for viewing only: exports always contain the stitched raw values.

## 2. Installation (offline laptop)

1. Copy `VDT_ILI_Data_Studio_Setup_1.0.0.exe` to the laptop (USB stick or network share).
2. Double-click it. It installs for the current user, so no administrator rights are needed. The default folder is `%LOCALAPPDATA%\Programs\VDT ILI Data Studio`.
3. Start **VDT ILI Data Studio** from the Start menu or the desktop icon.

There is also a portable version: copy the folder `VDT_ILI_Data_Studio` anywhere (for example `D:\Tools`) and run `VDT_ILI_Data_Studio.exe`. Nothing else has to be installed.

Recommended laptop: Windows 10 or 11 (64-bit), 8 GB RAM or more, and free disk space of about 1.5 times the raw data size for the run folder. The software reads one data log at a time, so the run size (500+ files, 50 million+ rows) is limited only by the disk.

Where the software keeps its own files:

| What | Folder |
|---|---|
| Your tool profiles | `%LOCALAPPDATA%\VDT_ILI_Studio\profiles` |
| Program log (one file per day) | `%LOCALAPPDATA%\VDT_ILI_Studio\logs` (Tools > Open log folder) |
| Run log (everything done to a run) | `run.log` inside the run folder |

## 3. Tool profiles

A tool profile tells the software how one tool's raw data is laid out. **A new tool size needs only a new profile, never a code change.** Open **Tools > Tool profiles** (Ctrl+P).

![Profile editor](img/08_profile_editor.png)

Built-in profiles:

| Profile | Use |
|---|---|
| 26in EGP (AEGP) - raw MCU logs | the 26 inch tool, raw `DataLogs-N.txt` folders (DAC_MAIN_MCU, FLAPPER_MCU_1..3, ODO_MCU) |
| 26in EGP (AEGP) - VDT CSV export (105 col) | `DataLogs-N.csv` files exported by the VDT logger software |
| 8in EGP - example | a small example tool (2 MCUs x 8 sensors) |
| 12in MFL - template | a starting point for an MFL tool (4 MCUs x 24 hall channels) |

Built-in profiles are read-only. To change one, edit the text and press **Save as user profile…**.

### 3.1 New profile with the wizard

Press **New (wizard)…** and fill in the numbers of the tool:

![Profile wizard](img/09_profile_wizard.png)

- **Raw file name pattern**: `{n}` is the file number, for example `DataLogs-{n}.txt`.
- **DAQ / main MCU folder** and **DAQ columns**: the main MCU folder and its columns in order (ROLL, PITCH, YAW ...). Leave the folder blank if the tool has none.
- **Sensor MCUs**, **Sensors per MCU**: for example 3 and 16 for the 26 inch tool.
- **Sensors per group** and **0-gap columns after each group**: the 26 inch flapper lines are 4 values then a 0, four times (group 4, gap 1). The gap columns are dropped.
- **Arm / module prefix** and **Sensors per arm**: sensor names become F1H1, F1H2 ... (arm F1, hall H1).
- **Odometer** folder, wheels, channels per wheel, **mm per odometer count** (61.25 mm for the 26 inch tool) and the **last good file** (files after it are written as ODO NOT WORKING).
- **NOT USED sensors**: comma separated, for example `F4H1,F4H2`. They are kept in the data (never hidden) and drawn with the nearest working neighbour's values.
- **Launcher file**: the raw file in which the tool is launched (49 for the 26 inch 17 km run). It is distance 0 until you mark the launcher.

Press OK, check that the text below the editor says **Profile OK**, then **Save as user profile…**.

### 3.2 Profile file reference

```
{
  "name": "26in EGP (AEGP) - raw MCU logs",
  "tool_type": "EGP",                 EGP | CALIPER | MFL | OTHER
  "size_inch": 26,
  "input": {
    "format": "raw_mcu_txt",          raw_mcu_txt (one folder per MCU) | csv_export (one CSV per log)
    "file_pattern": "DataLogs-{n}.txt",
    "line_prefix": "$", "line_suffix": "#", "delimiter": ",", "encoding": "latin-1"
  },
  "sample_rate_hz": 1500, "file_seconds": 60,
  "mcus": [
    {"name": "DAQ",  "folder": "DAC_MAIN_MCU",  "columns": ["ROLL", "PITCH", "YAW", ...]},
    {"name": "MCU1", "folder": "FLAPPER_MCU_1", "columns": ["F1H1","F1H2","F1H3","F1H4", null, "F2H1", ...]},
    {"name": "ODO",  "folder": "ODO_MCU",       "columns": ["ODO1_C1", ... , null, ...]}
  ],
  "sensors":  {"ring_order": ["F1H1", ... "F12H4"], "not_used": ["F4H1", ...], "ring_closed": true},
  "imu":      {"roll": "ROLL", "pitch": "PITCH", "yaw": "YAW"},
  "odometer": {"mcu": "ODO", "last_file": 220, "mm_per_count": 61.25,
               "distance_columns": [{"name": "ODO1", "column": "Oddometer_count_1", "scale_mm": 61.25}],
               "default": "MAX"},
  "run":      {"launcher_file": 49, "max_fill_rows": 1500, "overview_step": 40}
}
```

- In `columns`, every value after the counter has one entry; `null` marks a 0-gap column that is dropped.
- `ring_order` lists the sensors in ring order; with `ring_closed` the last sensor is next to the first (F12H4 next to F1H1).
- For `csv_export`, give `counter_column` (e.g. `SerialNo`), `file_column` (e.g. `Filename`) and optionally `drop_columns_regex` for gap columns; all other numeric columns are kept.
- `distance_columns` are odometer columns that can give distance: column value x `scale_mm` = millimetres.
- `max_fill_rows`: missing rows up to this many in a row are forward-filled (1500 rows = about 1 s).
- `overview_step`: the whole-run view keeps every Nth row.

## 4. Importing a run (stitching)

**File > Import raw data (stitch)…** (Ctrl+I).

![Import dialog](img/07_import_dialog.png)

1. Choose the **tool profile**.
2. Choose the **raw data folder**: for raw MCU logs this is the folder that contains the MCU folders (for example `Full_Run`); for CSV exports it is the folder with the `DataLogs-N.csv` files. The line under the form shows how many files were found per MCU. If it shows 0, the folder or the profile's MCU folder names are wrong.
3. Choose the **run folder** (output). The default is the raw folder name + `_VDT_RUN`. Use a disk with enough free space.
4. Optional: **Files** (e.g. `49-120,200`) to import only some files, **Parallel workers** (CPU cores to use), **Max forward-fill rows**, and **Override odometer last file**.
5. Press **Start stitching**. The log shows every file. **Cancel job** stops after the files being worked on; start again later and the import **resumes**: finished files are kept unless you tick **Re-stitch files already done**.

When it finishes, the run opens in the viewer.

### 4.1 Stitching rules

- The rows of a data log are counter 0 to the highest counter seen in any MCU file of that log. **No counter is skipped.**
- Every row keeps `FILE_NO` (raw file number) and `RAW_COUNTER` (counter inside the file). `COUNTER` is a running counter over the whole run.
- A missing or corrupt line of an MCU is forward-filled from that MCU's previous good line (the previous file's last line at the start of a file) when the gap is at most *max fill rows*. REMARKS says `FILLED: MCU2`.
- Longer gaps, and MCU files that are missing, stay blank. REMARKS says `DATA MISSING: MCU1`.
- Odometer data is used only up to the profile's last good odometer file. Rows without odometer data get `ODO_STATUS = ODO NOT WORKING`; all counters are still stitched.
- Corrupt lines (wrong number of values, non-numeric values) are counted in the stitch report (`_BAD` columns).

This gives exactly the same result as the EGP26 stitcher used for the 26 inch 17 km run (checked on raw logs 201 and 202, including the log where the odometer stops: all 82 columns of all 90,063 rows identical).

### 4.2 The run folder

| File | Content |
|---|---|
| `run.json` | settings: profile used, source folder, file list, distance setup, pipe book, clock setup |
| `parts\part_NNNNN.parquet` | the stitched data, one compressed file per data log |
| `overview.parquet` | every Nth row of the whole run for the whole-run view |
| `marks.json` | your feature marks |
| `run.log` | log of everything done to the run |

Copy the whole run folder to move a run to another laptop. Open it with **File > Open run…**. If you add raw files later, import again with the same run folder (it resumes) or use **File > Re-index run**.

## 5. Viewing the data

![Viewer with real 26 inch data](img/01_viewer_real.png)

- The top bar: **Prev log / Next log** (or PageUp / PageDown, Left / Right), the data log list (logs where the odometer is not working are tagged), **Whole run** (every Nth row of the run), **Mark mode (M)**, **Box zoom**, **Reset view**.
- The main chart shows every sensor as a line, in ring order, coloured by MCU. NOT USED sensors are grey.
- The strip below shows roll, pitch and yaw as the change from the start of the shown data (degrees).
- **2D bend view** (the panel at the right of the charts; the button *2D bend view* in the top row hides and shows it). It follows the pointer over the sensor chart and the turn strip and shows all 30 working sensors as dots on a circle, the pipe wall seen along the pipe in the tool's own ring order (arms F1 to F11; the NOT USED slots are tiny dots). A bar pointing inwards is an arm pressed closed, a bar pointing outwards an arm open outwards; a hollow dot is a sensor that sits on its end stop and can only report closing. Each sensor is compared with itself: its level over 4 m each side of the pointer against its level 20 to 60 m before and after, so a weld bead or a slow drift does not count; it counts as moved when it differs by more than 1.5 times its usual scatter. Point at a dot to see its name and value. The text under the ring gives the counts (closed, open, quiet), whether the sensors split about half and half (at least 4 on each side, each side at least 40 % of the sensors that moved) and how often that happens in this run, how strongly the whole ring leans to one side compared with the rest of the pipe (the arrow points to the side pressed in most), and the nearest turn found by the IMU. Two lists jump to the bends found by the IMU and to the places where the sensors lean most. The box under the lists says which way the counts go (default: counts up = closed, because the counts go up on every sensor at the girth welds; untick it if your tool is the other way round). On the 26 in run the half-and-half split shows at 2 of the 9 bends the IMU found (the 68 m launcher bend and the 646 m bend in data log 61) and at about 1 % of the pipe, so it means something when it shows, but most bends do not show it: read it together with the IMU line and the lean, it is not a bend detector on its own. The panel is built in the background about a second after a run opens, and the window remembers the box and whether the panel is shown.
- Mouse: wheel = zoom, drag = pan, right-click = more options. The status bar shows the counter, data log, raw counter, distance, odometer distance, sensor and clock position under the mouse. A yellow label with the odometer distance (for example `odo 660.18 m`) and a dashed line follow the pointer over the sensor chart and the turn strip (chapter 5.2).
- **View > Chart only** (C) hides the side panels; **F11** is full screen.

Display panel (left):

| Option | Meaning |
|---|---|
| Signal: Normal / Amplified | Amplified = baseline + gain x (value - average of the previous *window* samples). Shows small deflections such as welds and dents. |
| Gain, Window | amplification and averaging window (samples) |
| Y scale, Auto Y scale | sensor counts per line spacing; Auto uses 8 x the typical sensor noise |
| Repair dead / NOT USED sensors | dead sensors (missing, zero, flat or saturated in a block of rows) and NOT USED sensors are drawn with the nearest working neighbour round the ring. Display only. The panel lists the repaired sensors. |
| Red-dot anomaly highlight, Dots > N x std | red dots where a sensor deviates more than N standard deviations from its moving average |
| X axis: Counter / Distance (m) | distance needs the distance calibration (chapter 7) |

![Amplified signal with anomaly dots](img/02_viewer_amplified.png)

### 5.0 Run map (the whole run on one screen)

The first tab, **Run map** (View > Run map, **Ctrl+1**), shows the whole run along the odometer distance, so a turn, a weld mark and a pipe book bend that are at the same place line up. It reads what the Tool motion build wrote (chapter 5.1): if that has not been built, the tab says so.

| Lane | What it shows |
|---|---|
| Speed | average speed over every 5 m; a dip is a stop or slow running. The grey lines name every tenth data log. |
| Turn within 12 m | how far the tool turned sideways (blue) and up / down (orange) within 12 m around each point. Dashed lines: 6 degrees. |
| All-sensor bump | the strongest bump of all live sensors together in every metre (what a girth weld looks like); dashed line: the detector threshold. |
| Features | your weld marks as ticks (green = one pipe from the previous mark, orange = 8 to 10 m or 14 to 18 m, red = closer than 8 m; a pink bar = 18 m or more since the previous mark, so a joint was probably missed), the turns found (dots: green = bend, yellow = possible bend, purple = after a long stop, grey = jolt or gentle), your own bend marks (black diamonds), the pipe book bends (blue bands) and the stops of 30 s or more (grey squares, labelled from 5 minutes). |

How the turns are found: the heading comes from the yaw (sideways) and pitch (up / down) of the orientation sensor along the odometer, not from the sensors and not from roll. A turn is the difference between the median heading over 4, 8, 12 or 24 m after a point and the same before it. It is listed from 3 degrees. **Bend**: 6 degrees or more and the heading stays turned 40 to 70 m on. **Possible bend**: 4 to 6 degrees (the angle is only known to about 1 degree, so these are not decided). **Jolt**: the heading comes back, or a turn the other way follows within 25 m. **After a long stop**: it follows an unbroken stop of 2 minutes or more within 20 m before it: a stuck tool shooting through a bend, or a sensor restarting; check it by hand. **Run start**: the first 10 m. Roll is not used: it says how the tool turns about its own axis, not where the pipe goes.

Mouse and keys: the wheel zooms along the line, drag moves, **double-click** opens that place in the Data viewer. The list on the right holds the turns, the stops or the weld spacings to check: click a row to centre the map there, double-click to open it in the Data viewer. **Go to** takes odometer metres. The check boxes hide and show the groups in the features lane.

Pipe book: **Load pipe book...** reads the team's pipe tally too (columns Features, Datalogs, width, Oddo, degree). The odometer reads a little short of the pipe book, so the pipe book bends are moved by the **Pipe book scale** (odometer metres per pipe book metre). **Fit** looks for the scale that puts the pipe book bends closest to the turns found and says how many of them are then within 15 m of a turn. With only a handful of pipe book bends in a run this is a plausibility check, not a calibration: use anchors (chapter 7) for that. The Run map always draws the pipe book with this scale. The Data viewer, the marks table and Auto-match use it only while the distance method is the odometer table; with anchors or an odometer column the pipe book keeps its own metres there.

### 5.1 Tool motion (2D / 3D)

The third tab of the main window, **Tool motion (2D / 3D)** (View > Tool motion replay, **Ctrl+3**; **Ctrl+1** is the Run map and **Ctrl+2** the Data viewer), shows how the tool moved through the pipe, log by log, and how its speed relates to the bumps that appear on all sensors at once and to your weld marks.

1. First time for a run: press **Build tool motion data**. The Studio reads every data log once (about a minute for 150 logs) and keeps the result in the run's `motion` folder. The run's own files and `marks.json` are not changed.
2. Speed comes from the four odometer wheels. If the run has the wheel counters as columns (the CSV export profile) they are read from the run. For raw MCU runs the Studio asks for the folder that holds the `DataLogs-N.csv` copies (columns ODDO1 to ODDO4) and remembers it.
3. The top of the page shows the whole run: speed, the strongest all-sensor bump of every log and the weld marks. Click anywhere on these strips to open that moment below, or pick a log in the list. **Prev / Next**, the play button, the replay speed and the camera (Behind, Side, Orbit) are on the page.
4. Below you find the 3D view of the tool in the pipe, a cross-section, the speed / ahead-or-behind / all-sensor curves against time, a 2D side view along the line with the weld marks, and a summary in numbers for the log.

How to read it: **stuck and shoot** is a restart after a stop of one second or more that reaches 3 m/s within 6 s. A weld mark is called **close** when it is less than 8 m after the previous one (two pipe joints are about 12 m apart). Wheel slip is not removed, so a log where the wheels turn but the arms hardly move is shown as "wheels only".

If you change weld marks, the tab tells you that the replay is out of date; press **Rebuild...** (it can also use another wheel data folder). When only the weld marks changed, this takes a few seconds: the Studio keeps what it worked out from the data logs in `motion/records.json` and only places the marks again; it reads the logs again if they, the wheel copies or the wheel folder changed. The compact installer has no built-in web view: there the tab shows a button that opens the same page in your web browser.

### 5.2 Odometer distance under the mouse pointer

Move the mouse over the sensor chart or the roll / pitch / yaw strip and the yellow label shows how far the tool had travelled at that point, for example `odo 660.18 m`. The same number is in the status bar. The dashed line marks the position.

- 0 m is the first row of the run. The distance comes from the odometer wheels: every 0.1 s the fastest of the four wheels is added, but only while the sensor arms really move. The wheels also count while the tool stands still (stuck, or vibrating) and some wheels over- or under-count at high speed, so counting the raw wheel values would give a much longer run.
- It needs the wheel counters. A run from raw MCU files has them only in the `DataLogs-N.csv` copies, so the number appears after **Build tool motion data** (chapter 5.1), which writes `motion/odo.npz` in the run folder. Until then the status bar says `odo: not built yet`. If the run has a distance calibration (chapter 7) and no odometer table, the label shows that distance instead.
- It is accurate to a few percent (wheel size and slip), not to centimetres, and it stands still while the tool stands still. Compare it with the pipe book only as a guide: use the weld spacing and the bends to place a pipe.

## 6. Marking features

![Marks, pipe book lane and distance axis](img/03_viewer_marks_pipebook.png)

1. In the **Features / marks** panel choose the feature type and, if you like, type a comment.
2. Press **Mark mode (M)** and click on the chart. Bends, casings and sleeves take two clicks: start and end.
3. The mark appears as a line (or a band) on the chart and as a row in the table. The clock position is filled from the sensor you clicked and the roll (Tools > Clock settings sets which sensor is at 12:00 at the launcher).
4. Drag a mark line to move it. **Undo** (Ctrl+Z) takes back the last change. **Delete** removes the selected mark. Double-click a row (or **Go to**) to jump to it.
5. In the table you can edit Type, Clock, Pipe book ref, PB m (pipe book metres from the launcher) and Comment.

Feature types: LAUNCHER, RECEIVER, BEND_FIELD, BEND_HOT_INDUCTION, BEND_ELBOW, BEND, GIRTH_WELD, VALVE, TEE, FLANGE, REDUCER, AGM, CASING_CROSSING, SLEEVE, DENT_OVALITY, WT_CHANGE, SUPPORT, METAL_LOSS, ANOMALY, CUSTOM.

Marking the **LAUNCHER** sets distance 0. Marks are kept by COUNTER, so they stay in place when you change logs. Marks are saved at once to `marks.json`; **File > Backup marks** makes a copy.

### 6.1 Suggestions (you confirm)

Nothing is marked until you press **Accept**. Three commands look for places to mark:

- **Tools > Suggest bends** (Ctrl+B) lists the turns of the shown data. When the Tool motion data has been built (Tool motion tab, **Build**) they are the turns the IMU found along the odometer: a *bend* (the heading turns and stays turned), a *possible bend* (a turn near the limit of what the IMU can tell from noise) or a *gentle turn*. A jolt (the heading turns and comes back) and the start of the run are never suggested. Without the Tool motion data the turn rate of the shown data log is compared with its own usual level.
- **Tools > Suggest girth welds (this data log)** (Ctrl+W) lists the places where nearly every working arm kicks at the same moment while the tool moves. Sensors marked NOT USED are left out; a dent that moves only a few arms is not a weld.
- **Tools > Suggest girth welds (whole run)** (Ctrl+Shift+W) does the same for every data log (about 10 seconds for the 154 data logs of the 26 in run, with a progress bar and **Cancel**).

Welds that already have a girth weld mark are left out. With a distance (the odometer table of the Tool motion data) the spacing of the welds is checked as well: a bump less than 8 m from a stronger one is scored low ("probably not a separate weld", typical of a tool that sticks and shoots), so is a bump while the odometer shows the tool standing still (a knock, not a weld), and where two welds are 17 m or more apart a weaker bump near the places where the missing pipes would end is offered as a guess.

![Bend suggestions](img/05_bend_suggestions.png)

The list shows the counters, the data log, the **Distance m** (when the run has a distance), the **Score %** and why the place was suggested. Suggestions that score under 40 % are hidden until you tick **Also show the weak ones**; **Accept all shown** marks only what the list shows, in one step (a fraction of a second for 200 suggestions); **Undo** (Ctrl+Z) takes all of them back together. Double-click a row to see it on the chart, choose the type in **Accept as**, then **Accept** or **Reject**. The reason is kept in the mark's comment.

![Weld suggestions](img/06_weld_suggestions.png)

On the 26 in test run the weld finder agrees with the 243 welds that were marked there by hand and by analysis: 96 % of what it suggests is one of them, and it finds 98 % of them. The bend finder finds 7 of the 9 turns that the IMU shows along the odometer when it works on one data log at a time, and all 9 when the Tool motion data is built.

## 7. Distance and the pipe book

### 7.1 Load the pipe book

**File > Load pipe book CSV…** accepts:

- a bend list (`EGP26_PIPEBOOK_BENDS.csv`: PIPEBOOK_BEND_NO, BEND_TYPE, START_DIST_M, END_DIST_M ...),
- a pipe tally (`EGP26_PIPEBOOK.csv`: PIPE_SEQ, UPSTREAM_WELD_ID, DIST_FROM_START_M, PIPE_LENGTH_M, BEND_TYPE ...),
- the team's pipe tally (`UPDATED_PIPEBOOK.csv`: Features, Datalogs, width, Oddo, degree; one row per pipe, `Oddo` is the distance at the pipe's downstream end, `bend` in Features and the angle as written, for example `10°` or `7°30`),
- or any CSV with NAME and DIST_M columns (and optional KIND).

Then enter where the launcher is in pipe book metres (0 if the pipe book starts at the launcher). The pipe book is copied into the run folder. Once distance is set up, the lane above the chart shows pipe book bends (purple bands) and welds (ticks), and the yellow bar shows the **next pipe book bend and the distance ahead** of the view centre.

### 7.2 Distance calibration

**Tools > Distance calibration** (Ctrl+D):

![Distance calibration](img/04_distance_dialog.png)

- **Odometer table of the Tool motion build**: the one odometer the Run map, the pointer readout and the marks table use (fastest wheel, counted only while the sensor arms move, from `motion/odo.npz`). It is chosen automatically when a run has nothing chosen yet and the table exists. Distance in the marks table, on the chart axis and in the exports then comes from it.
- **Odometer**: distance = (odometer value - value at the launcher) x mm per count, from one wheel or the maximum of all wheels. Use it where the odometer works (for example the 105-column CSV export with Oddometer_count_1..4).
- **Anchors**: the launcher is 0 m and every mark with a pipe book distance (PB m) is an anchor. Distance between anchors is interpolated linearly by counter (constant speed between anchors). Use it where the odometer did not work.
- **None**: the charts use COUNTER.

Typical anchors workflow:

1. Mark the LAUNCHER and the bends you can see.
2. Press **Auto-match bends** in the marks panel (or type the pipe book bend number, e.g. `B07`, in the Pipe book ref column). The PB m column is filled from the pipe book.
3. Open Distance calibration, choose **Anchors**, press **Rebuild from marks**. Optionally mark the RECEIVER and press **Add receiver = pipe book end**.
4. **Save**. The distance axis, the marks table (Distance m), the next-bend bar and all exports now use this distance.
5. Mark more bends or welds, match them, rebuild: each new anchor makes the distance better. The feature list export has DIST_MINUS_PIPEBOOK_M to check the fit.

## 8. Export

**File > Export…** (Ctrl+E):

![Export dialog](img/10_export_dialog.png)

| Output | Content |
|---|---|
| `EGP26_LOG_NNN.csv` (or one `_STITCHED.csv`) | COUNTER, FILE_NO, RAW_COUNTER, all data columns of the profile, DISTANCE_MM, ODO_STATUS, REMARKS |
| `_COLUMN_MAP.csv` | every column, its source MCU folder and USED / NOT USED |
| `_STITCH_REPORT.csv` | per file: first counter, rows, odometer status, missing MCUs, and per MCU rows / bad / duplicate / filled / blank |
| `_FEATURES.csv`, `_BENDS.csv` | TYPE, COUNTER, COUNTER_END, MID_COUNTER, FILE_NO, RAW_COUNTER, DISTANCE_M, CLOCK, PIPEBOOK_REF, PIPEBOOK_M, DIST_MINUS_PIPEBOOK_M, COMMENT |
| `_DISTANCE_ANCHORS.csv` | COUNTER, FILE_NO, RAW_COUNTER, DISTANCE_M of every anchor |
| `_RUN_REPORT.pdf` | run summary, IMU overview chart, the turns the IMU found along the odometer (when the Tool motion data is built), features and bends with their distance, stitch statistics per file |
| `EXPORT_INFO.json` | software version, profile, run, distance method and the time of every export |

The file name prefix comes from the profile (tool type + size, e.g. EGP26). DISTANCE_MM is blank when no distance is set up. The stitched CSV of the 26 inch raw profile has the same 82 columns as the earlier EGP26_STITCHED files.

## 9. Command line (batch use)

The program can also run without the window, for example for an overnight import. Open a Command Prompt in the program folder and use `VDT_ILI_Studio_CLI.exe` (it prints progress to the console):

```
VDT_ILI_Studio_CLI.exe --cli profiles
VDT_ILI_Studio_CLI.exe --cli validate my_tool.json
VDT_ILI_Studio_CLI.exe --cli stitch --profile egp26_raw.json --src "E:\Run\Full_Run" --run "E:\Run\EGP26_RUN" --workers 4
VDT_ILI_Studio_CLI.exe --cli export "E:\Run\EGP26_RUN" --out "E:\Run\EXPORT" --features --pdf
```

## 10. Troubleshooting

| Problem | What to do |
|---|---|
| Import finds 0 files | Check the raw folder (the one that contains the MCU folders) and the profile's folder names and file pattern. |
| Profile shows errors | Read the red text under the editor: it names the field. Every sensor in ring_order must be a column of an MCU. |
| A data log shows only flat lines | Untick Auto Y scale and lower Y scale, or use Amplified. Check the stitch report for DATA MISSING. |
| Rows say ODO NOT WORKING | The odometer file is missing or past the profile's last good odometer file. Use Anchors distance. |
| Distance axis shows nothing | Set up Tools > Distance calibration (at least the launcher and one more anchor). |
| Import stopped (power cut, cancel) | Start the same import again: finished files are kept. |
| Tool motion tab asks for a wheel data folder | The raw MCU files have no wheel counters in the profile columns. Choose the folder with the DataLogs-N.csv copies (ODDO1 to ODDO4). |
| Tool motion tab says the weld marks have changed | Press Rebuild... to update the replay with the new marks (a few seconds). |
| The status bar says `odo: not built yet` and no label follows the mouse | Open the Tool motion tab and press Build tool motion data; the same build writes the odometer distance. |
| Something else goes wrong | Tools > Open log folder and send the newest log file and the run's run.log to VDT. |

## 11. Data format reference

### 11.1 26 inch AEGP raw MCU logs

Every line: `$<counter>,v1,v2,...#`. The counter restarts at 0 in every `DataLogs-N.txt` (about 90,000 rows = 60 s).

| Folder | Values after the counter | Columns kept |
|---|---|---|
| DAC_MAIN_MCU | 12 | ROLL, PITCH, YAW, ODO1, ODO1_SPEED, ODO2, ODO2_SPEED, VELOCITY, BATTERY_PCT, BATTERY_V, TEMP1, TEMP2 |
| FLAPPER_MCU_1 | 20 = 4 x (4 values + 0) | F1H1..F1H4, F2H1..F2H4, F3H1..F3H4, F4H1..F4H4 |
| FLAPPER_MCU_2 | 20 | F5H1..F8H4 |
| FLAPPER_MCU_3 | 20 | F9H1..F12H4 |
| ODO_MCU | 20 | ODO1_C1..ODO1_C4, ODO2_C1.., ODO3_C1.., ODO4_C1..ODO4_C4 |

NOT USED arms: F4, F8, F12 and H3 / H4 of F3, F7, F11 (18 sensors; 30 used). 1 odometer count = 61.25 mm. The launcher is in raw file 49. In the 17 km run the ODO MCU has 202 files and stops in file 202.

### 11.2 26 inch VDT CSV export (105 columns)

SerialNo (restarts per log), ROLL, PITCH, YAW, ODDO1, ODDO1_SPEED, ODDO2, ODDO2_SPEED, VELOCITY, BATTERY_PERCENTAGE, BATTERY_VOLTAGE, TEMP1, TEMP2, Filename (log number), F1H1..F1H4, F1P1 ... F12H4, F12P4 (P = 0 gap, dropped), M1H1..M4H4 and M1P1..M4P4 (raw ODO MCU), ScaledM1H1, Oddometer_count_1 ... ScaledM4H1, Oddometer_count_4, ODDO3, ODDO4, max_oddo. ODDOx (mm) = Oddometer_count_x x 61.25; max_oddo is the largest of the four in mm.

### 11.3 Stitched CSV

`COUNTER, FILE_NO, RAW_COUNTER, <data columns in profile order>, DISTANCE_MM, ODO_STATUS, REMARKS`

- ODO_STATUS: `OK` or `ODO NOT WORKING`.
- REMARKS: blank, `FILLED: <MCUs>`, `DATA MISSING: <MCUs>`, or both separated by `; `.

## 12. Keyboard shortcuts

| Key | Action |
|---|---|
| Ctrl+I / Ctrl+O | import / open run |
| Ctrl+E | export |
| PageDown, Right / PageUp, Left | next / previous data log |
| Ctrl+G | go to data log |
| M | mark mode on / off |
| Ctrl+Z | undo last mark change |
| Ctrl+B / Ctrl+W / Ctrl+Shift+W | suggest bends / welds (this data log) / welds (whole run) |
| Ctrl+D | distance calibration |
| Ctrl+P | tool profiles |
| C / F11 | chart only / full screen |
| Ctrl+1 / Ctrl+2 / Ctrl+3 | Run map tab / Data viewer tab / Tool motion (2D / 3D) tab |
| F1 | this manual |
