# wifi-analyzer

A Windows 11 Wi-Fi analyzer, built to help improve Cisco wireless performance.
This is **step 3** (0.8.0): a read-only scanner and connection monitor, a floor-plan walk
survey with heatmaps, requirement results, findings, an AP inventory and a PDF report, a
comparison of two walks of one plan, estimated AP positions, predictive planning (walls and
virtual APs on the plan, with a clearly marked prediction of the coverage), a **Controller**
tab that reads Cisco 9800 AP data, read-only, and sets it beside what the laptop hears, and
(new) an active survey: the connection at each point, an optional latency test and
sticky-client detection. Monitor-mode capture is not built.

It only reads and scans. It never connects, disconnects or changes Wi-Fi profiles. The one
thing it can send is the optional latency test of the survey (off by default), which opens
short TCP connections to a server you name and sends nothing over them.

## What it does

The window has a **side menu** on the left (Networks, Channels, Connection, Survey, Controller;
Ctrl+1 to Ctrl+5, or the arrow keys once an entry has the focus) and a header with the page
title, the scan status and **Scan now**. In a window narrower than 1128 px the menu moves,
as icons, into the header (the names stay as tooltips), so the page keeps the full width. The colours, button, input, table and tab styles
come from one theme module (`theme.py`) and follow the Windows light or dark setting, also
while the program runs. Text is held to a 4.5:1 contrast ratio in both themes.

- **Networks**: nearby SSIDs with signal (dBm, as a number and a bar), channel, band
  (2.4/5/6 GHz), channel utilisation and station count (when the AP sends a BSS Load
  element) and standard (PHY type). Click a heading to sort (strongest signal first to
  begin with). Filter by name or by address (BSSID, with or without the `:`), and with the
  All / 2.4 GHz / 5 GHz / 6 GHz buttons. The **selected radio** panel on the right shows
  the BSSID, signal, channel, band, width, standard, channel use and clients of the row you
  chose; the choice is kept across scans by BSSID. In a narrow window the table drops the
  Standard, then Clients, then Util % columns (the panel still shows them). **Export CSV**
  always saves every network of the last scan, not only the rows the filter shows (its tooltip
  says so while a filter is on). Hidden networks show as `<hidden>`.
- **Channels**: an overlap graph per band, with labelled axes. A dashed outline
  means the beacon did not report a width, so 20 MHz is drawn.
- **Connection**: cards at the top of the Networks, Channels and Connection pages show the
  current network, signal, channel, band and link rates (labelled "Unit unverified"), polled
  every 2 seconds; they say "Waiting for data", "Not connected" (with the reason Windows gave)
  or "No connection data" instead of showing blanks. The Connection page adds a
  signal-over-time graph (last 5 minutes) and a log of roams (BSSID change),
  disconnects and reconnects.
- **Survey**: load a floor plan (PNG, JPG or BMP) or use a blank grid, set the scale by
  clicking two points and typing the distance (metres or feet), then click where you stand.
  Each click starts one measurement: stand still while it runs. Only access points heard in
  a scan requested after the click are recorded; cached entries older than the click are
  dropped and counted. Heatmap layers: strongest signal, one network (SSID), one access point
  (BSSID), second-strongest AP, number of APs at or above a level, and co-channel overlap
  (other APs on the same band and channel as the strongest AP, above a level). The legend
  shows units. Areas below the **pass level** are hatched; nothing is painted farther than
  the **radius** from a measured point. Wheel zooms, dragging pans, **Fit** shows the whole
  plan. Undo (Ctrl+Z) and Delete point; the program asks before unsaved work is lost.
  Save and open `.wfsurvey` files; export the heatmap as PNG and the points as CSV.
- **Results** (button on the Survey tab): pick a requirement profile (Voice and video,
  General data, Handheld scanners or Custom) and see pass or fail with the share of the
  measured area that meets it, a list of findings with the point numbers to look for on the
  plan, the AP inventory, and a **PDF report** (A4). See "Requirements, findings and the
  report" below.
- **Compare two walks** (side panel of the Survey tab): after changing AP settings, walk the
  plan again, open the new survey and press **Compare with...** to load the earlier one, then
  choose a **Difference** layer (strongest signal, or second-strongest AP). See "Comparing two
  walks and AP positions" below.
- **AP positions**: each AP is marked on the map where it was probably heard strongest, always
  labelled as an *estimate* (a dashed outline, "(low)" after its label where the confidence is low; "(hand)" marks one you placed), and you
  can place or correct one by clicking the plan; those positions are saved in the survey file.
- **Planning** (button on the Survey tab): before buying or moving an AP, draw walls (drywall,
  glass, coated glass, brick, concrete or custom, each with an editable loss in dB), place
  virtual APs (band, transmit power as EIRP, name; drag to move) and see a **prediction** of
  the strongest and the second-strongest AP. It is always marked "PREDICTION, not a
  measurement". See "Predictive planning" below.
- **Look**: a Qt window that follows the Windows light or dark setting. Signal is
  shown as a bar and a colour as well as the number.
