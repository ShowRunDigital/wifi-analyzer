# wifi-analyzer

A Windows 11 Wi-Fi analyzer, built to help improve Cisco wireless performance.
This is **step 1**: a read-only scanner and connection monitor. Later steps
(floor-plan walk survey, Cisco 9800 data, monitor-mode capture) are not built.

It only reads and scans. It never connects, disconnects or changes Wi-Fi profiles.

## What it does

- **Networks**: nearby SSIDs with BSSID, signal (dBm), channel, band
  (2.4/5/6 GHz), channel width (when the beacon says), station count and channel
  utilisation (when the AP sends a BSS Load element) and PHY type. Click a
  heading to sort. Hidden networks show as `<hidden>`.
- **Channels**: an overlap graph per band. A dashed outline means the beacon did
  not report a width, so 20 MHz is drawn.
- **Connection**: your current SSID, BSSID, signal, channel and rates, polled every
  2 seconds, with a signal-over-time graph (last 5 minutes) and a log of roams
  (BSSID change), disconnects and reconnects.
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
WiFiAnalyzer.exe --demo       full UI from synthetic data (any OS with tkinter)
WiFiAnalyzer.exe --self-test  no window: check parsing/export on synthetic data, exit 0 or 1
WiFiAnalyzer.exe --self-test --report result.txt   also write the result to a file
WiFiAnalyzer.exe --help
```

`--help` and `--self-test` do not need tkinter or Windows. A windowed exe has no
console, so it **prints nothing** for `--help` (it does not crash, and exits 0);
read this README or run `python -m wifi_analyzer --help` instead. For the same
reason `--self-test` has `--report FILE` to write its result to a file.

## Developing

Python 3.12 or later, standard library only at run time (ctypes + tkinter).

```
python -B -m unittest discover -s tests
python -B -m wifi_analyzer --self-test
ruff check wifi_analyzer tests wifi_analyzer_app.py
ruff format --check wifi_analyzer tests wifi_analyzer_app.py
python -m wifi_analyzer --demo
```

Layout:

| Module | Role |
| --- | --- |
| `wlan_structs.py` | ctypes layouts, fixed-width and packed with explicit padding so tests run on any OS |
| `wlan_api.py` | wlanapi.dll calls (the only Windows-specific code), error mapping |
| `parse.py` | pure bytes to records; bounds-checked, never raises on bad data |
| `monitor.py` | connection history, roam/disconnect detection, scan rate limit |
| `chart.py` | pure chart geometry |
| `export.py` | CSV with formula neutralising and atomic writes |
| `synthetic.py` | byte-buffer builders and the demo source |
| `selftest.py` | the `--self-test` checks |
| `ui.py` | tkinter UI, the only module that imports tkinter |

PyInstaller (6.22.3) is used only in CI (`.github/workflows/build.yml`), which
builds with `--onefile --windowed`, runs the built exe with `--self-test` and
uploads it.

## Security notes

SSIDs and beacon elements come from strangers. Every read is bounded by the
lengths given (and by `dwTotalSize` for the network list), truncated or hostile
data is skipped instead of crashing, control and bidi-override characters are
stripped from names, WLAN buffers are always freed and the handle is always
closed.

## Limits

- Beacon-based data only: no client counts per AP beyond what the AP advertises,
  no packet capture, no dead-spot mapping yet.
- Channel width comes from HT and VHT Operation elements. For 6 GHz it is shown
  as unknown (the HE Operation field order is not verified). VHT "80+80" and
  "80 with a second segment" are labelled, not measured.
- Windows may return a cached list; scan results depend on the adapter driver.
- A scan takes about 4 seconds (the app waits; it does not use scan notifications).
- Windows only, for live data.

## What is unverified

This was built without access to a Windows machine, a tkinter-capable Python or
a real adapter. Treat the following as untested until someone runs it:

- **The UI (`ui.py`) has never been run.** It compiles and is lint-clean only.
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
- The CI workflow has not run yet; its `Start-Process -Wait` self-test step is
  the part most likely to need a tweak.
