"""tkinter user interface. The only module that imports tkinter; keep it thin.

All parsing, sorting keys, chart geometry, history and export logic live in
other modules that are unit-tested. This file only lays out widgets, runs the
worker threads and draws shapes that chart.py computed.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk
from typing import Any

from . import chart, export, parse
from .monitor import MIN_SCAN_INTERVAL_S, ConnectionSample, History
from .wlan_api import WlanError, open_location_settings

SCAN_INTERVAL_S = 15.0
POLL_INTERVAL_S = 2.0
GRAPH_WINDOW_S = 300.0
PALETTE = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf", "#8c564b", "#e377c2"]
MAX_LOG_ROWS = 1000  # same as History's default event cap
UNVERIFIED_RATE = "unit unverified, assumed kbps"


def _color(bssid: str) -> str:
    return PALETTE[sum(map(ord, bssid)) % len(PALETTE)]


def _num_key(value: float | None) -> tuple[bool, float]:
    return (value is None, value if value is not None else 0)


# (id, heading, width, sort key, display text)
COLUMNS: list[tuple[str, str, int, Any, Any]] = [
    ("ssid", "SSID", 170, lambda r: r.ssid.lower(), lambda r: r.ssid),
    ("bssid", "BSSID", 130, lambda r: r.bssid, lambda r: r.bssid),
    ("rssi", "Signal (dBm)", 90, lambda r: r.rssi_dbm, lambda r: str(r.rssi_dbm)),
    ("channel", "Channel", 65, lambda r: _num_key(r.channel), lambda r: _s(r.channel)),
    ("band", "Band", 70, lambda r: r.band, lambda r: r.band),
    ("width", "Width (MHz)", 85, lambda r: _num_key(r.width_mhz), lambda r: r.width_label or "-"),
    ("sta", "Stations", 70, lambda r: _num_key(r.station_count), lambda r: _s(r.station_count)),
    ("util", "Util %", 65, lambda r: _num_key(r.utilisation_pct), lambda r: _s(r.utilisation_pct)),
    ("phy", "PHY", 130, lambda r: r.phy_type, lambda r: r.phy_type),
]


def _s(value: object) -> str:
    return "-" if value is None else str(value)


def _clock(epoch: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(epoch))


class App:
    def __init__(self, root: tk.Tk, source: Any, demo: bool) -> None:
        self.root = root
        self.source = source
        self.demo = demo
        self.records: list[parse.BssRecord] = []
        self.history = History()
        self.sort_col = "rssi"
        self.sort_reverse = True
        self.errors: dict[str, tuple[str, str]] = {}
        self.latest: ConnectionSample | None = None
        self._last_scan_started = 0.0
        self._q: queue.Queue[tuple] = queue.Queue()
        self._stop = threading.Event()
        self._scan_now = threading.Event()

        self._build()
        self._install_exception_handler()
        root.protocol("WM_DELETE_WINDOW", self.close)
        for target in (self._scan_loop, self._conn_loop):
            threading.Thread(target=target, daemon=True).start()
        root.after(250, self._drain)

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        r = self.root
        self.banner = tk.Frame(r, bg="#fde8e8")
        self.banner_text = tk.Label(
            self.banner, bg="#fde8e8", fg="#7a1212", justify="left", anchor="w", wraplength=900
        )
        self.banner_text.pack(side="left", fill="x", expand=True, padx=8, pady=6)
        self.banner_btn = ttk.Button(
            self.banner, text="Open Location settings", command=open_location_settings
        )

        self.notebook = ttk.Notebook(r)
        self.notebook.pack(fill="both", expand=True)
        self._build_networks()
        self._build_channels()
        self._build_connection()

        self.status = tk.StringVar(value="Starting...")
        ttk.Label(r, textvariable=self.status, anchor="w").pack(fill="x", padx=6, pady=3)

    def _build_networks(self) -> None:
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Networks")
        bar = ttk.Frame(tab)
        bar.pack(fill="x", padx=6, pady=6)
        ttk.Button(bar, text="Scan now", command=self.on_scan_now).pack(side="left")
        ttk.Button(bar, text="Export CSV...", command=self.on_export_scan).pack(side="left", padx=6)
        ttk.Label(bar, text="Click a column heading to sort.").pack(side="left", padx=12)
        cols = [c[0] for c in COLUMNS]
        self.tree = ttk.Treeview(tab, columns=cols, show="headings", selectmode="browse")
        for cid, title, width, _key, _text in COLUMNS:
            self.tree.heading(cid, text=title, command=lambda c=cid: self.on_sort(c))
            self.tree.column(cid, width=width, anchor="w")
        sb = ttk.Scrollbar(tab, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True, padx=(6, 0), pady=(0, 6))

    def _build_channels(self) -> None:
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Channels")
        bar = ttk.Frame(tab)
        bar.pack(fill="x", padx=6, pady=6)
        self.band_var = tk.StringVar(value=parse.BAND_24)
        for band in parse.BANDS:
            ttk.Radiobutton(
                bar, text=band, value=band, variable=self.band_var, command=self.draw_channels
            ).pack(side="left", padx=4)
        ttk.Label(
            bar, text="Dashed outline = width not reported by the beacon (20 MHz drawn)."
        ).pack(side="left", padx=12)
        self.chan_canvas = tk.Canvas(tab, bg="white", highlightthickness=0)
        self.chan_canvas.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.chan_canvas.bind("<Configure>", lambda _e: self.draw_channels())

    def _build_connection(self) -> None:
        tab = ttk.Frame(self.notebook)
        self.notebook.add(tab, text="Connection")
        info = ttk.Frame(tab)
        info.pack(fill="x", padx=8, pady=6)
        self.conn_vars: dict[str, tk.StringVar] = {}
        fields = [
            ("state", "State"),
            ("ssid", "SSID"),
            ("bssid", "BSSID"),
            ("signal", "Signal"),
            ("channel", "Channel"),
            ("rx", f"Receive rate ({UNVERIFIED_RATE})"),
            ("tx", f"Transmit rate ({UNVERIFIED_RATE})"),
        ]
        for i, (key, label) in enumerate(fields):
            ttk.Label(info, text=label + ":").grid(row=i, column=0, sticky="w", padx=(0, 8))
            var = tk.StringVar(value="-")
            self.conn_vars[key] = var
            ttk.Label(info, textvariable=var).grid(row=i, column=1, sticky="w")
        self.sig_canvas = tk.Canvas(tab, bg="white", height=220, highlightthickness=0)
        self.sig_canvas.pack(fill="x", padx=8, pady=6)
        self.sig_canvas.bind("<Configure>", lambda _e: self.draw_signal())
        bar = ttk.Frame(tab)
        bar.pack(fill="x", padx=8)
        ttk.Label(bar, text="Roam, disconnect and reconnect log").pack(side="left")
        ttk.Button(bar, text="Export history CSV...", command=self.on_export_history).pack(
            side="right"
        )
        self.log = ttk.Treeview(tab, columns=("time", "kind", "detail"), show="headings", height=8)
        for cid, title, width in (
            ("time", "Time", 80),
            ("kind", "Event", 90),
            ("detail", "Detail", 700),
        ):
            self.log.heading(cid, text=title)
            self.log.column(cid, width=width, anchor="w")
        self.log.pack(fill="both", expand=True, padx=8, pady=6)

    # ----------------------------------------------------------------- workers
    def _scan_loop(self) -> None:
        while not self._stop.is_set():
            self._last_scan_started = time.monotonic()
            try:
                self._q.put(("scan", self.source.scan()))
            except WlanError as exc:
                self._q.put(("error", "scan", exc.kind, str(exc)))
            except Exception as exc:  # the worker must survive; show the type only
                self._q.put(
                    ("error", "scan", "internal", f"Unexpected error ({type(exc).__name__}).")
                )
            self._scan_now.wait(SCAN_INTERVAL_S)
            self._scan_now.clear()

    def _conn_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._q.put(("conn", self.source.connection()))
            except WlanError as exc:
                self._q.put(("error", "conn", exc.kind, str(exc)))
            except Exception as exc:  # the worker must survive; show the type only
                self._q.put(
                    ("error", "conn", "internal", f"Unexpected error ({type(exc).__name__}).")
                )
            self._stop.wait(POLL_INTERVAL_S)

    # ------------------------------------------------------------ main thread
    def _install_exception_handler(self) -> None:
        # tkinter swallows callback errors into a console; a windowed exe has none.
        self.root.report_callback_exception = self._on_callback_exception

    def _on_callback_exception(self, exc_type: Any, exc: BaseException, tb: Any) -> None:
        if sys.stderr is not None:
            traceback.print_exception(exc_type, exc, tb)
        messagebox.showerror(
            "Unexpected error",
            f"{exc_type.__name__}: {exc}\nThe window may not update correctly. "
            "Close and reopen the program.",
        )

    def _drain(self) -> None:
        try:
            while True:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                self._handle_safely(item)
        finally:
            if not self._stop.is_set():
                self.root.after(250, self._drain)

    def _handle_safely(self, item: tuple) -> None:
        key = f"ui-{item[0]}"
        try:
            self._handle(item)
        except Exception as exc:  # one bad message must not freeze the window
            self.errors[key] = (
                "internal",
                f"Internal error ({type(exc).__name__}) while showing {item[0]} data. "
                "Results may be stale.",
            )
            self.show_errors()
        else:
            if self.errors.pop(key, None) is not None:
                self.show_errors()

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "scan":
            res: parse.ScanResult = item[1]
            self.errors.pop("scan", None)
            self.records = res.records
            extra = f" {res.note}" if res.note else ""
            if res.truncated:
                extra += " Some entries were unreadable and skipped."
            self.status.set(f"{len(res.records)} networks at {_clock(time.time())}.{extra}")
            self.refresh_table()
            self.draw_channels()
        elif kind == "conn":
            sample: ConnectionSample = item[1]
            self.errors.pop("conn", None)
            self.latest = sample
            for ev in self.history.add(sample):
                self._add_log_row(ev.time, ev.kind, ev.detail)
            self.update_connection(sample)
            self.draw_signal()
        elif kind == "error":
            _, which, err_kind, message = item
            if err_kind == "too_soon":
                self.status.set(message)
                return
            self.errors[which] = (err_kind, message)
        self.show_errors()

    def _add_log_row(self, when: float, kind: str, detail: str) -> None:
        self.log.insert("", 0, values=(_clock(when), kind, detail))
        for extra in self.log.get_children()[MAX_LOG_ROWS:]:
            self.log.delete(extra)

    def show_errors(self) -> None:
        if not self.errors:
            self.banner.pack_forget()
            return
        denied = [m for k, m in self.errors.values() if k == "access_denied"]
        message = denied[0] if denied else next(iter(self.errors.values()))[1]
        self.banner_text.configure(text=message)
        if denied:
            self.banner_btn.pack(side="right", padx=8)
        else:
            self.banner_btn.pack_forget()
        self.banner.pack(fill="x", before=self.notebook)

    # ----------------------------------------------------------------- actions
    def on_scan_now(self) -> None:
        wait = MIN_SCAN_INTERVAL_S - (time.monotonic() - self._last_scan_started)
        if wait > 0:
            self.status.set(
                f"Scans are limited to one every {MIN_SCAN_INTERVAL_S:.0f} s. "
                f"Try again in {wait:.0f} s."
            )
            return
        self.status.set("Scanning...")
        self._scan_now.set()

    def on_sort(self, col: str) -> None:
        if col == self.sort_col:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_col, self.sort_reverse = col, col == "rssi"
        self.refresh_table()

    def sorted_records(self) -> list[parse.BssRecord]:
        key = next(c[3] for c in COLUMNS if c[0] == self.sort_col)
        return sorted(self.records, key=key, reverse=self.sort_reverse)

    def refresh_table(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for rec in self.sorted_records():
            self.tree.insert("", "end", values=[c[4](rec) for c in COLUMNS])

    def update_connection(self, s: ConnectionSample) -> None:
        v = self.conn_vars
        if not s.connected:
            v["state"].set("Disconnected" + (f" ({s.note})" if s.note else ""))
            for k in ("ssid", "bssid", "signal", "channel", "rx", "tx"):
                v[k].set("-")
            return
        v["state"].set("Connected")
        v["ssid"].set(s.ssid)
        v["bssid"].set(s.bssid or "-")
        est = " (estimated from quality)" if s.rssi_estimated else ""
        v["signal"].set(f"{_s(s.rssi_dbm)} dBm, quality {_s(s.quality)}%{est}")
        v["channel"].set(_s(s.channel))
        v["rx"].set("-" if s.rx_kbps is None else f"{s.rx_kbps / 1000:.0f} Mbps")
        v["tx"].set("-" if s.tx_kbps is None else f"{s.tx_kbps / 1000:.0f} Mbps")

    def _save_path(self, name: str) -> str:
        return filedialog.asksaveasfilename(
            defaultextension=".csv", initialfile=name, filetypes=[("CSV file", "*.csv")]
        )

    def _export(self, name: str, writer: Any) -> None:
        path = self._save_path(name)
        if not path:
            return
        try:
            writer(path)
        except OSError as exc:
            messagebox.showerror("Export failed", f"Could not save the file: {exc.strerror or exc}")
        else:
            self.status.set(f"Saved {path}")

    def on_export_scan(self) -> None:
        recs = self.sorted_records()
        self._export("wifi-scan.csv", lambda p: export.scan_to_csv(p, recs))

    def on_export_history(self) -> None:
        rows = self.history.rows()
        self._export("wifi-connection-history.csv", lambda p: export.history_to_csv(p, rows))

    # ----------------------------------------------------------------- drawing
    def draw_channels(self) -> None:
        c = self.chan_canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        left, bottom, top, right = 36, 26, 14, 14
        if w < 120 or h < 100:
            return
        pw, ph = w - left - right, h - top - bottom
        band = self.band_var.get()
        lo, hi = chart.band_range(band)
        c.create_line(left, top + ph, left + pw, top + ph, fill="#888")
        for dbm in (-30, -50, -70, -90):
            y = top + ph - (dbm - chart.RSSI_MIN) / (chart.RSSI_MAX - chart.RSSI_MIN) * ph
            c.create_line(left, y, left + pw, y, fill="#eee")
            c.create_text(left - 4, y, text=str(dbm), anchor="e", fill="#666", font=("Segoe UI", 8))
        for mhz, label in chart.axis_ticks(band):
            x = left + (mhz - lo) / (hi - lo) * pw
            c.create_line(x, top + ph, x, top + ph + 4, fill="#888")
            c.create_text(x, top + ph + 14, text=label, fill="#444", font=("Segoe UI", 8))
        shapes = chart.channel_shapes(self.records, band, pw, ph)
        if not shapes:
            c.create_text(w / 2, h / 2, text=f"No {band} networks seen", fill="#888")
        for s in shapes:
            pts = [p + (left if i % 2 == 0 else top) for i, p in enumerate(s.points)]
            color = _color(s.bssid)
            if s.nominal:
                c.create_polygon(pts, outline=color, fill="", dash=(4, 3), width=2)
            else:
                c.create_polygon(pts, outline=color, fill=color, stipple="gray25", width=2)
            c.create_text(
                (pts[2] + pts[4]) / 2, pts[3] - 8, text=s.label, fill=color, font=("Segoe UI", 8)
            )

    def draw_signal(self) -> None:
        c = self.sig_canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        left, bottom, top, right = 40, 22, 10, 10
        if w < 120 or h < 80:
            return
        pw, ph = w - left - right, h - top - bottom
        for dbm in (-30, -50, -70, -90):
            y = top + ph - (dbm - chart.RSSI_MIN) / (chart.RSSI_MAX - chart.RSSI_MIN) * ph
            c.create_line(left, y, left + pw, y, fill="#eee")
            c.create_text(left - 4, y, text=str(dbm), anchor="e", fill="#666", font=("Segoe UI", 8))
        c.create_text(left, h - 8, text=f"-{GRAPH_WINDOW_S / 60:.0f} min", anchor="w", fill="#666")
        c.create_text(left + pw, h - 8, text="now", anchor="e", fill="#666")
        segments, roams = chart.signal_segments(
            list(self.history.samples), pw, ph, GRAPH_WINDOW_S, time.time()
        )
        for x in roams:
            c.create_line(left + x, top, left + x, top + ph, fill="#d62728", dash=(3, 3))
        for seg in segments:
            flat: list[float] = []
            for x, y in seg:
                flat += [left + x, top + y]
            if len(flat) >= 4:
                c.create_line(flat, fill="#1f77b4", width=2)
            elif flat:
                c.create_oval(flat[0] - 2, flat[1] - 2, flat[0] + 2, flat[1] + 2, fill="#1f77b4")
        if self.latest is not None and not self.latest.connected:
            c.create_text(left + pw / 2, top + ph / 2, text="Disconnected", fill="#d62728")

    def close(self) -> None:
        self._stop.set()
        self._scan_now.set()
        self.root.destroy()


def _enable_dpi_awareness() -> None:
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # Windows only
    except (AttributeError, OSError, ImportError):
        pass


def run(source: Any, demo: bool = False) -> int:
    _enable_dpi_awareness()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if sys.stderr is not None:
            sys.stderr.write(f"Could not open a window: {exc}\n")
        return 1
    root.title("Wi-Fi Analyzer" + (" - DEMO (synthetic data)" if demo else ""))
    root.geometry("1040x680")
    App(root, source, demo)
    root.mainloop()
    return 0