- **CSV export** of the scan list and of the connection history. Cells that
  start with `=`, `+`, `-` or `@` get a leading apostrophe so a spreadsheet will
  not run them as formulas.
- Scans run off the UI thread and never more often than every 10 seconds.

## Getting the exe

The exe is built by CI on every pull request and every push to `main`.

1. Open the repository on GitHub, then **Actions**, then the latest successful
   **build** run.
2. Under **Artifacts**, download **WiFiAnalyzer** and unzip it.
3. Run `WiFiAnalyzer.exe`. It is a portable one-file app; there is nothing to install.

You need access to the repository to download artifacts. Artifacts expire after
GitHub's retention period.

### Windows may warn you

The exe is **not code-signed**. Windows SmartScreen may say "Windows protected
your PC" (choose **More info**, then **Run anyway**), and some antivirus products
flag unsigned PyInstaller one-file exes as suspicious. Only run a build you got
from this repository's CI. Signing is not set up.

## Location permission

Windows only lets desktop apps read Wi-Fi networks when Location is on. If it is
off, Windows answers "access denied" and the app shows a banner with an
**Open Location settings** button (it opens `ms-settings:privacy-location`).
Turn on **Location services** and **Let desktop apps access your location**, then
the app picks up automatically within about 15 seconds.

Other problems (no Wi-Fi adapter, radio off, WLAN service stopped or
`wlanapi.dll` missing) get their own plain message, not a traceback.

## Command line

```
WiFiAnalyzer.exe              live scan (Windows)
WiFiAnalyzer.exe --demo       full UI from synthetic data (any OS with PySide6)
WiFiAnalyzer.exe --self-test  no window shown: check parsing, export, heatmaps, the survey file,
                              the requirement results, a small PDF report (written to a
                              temporary folder and read back) and that the main window builds
                              with its icon, on synthetic data; exit 0 or 1
WiFiAnalyzer.exe --self-test --report result.txt   also write the result to a file
WiFiAnalyzer.exe --screenshots DIR   render each page, the survey Results page and the
                                     survey comparison and the planning mode (light and dark)
                                     to PNG in DIR, then exit (20 files and info.txt)
WiFiAnalyzer.exe --help
```

`--help` does not need PySide6 or Windows. A windowed exe has no
console, so it **prints nothing** for `--help` (it does not crash, and exits 0);
read this README or run `python -m wifi_analyzer --help` instead. For the same
reason `--self-test` has `--report FILE` to write its result to a file.

## Developing

Python 3.12 or later. The only run-time dependency is `PySide6-Essentials`
(pinned in CI to 6.12.1); the Windows access uses the standard library (ctypes).

```
python -m pip install PySide6-Essentials==6.12.1
QT_QPA_PLATFORM=offscreen python -B -m unittest discover -s tests
python -B -m wifi_analyzer --self-test
ruff check wifi_analyzer tests tools wifi_analyzer_app.py
ruff format --check wifi_analyzer tests tools wifi_analyzer_app.py
python -m wifi_analyzer --demo
python -m wifi_analyzer --screenshots out    # PNGs of every page
python tools/make_icon.py --check            # the committed icon matches its generator
```

`--self-test` builds the main window (without showing it), so it needs a Qt platform. On
Linux with no display (`DISPLAY` and `WAYLAND_DISPLAY` unset) and no `QT_QPA_PLATFORM`, it
switches to Qt's offscreen platform by itself; `--demo` and `--screenshots` do not, so set
`QT_QPA_PLATFORM=offscreen` yourself there.

On Windows PowerShell set the platform with `$env:QT_QPA_PLATFORM = 'offscreen'`
(and `QT_QPA_FONTDIR=C:\Windows\Fonts`) for tests and offscreen screenshots.

Layout:

| Module | Role |
| --- | --- |
| `wlan_structs.py` | ctypes layouts, fixed-width and packed with explicit padding so tests run on any OS |
| `wlan_api.py` | wlanapi.dll calls (the only Windows-specific code), error mapping |
| `parse.py` | pure bytes to records; bounds-checked, never raises on bad data |
| `monitor.py` | connection history, roam/disconnect detection, scan rate limit |
| `chart.py` | pure chart geometry |
| `export.py` | CSV with formula neutralising and atomic writes (scan, history, points, AP inventory) |
| `analysis.py` | requirement results, findings and the AP inventory of a survey (no Qt) |
| `apnames.py` | the BSSID-to-name CSV import, validated as untrusted input (no Qt) |
| `synthetic.py` | byte-buffer builders and the demo source |
| `selftest.py` | the `--self-test` checks |
| `ui.py` | the Qt main window, the Networks table model, filter and delegate, screenshots |
| `shell.py` | the side menu, the icons (drawn in code), the summary cards and the selected-radio panel (Qt) |
| `graphs.py` | the two custom-painted graphs; colours read from the palette |
| `survey_results.py` | the Results page of the Survey tab (Qt) |
| `report.py` | the PDF report, drawn with QPdfWriter as plain text (Qt) |
| `survey_compare.py` | alignment, difference classes and the before/after shares of two walks (no Qt) |
| `survey_compare_runner.py` | runs the comparison on a worker thread (no Qt) |
| `survey_compare_view.py` | paints the difference map, the AP diamonds and their legends (Qt) |
| `survey_aps.py` | estimated and hand-placed AP positions (no Qt) |
| `predict.py` | the planning model, wall crossings, predicted grids and the error against a walk (no Qt) |
| `predict_runner.py` | runs a prediction on a worker thread (no Qt) |
| `survey_plan_ui.py` | the planning panel of the Survey tab (Qt) |
| `survey_plan_view.py` | paints the prediction, walls, virtual APs and their legend (Qt) |
| `controller_client.py` | the read-only RESTCONF client: GET only, HTTPS only, no redirects, certificate always checked (no Qt) |
| `controller_model.py` | tolerant parsing of the four controller lists, exact BSSID matching, names for the survey (no Qt) |
| `controller_capture.py` | the sanitised capture file: save and load (no Qt) |
| `controller_runner.py` | runs one fetch at a time on a worker thread, drops stale results (no Qt) |
| `controller_ui.py` | the Controller tab (Qt) |
| `theme.py` | the colour tokens (light and dark), the palettes and the application stylesheet built from them, the contrast checks, the signal status colours |
| `assets/app.ico` | the app icon, made by `tools/make_icon.py` |

Only `ui.py`, `shell.py`, `graphs.py`, `theme.py`, `survey_ui.py`, `survey_view.py`, `survey_results.py`,
`survey_compare_view.py`, `controller_ui.py` and `report.py` import PySide6.

PyInstaller (6.22.3) is used only in CI (`.github/workflows/build.yml`), which
builds with `--onefile --windowed`, excludes the Qt modules the app does not use,
runs the built exe with `--self-test`, takes native Windows screenshots and uploads
the exe and the screenshots as separate artifacts. The exe is much larger than the
0.1.0 one (tens of MB, because it carries Qt); CI prints its size.

Licences: PySide6 and Qt are used under the GPL-3.0, like this project. See
`THIRD_PARTY_NOTICES.md`.

## Walk survey: method and defaults

- **Interpolation**: inverse-distance weighting with power 2 (Shepard's method) over the
  measured points within the radius of each cell centre. Midway between two points 10 m
  apart at -40 and -80 dBm the value is -60 dBm. A cell with no point within the radius is
  not painted, and the painted edge fades over its last quarter. Values come from a grid of
  at most 12,000 cells, drawn cell by cell without smoothing (so a cell's colour is never
  blended with its neighbour's); 300 points redraw in well under a second here.
- **A measured point is never shown better than it measured**, on any layer, at any plan
  size or scale: a cell that holds measured points shows the worst of their own values, not
  the interpolated value at its centre. So a cell with a passing and a failing point shows
  the failing one (hatched), and the readout says it is the worst of several points. Worst
  means the weakest signal, the fewest APs at or above the level, or the most co-channel
  overlap. Where point rings overlap, the worse ring is drawn on top. The legend says this.
  Tests check it on random plans through the values and the rendered pixels.
- **Not heard is a value**: where a chosen network or AP is not heard at a point, that
  point counts as -100 dBm and the readout says "not heard". It is not missing data.
- **Defaults are this project's choices, not standards**: pass level -67 dBm, radius 8 m,
  the colour scale -90 to -30 dBm, the -100 dBm stand-in for "not heard", and the
  hatch for failing areas. Change the level and radius in the tab; they are saved in the
  survey file. The AP-count and co-channel layers use the same level.
- **Colour**: four bands of a one-hue blue ramp, split at the pass level so there is a
  visible step there (below level-10, below the level, below level+10, above; for the
  count layers 0, 1, 2, 3 or more). Light paper uses pale for weak; dark paper reverses the
  ramp. The legend swatches are composited exactly like the map. The bands differ by at
  least 13 CIELAB units from each other and from the paper, also under protanopia,
  deuteranopia and tritanopia simulation (a test checks this). Areas below the pass level
  also carry a hatch, so colour is never the only cue. Floor plans are drawn on their own
  (light) paper in both Windows themes; a blank grid follows the theme.
- **Radius is a hard limit**: colour is clipped to circles of the radius around the
  points, whatever the grid cell size.
- **The map never changes because of how many points there are.** Every cell uses every
  measured point within the radius; nothing is averaged, thinned or skipped, and the grid
  cell size depends only on the plan size. A big survey is therefore slow to calculate
  (5000 points took about 4 s here), so above a work estimate it is calculated on a worker
  thread: the window stays usable and shows "Calculating the heatmap...". Exporting the PNG
  meanwhile waits for the calculation (the window keeps working and says so) and then saves.
  If the calculation fails, the message line says so. The radius mask used for clipping is
  built once and cached until the points, radius or scale change.
- **Survey file** (`.wfsurvey`): versioned JSON with the floor plan embedded as PNG. Opening
  treats the file as untrusted: size limits, strict types, finite numbers, no unknown
  fields, nothing is ever executed. A file saved by a newer version is refused with a
  message. **Survey files, CSV exports and heatmap images hold real network names (SSIDs),
  BSSIDs (access point addresses) and your floor plan. Do not commit or share them
  casually; `*.wfsurvey` is in `.gitignore`.**

## Requirements, findings and the report

- **Profiles** (Voice and video, General data, Handheld scanners, Custom) each set four
  numbers: the strongest AP must be at least a *primary* level, a *second* AP (another radio,
  not another SSID) at least a second level, and at most N APs (the strongest included) may
  share the strongest AP's channel at or above a co-channel level. **The numbers of the
  three profiles are this project's choices, not a standard and not vendor figures** (Voice
  and video -67 / -72 dBm, 2 APs; General data -70 / -75, 3; Handheld scanners -72 / -77, 3;
  co-channel level -80 dBm in all). Edit any of them; the profile becomes Custom and the
  survey file keeps the numbers. Choosing a profile also sets the map's pass level to its
  primary level.
- **Pass or fail** is judged on the *measured area*: the part of the plan within the
  survey radius of a measured point. Nothing outside it is judged. The share that meets a
  requirement is the share of that area, taken from the same grid the heatmap paints, so the
  worst-of-cell rule applies: a result is never better than the measurements. A share below
  100 % is rounded down and never printed as 100 %; a requirement passes only if no measured
  cell fails, and "not heard" never meets a level.
- Where the strongest AP's channel is unknown, the co-channel rule cannot be applied; those
  points are reported as *not judged* (the result is then "Not fully judged", never a pass).
  Long lists in findings are cut to 12 and counted ("and N more"), never silently dropped.
- **Findings** (weak areas, poor second-AP coverage, crowded channels, 2.4 GHz APs on
  channels other than 1, 6 and 11) name the numbered points (turn on "Number the points on
  the map" to see them on the plan) and give a plain next step. 1, 6 and 11 are the usual
  non-overlapping plan where local rules allow those channels; the program does not know
  your country's rules. The survey cannot tell which APs belong to the site.
- **AP inventory**: one row per radio (same grouping assumption as above, split by band and
  channel): name, BSSID, SSIDs, band, channel, strongest reading and where, and how many
  points heard it. **Import AP names** reads a CSV of `bssid,name` (UTF-8, at most 1 MB and
  5000 rows, 64 characters per name, all or nothing; a name given to several BSSIDs makes
  them one AP, which overrides the grouping through `heatmap.AP_NAME_OVERRIDES`). Names are
  saved in the survey file. CSV exports neutralise formulas.
- **PDF report** (A4): title and date, settings, results, findings, maps (strongest AP,
  second AP, co-channel overlap, with point numbers), the inventory and a limits section.
  All text from outside is drawn as plain text, never as markup. **Reports hold real network
  names and addresses**: an option masks SSIDs (as `SSID n`), BSSIDs and AP names (as
  `AP name n`; virtual AP names become `masked (n)`) everywhere in the report (off by default). **Masking does not cover** any text
  inside the floor-plan picture, the times of the points or the size of the plan. The report is
  written from the result you see and only if that result matches the survey as it is now.
- The survey file is schema 5 (0.5.0 added `ap_positions`; 0.6.0 the planning fields
  `walls`, `virtual_aps`, `wall_losses` and `exponent_n`; 0.8.0 each point's `active` data and
  `sticky_gap_db`); schema 1 to 4 files still open (a
  schema 1 pass level becomes a Custom requirement) and a file from a newer version is
  refused with a message. A survey file is untrusted input: every planning field is checked
  for type, range and finiteness, at most 400 walls and 32 virtual APs are accepted (more is
  refused, never cut off), and unknown fields are refused.

## Active survey (0.8.0)

Besides what the laptop hears, every point records what it was connected to. All numbers and
rules here are this project's own choices, not a standard or a vendor's figures.

- **The connection at each point**: the network name, the AP (BSSID), the signal and the link
  rates, read just before the scan and just after everything finished (only these two instants
  are known, so a drop and a return in between is not seen). The link rate unit is unverified,
  as everywhere else. Whether it **roamed** (a different AP at the end) or **dropped** (connected
  at one instant and not at the other) is recorded. Not connected is recorded as such, never as
  a signal value. A point with no active data (an older file, or the connection could not be
  read) is "not measured".
- **Latency (optional, off by default)**: tick "Latency test" and type a host and a port. At
  every point the program opens 5 short TCP connections to it, one after another, each with a
  2 s hard timeout, on the measurement's worker thread (never the UI thread), and closes each at
  once. It sends nothing and reads nothing; no ICMP and no subprocess. The result is the median
  and worst of the connects that worked and the number that failed. Name resolution is inside
  the connect and its time is not covered by the timeout; the measurement is dropped after 60 s
  and a run stops when the window closes. **The host and the port live only in the entry fields
  in memory**: they are not in the survey file, the report, any export, the settings, an error
  message or a log. Enter them again after a restart.
- **Stayed on a weaker AP**: a point is flagged when the strongest radio of the SAME network
  name AND the SAME band in the same scan is at least the gap (default 10 dB, editable, saved in
  the survey) stronger than the connected radio, using the connected radio's signal from that
  same scan. Other bands are never compared (2.4 GHz is normally heard stronger than 5 GHz, so
  that would flag healthy clients); a stronger radio of the network on another band is only
  listed as a note. A signal Windows estimated from the link quality is marked everywhere and
  never decides a flag (both signals compared come from the scan). A point
  is **not judged, never flagged**, when that would rest on uncertain data: the connected radio
  was not heard in the scan (the connection query is another source and another moment), the
  connection roamed or dropped during the point, the network name is hidden or the connected
  radio's band is unknown.
- **Layers**: Connected signal (the weaker of the start and the end, only when connected at
  both), Latency (the median of a point where every connect worked; a point where ANY connect
  failed, even one of five, is put in the top band whatever its median, so it is never shown
  better than it behaved. That class is a value far above any real time, which is at most 10 s
  because a slower connect counts as failed; the screens say "connect failures", never a time) and Stayed on a weaker AP (the gap
  in dB, hatched from the threshold). A point with no value on a layer is left out and its ring
  is hollow: unmeasured is unmeasured, never zero. A cell with several points shows the worst
  of them, as on every layer. Latency bands (below 20, 20, 50, 150 ms) are project choices.
- **Results and report**: the Results page has an Active tests tab and the PDF has an "Active
  measurements" section, both apart from the requirement verdicts and changing none of them.
  Masking covers the network names, BSSIDs and AP names in that section too, including a
  connected network that no scan heard.
- **Points CSV** gains the columns `active_measured`, `link_connected`, `link_ssid`,
  `link_bssid`, `link_rssi_dbm`, `link_rssi_estimated`, `link_rx_rate_kbps_unit_unverified`,
  `link_tx_rate_kbps_unit_unverified` (the link at the start of the point), `roamed`, `dropped`,
  `latency_attempts`, `latency_failed`, `latency_median_ms`, `latency_worst_ms`,
  `weaker_ap_state` and `weaker_ap_gap_db`. Blank means not measured.
- **Not verified**: none of this has run on a real adapter. The connection query and the scan
  are two different Windows calls; how close their signal values are has not been observed.
  `--demo` simulates the connection and the test server, and never touches a network.

## Comparing two walks and AP positions

All numbers and rules here are this project's own choices, not a standard.

- **Same place only.** Two surveys are compared only if they have the identical floor-plan
  picture (or are both blank grids), the same size in pixels and the same scale. Otherwise
  the program refuses and says which of these differs; it does not rescale, shift or guess.
  Both walks are mapped again with the **smaller of their two radii** (the "common radius").
  The open survey is the **after** walk and the loaded file the **before** walk; **Swap**
  reverses that. The loaded file is checked like any survey file, and the comparison is
  recalculated whenever the open survey changes, so it never describes a survey it was not
  made from.
- **Difference layer**: after minus before, in dB, for the strongest signal and for the
  second-strongest AP, only where **both** walks have a value within the common radius.
  A place measured in one walk only is **not comparable** (grey vertical stripes); a place
  neither measured is not painted. The scale is diverging (red worse, blue better, a grey
  middle); worse places also carry horizontal lines, so colour is not the only cue.
  **Within 3 dB either way is "unchanged"** (measurement noise); 3 to 10 dB is better or worse,
  more than 10 dB is "much" better or worse.
- **Never rosier than the points.** A map cell holding several measured points shows the worst
  of them in each walk (as on the heatmap), and its difference is the **worse** of two
  changes: weakest point against weakest point, and strongest against strongest. A cell is
  therefore called better only if both its weakest and its strongest reading improved, and the
  improvement shown is the smaller one.
- **Shares**: for each requirement of the open survey, the share of the area measured in both
  walks that meets it, before and after, with the change in percentage points. Shares are
  rounded down and the change is never better than the rounded shares show. For the two dBm
  requirements a change is called *Improved* or *Worse* only if it still holds with the two
  walks judged 3 dB apart in the unfavourable direction; otherwise it reads *No supported
  change*, even if the share moved. The co-channel change is shown but *not rated* (it counts
  APs, so there is no dB margin), and if either walk has points whose channel is unknown the
  row reads *Not fully judged*, never improved.
- **AP positions are estimates.** For each radio (the inventory's unit), the program takes its
  4 strongest readings (one per point) and places it at their centre, each weighted by its
  power relative to the strongest. An AP heard much louder at one point than anywhere else is
  placed at that point; one is never placed outside the walked points. Confidence is **low**
  (drawn dashed, labelled "(low)", with the reasons listed in the Access points table and the
  report) if it was heard at fewer than 3 points, never stronger than -75 dBm, from readings
  spread more than 2 radii apart, or strongest on the edge of the walked area. It is never
  called high. **Place on the plan** (choose the AP, press the button, click the plan) stores
  a position you give in the survey file, keyed by a BSSID of that radio so it survives a
  channel change; it is drawn solid and replaces the estimate. **Remove placement** brings the
  estimate back.
- The PDF report adds a comparison section (shares, both difference maps with their legends and
  the area of each class) when a comparison is on screen and current, and a section of AP
  positions. Neither holds a network name, BSSID, AP name or file name of the other survey
  except the AP name column of the positions table, which the masking option covers.

## Predictive planning

A prediction is **never a measurement** and is kept apart from them: it is drawn instead of the
measured heatmap (never under or beside it), it carries "PREDICTION, not a measurement" on the
map itself, in the legend title, in an exported PNG and on every prediction page of the PDF,
and it takes no part in any requirement verdict, share or finding. The PDF gets a "Predicted
coverage (planning)" section only when the survey has a scale and at least one virtual AP.

- **Model.** ITU-R P.1238 indoor model, `L(dB) = 20 log10(f_MHz) + N log10(d_m) + Pf(n) - 28`
  with `Pf = 0` (one floor). The office exponent N = 31 at 5.2 GHz was read from a *secondary*
  source (Wikipedia, "ITU model for indoor attenuation"); the ITU text itself was not read.
  There is **no verified N for 2.4 or 6 GHz**: the band frequencies used (2437, 5200 and
  6175 MHz) and the exponent there are project assumptions. Predicted level = EIRP - L - the
  loss of every wall the straight line from the AP to the place touches or crosses (each wall
  once; the receive antenna is taken as 0 dBi). Within 1 m of an AP the loss is held at its 1 m
  value. Each map cell shows the value at its centre; the legend says how big a cell is.
- **Why the default exponent is 20, not 31.** N = 31 is fitted to offices and already allows
  for some walls, so using it together with drawn walls counts some obstruction twice. N = 20
  is free space, so the walls you draw are the only obstruction. N is editable (15 to 40) and
  saved; use 31 only with few or no drawn walls.
- **Wall losses are planning estimates.** Published values at 5 GHz disagree widely (drywall
  about 3-10 dB, glass 0-8 dB, coated glass 20-40 dB or more, brick or concrete 10-30 dB). The
  defaults (drywall 5, glass 3, coated glass 25, brick 12, concrete 20, custom 10 dB) are this
  project's picks inside those ranges. Editing a material changes every wall of it; a Custom
  wall keeps its own loss. They are not calibrated to your building.
- **No scale, no prediction.** The plan's scale turns pixels into metres; without it the
  program says so and calculates nothing.
- **Tools.** Draw wall (click both ends; Escape cancels), Select (click a wall or a virtual AP;
  drag an AP to move it, or type its position), Add AP, Delete (key or button) and Undo
  (Ctrl+Z; planning edits and point edits have separate undo lists, and planning mode undoes
  planning edits; it remembers the last 500 planning edits). At most 400 walls and 32 virtual APs; adding more is refused with a message.
- **Compare with my walk.** The planning map shows only walls, virtual APs and the predicted
  coverage until you tick **Compare with my walk** on the planning panel. The box is off each
  time and is not saved in the survey file; it is greyed out (the tooltip says why) when the
  survey has no measured points or nothing is matched to compare. Ticked, the map shows the
  error marks, their numbers, the key to them, the "not printed" note and the error in the
  hover readout, and the exported PNG matches the screen. The PDF report always lists the errors.
- **Compared with a measured walk.** Match a virtual AP to a measured radio (the list holds the
  radios of the AP inventory, grouped by the same assumption as everywhere else, so two radios
  that assumption cannot tell apart are one). Each point that heard the radio then shows the
  signed error, **predicted minus measured** (plus means the prediction was too optimistic),
  in a list, with a summary (mean, typical size, RMS, range), and on the map as a mark for
  the largest error at that point: a grey circle within 2 dB, a triangle pointing up (too
  high, orange) or down (too low, purple), hollow for 3 to 5 dB and filled for 6 dB or more
  (whole dB; the legend has the key). The number is printed beside a mark only where it
  plainly belongs to that mark and no other; the map says how many are not printed, the
  hover readout gives every error at a point and the PDF report lists them all. A point that
  heard no matched radio is a dotted circle with a cross (no value, never a zero). A point
  that did not hear the radio is not counted and no error is made up for it. The
  summary describes **only that walk and those radios**; it is never presented as an accuracy
  figure for other places, bands or walls, and says so when it rests on fewer than 10 points.
- **Calculated off the UI thread.** Every edit drops the old prediction at once and starts a
  new calculation; a result that was computed from different inputs than the open ones (an
  edit, another scale, another survey) is dropped, never shown. The report waits for a
  prediction that matches the survey.
- **Left out on purpose:** automatic AP placement, several floors.

## Controller data (Cisco 9800), read-only

The **Controller** tab reads AP radios from a Cisco Catalyst 9800 wireless controller over
RESTCONF and shows them next to the laptop's own scan: AP name, model, band, channel, width,
transmit power, channel utilisation, client count, radio state and SSIDs, plus the signal the
laptop hears from that radio (or "not heard"). Filter the table, export it to CSV, and offer the
controller's AP names to the open survey (it asks first; exact BSSID matches only, nothing is
guessed, and names for other BSSIDs are kept).

**What the program does and cannot do**

- It sends **GET requests to four fixed read-only paths and nothing else**. No other method
  exists in the code (a test reads the source to prove it). It does not follow redirects, so
  the credentials can never go to another host, and it uses HTTPS only.
- The certificate and the host name are **always checked**. There is no switch to turn that
  off. A self-signed or private-CA certificate fails with a clear message; choose the CA (or the
  certificate) file in the **CA file** box to trust it instead of the system store.
- The **password is typed each session**, kept only in memory (never in a file, log, error
  message, survey, capture or report) and cleared when the window closes. The host and user
  name are remembered only if you tick the box (default: no).
- Requests are bounded: a timeout, a response size limit, one request per list per refresh,
  **manual refresh by default**, and automatic refresh no faster than every 30 s.
- Whatever the controller sends is untrusted: unknown or missing fields show as "unknown",
  never invented. The channel width has no stated unit in the model, so it is shown as MHz
  only for 20, 40, 80, 160 and 320; any other value is shown as sent, marked "unit unverified".

**Use a dedicated account.** The documented requirement is privilege 15, and **a privilege-15
account can also change the controller**. This program only reads, but the account you give it
can do more, so create a dedicated account for it (and rotate its password), not your own.
(A read-only role is documented for NETCONF only; whether a lower privilege works for these
paths has not been checked.)

**Controller-side setup: these are changes YOU make on the controller, not this program.**
Make them yourself, in your own change process. Cisco documents the commands in the IOS XE 17.4
RESTCONF chapter and in the Catalyst 9800 programmability deployment guide; the 17.12 chapter
was not found, so check your release's documentation before you run anything.

> **WARNING: read this before you type any `aaa` command.** Many production controllers already
> use AAA (local, TACACS+ or RADIUS), and most already have `aaa new-model`. Re-entering the
> `default` method lists **replaces** the existing ones and can lock administrators out (this is
> general IOS behaviour, not something this project tested). First back up the configuration,
> keep a console session open, and look at what is there now with `show run | section aaa`. If
> the controller already uses AAA, do not paste the lines below: ask whoever owns AAA to add the
> dedicated account in the way your network does it.

```
! 1. HTTPS server and RESTCONF (changes the controller)
ip http secure-server
restconf
! 2. Only on a controller with no AAA yet (see the warning above; changes the controller)
aaa new-model
aaa authentication login default local
aaa authorization exec default local
! 3. A dedicated account (changes the controller). Cisco's examples show "username <name>
!    privilege 15 ..."; using "secret" for the password is our inference.
username <name> privilege 15 secret <a long random password>
```

To check that RESTCONF is running, use `show platform software yang-management process`.
To undo (inferred, not from the guides): `no restconf` and remove the account
(`no username <name>`). Do **not** remove `ip http secure-server` if the controller's web UI
uses it.

Give the controller a certificate your laptop trusts (or point **CA file** at the CA that signed
it). The paths read are `/restconf/data/Cisco-IOS-XE-wireless-access-point-oper:access-point-oper-data/`
(`ap-name-mac-map`, `capwap-data`, `radio-oper-data`) and
`/restconf/data/Cisco-IOS-XE-wireless-rrm-oper:rrm-oper-data/rrm-measurement`, with
`Accept: application/yang-data+json`.

**Saving a capture for the author.** *Save capture...* writes the four responses with AP names,
MAC addresses, IP addresses and SSIDs replaced consistently (the same real value always gets the
same replacement, so the lists still join) and **every other text value replaced**. Only the fixed field
names of the four lists are kept as object keys (any other key is replaced), and a known field
keeps its value only if it is inside what that field can hold (a number in its range, an
enumeration from a fixed set, a Cisco AP model number shape); anything else is replaced. So a
field the program does not know shows up as `key-001` with its structure only. The file holds no host,
user name or password. Open it and look before you send it. *Load capture...* shows such a
file offline (marked as not live; its BSSIDs will not match your scan). `--demo` uses
synthetic controller data and sends nothing.

## Security notes

SSIDs and beacon elements come from strangers. Every read is bounded by the
lengths given (and by `dwTotalSize` for the network list), truncated or hostile
data is skipped instead of crashing, control and bidi-override characters are
stripped from names, WLAN buffers are always freed and the handle is always
closed.

## Limits

- Beacon-based data only: no client counts per AP beyond what the AP advertises,
  no packet capture. The survey maps what this adapter hears at the points you measure;
  it estimates where APs are from signal strength alone; coverage is only ever predicted in the
  separate, marked planning mode, from a model that has not been calibrated to any building. Its report is limited to the laptop's adapter:
  no noise floor, no signal-to-noise ratio, nothing from the client side.
- Survey: stop-and-measure only (no continuous walk); floor plans are images, not PDF.
- Survey AP counting is an **assumption**: for the second-best AP, AP count and co-channel
  overlap layers, BSSIDs on the same band and channel whose addresses differ only in the
  last hex digit are counted as one AP (one radio with several SSIDs); an unknown channel
  never merges. Two separate radios on one channel that differ only in the last digit are
  merged by mistake. The beacon does not
  say this; the rule lives in one function (`heatmap.ap_key`) so a BSSID-to-AP-name list can
  override it. Overlap counts only the same band and channel: **adjacent-channel and
  channel-width overlap are not counted.**
- Channel width comes from HT and VHT Operation elements. For 6 GHz it is shown
  as unknown (the HE Operation field order is not verified). VHT "80+80" and
  "80 with a second segment" are labelled, not measured.
- Survey: where several measured points share one map cell, the cell shows the worst of
  them, so a failing point can mark the area up to one cell (about 0.2 to 0.5 m on typical plans,
  larger on a very large plan) around it as failing, never the reverse.
- Survey: at the smallest zoom on a very thin plan the map picture is scaled down without
  smoothing, so a single cell can drop out of the picture there; zoom in or use Fit.
- Windows may return a cached list; scan results depend on the adapter driver.
- A scan takes about 4 seconds (the app waits; it does not use scan notifications).
- Windows only, for live data.

## What is unverified

The 0.1.0 exe was run on a Windows 11 laptop. The 0.2.0 Qt window and the 0.3.0 Survey tab have so far been
rendered only on the offscreen platform (Fusion style) and in unit tests. Treat the
following as untested until someone runs it:

- **The Qt window on a real Windows 11 desktop**, including which Qt style it picks
  (CI logs it) and how light and dark switch live.
- **The live ctypes path has never run against real `wlanapi.dll`.** It is tested
  against a fake DLL. The calling convention and argument types were written from
  the documented signatures.
- Inferred, not read from a header: `WLAN_MAX_NAME_LENGTH` = 256, the
  `WlanQueryInterface` opcode numbers (current connection 7, channel number 8,
  RSSI `0x10000102`), and the 5 GHz channel step of 5 MHz and the band ranges.
- `ERROR_INVALID_STATE` is assumed to be 5023 (the name is documented, the
  number was not confirmed). The app also checks the adapter state first, so it
  rarely needs it.
- **The unit of the receive/transmit rate is not documented.** The app assumes
  kbps and says so in the UI and in the CSV header (`..._unit_unverified`).
- Wait time of 4 seconds after `WlanScan` is a guess that works without a
  notification callback.
- Element layouts (BSS Load, HT Operation, VHT Operation) come from Linux kernel
  headers, not the IEEE text; the code was written independently.
- The unsigned exe has not been checked against SmartScreen or any antivirus.
- The new CI steps (exe size, native screenshots) have not run yet.
- **Survey freshness**: that `ullHostTimestamp` is a FILETIME (100 ns since 1601) is
  assumed. The program checks the converted time is plausible and otherwise keeps the
  entry and counts it as "age unknown", so a different meaning cannot delete data. Whether
  Windows really returns cached entries older than a requested scan, and how often, has
  not been observed on hardware.
- The survey on a real adapter, with a real floor plan, on Windows 11, has not been run.
- **0.8.0 active survey**: the 10 dB gap, the 5 connects, the 2 s timeout and the latency bands
  are project choices. Nothing here has run on a real adapter, a real network or against a real
  server (the tests use a loopback listener and stubs); the demo's roams, drops and latencies
  are made up.
- **Side menu and theme (UI stage 1)**: seen only on the offscreen platform, which draws with Qt's
  Fusion style. The program now sets Fusion itself on every platform, so the look on Windows 11
  should match the screenshots, but that has not been looked at on a real Windows 11 screen
  (fonts, high-DPI scaling, the window frame's own light or dark title bar and live switching
  when Windows changes mode are unchecked).
- **0.7.0 controller data: nothing has been run against a real controller.** The paths and field
  names come from the IOS XE 17.12.1 YANG files; the real JSON shape, the spelling of the
  enumeration values as sent, the unit of `chan-width`, which privilege level is needed and the
  RESTCONF behaviour for an empty list (204 or 404 are both treated as "nothing there") are
  unverified. The client has been tested against a fake TLS layer only, never a socket, and the
  Controller tab has been seen only on the offscreen platform. Use *Save capture...* on a real
  controller and send the file back so the parser can be checked.
- **0.6.0 planning**: the model's exponent for 2.4 and 6 GHz, the band frequencies, the
  default wall losses and the default transmit power are project assumptions; N = 31 at 5.2 GHz
  comes from a secondary source and the ITU text was not read. No prediction has been compared
  with a real walk of a real building; the demo comparison is of synthetic data made with a
  model of the same shape, so its small error says nothing about real sites. Planning has been
  seen only on the offscreen platform.
- **0.5.0 comparison and AP positions**: the difference scale, the 3 dB noise band, the
  estimate weights and the confidence limits are project choices and have not been checked
  against real repeat walks or against surveyed AP locations. The comparison and the new
  PDF sections have been seen only on the offscreen platform.
- **0.4.0 results and report**: the PDF has been written and viewed only on the offscreen
  platform (fonts there are not Windows fonts), never printed and never opened in a
  Windows PDF viewer. The requirement profile numbers are project choices, not checked
  against any vendor or standard. Whether 1, 6 and 11 are the right 2.4 GHz channels for
  a given country is not checked. The AP grouping assumption has not been checked against
  real multi-SSID access points. The new `--screenshots` Results page and the PDF
  self-test have not run in the CI exe build yet.
