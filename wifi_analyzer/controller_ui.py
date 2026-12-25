"""The Controller tab: what a Cisco 9800 controller says about its AP radios, read-only. Qt only.

The logic is elsewhere and tested without Qt: controller_client (the GET-only HTTPS client),
controller_model (tolerant parsing and the match to the scan), controller_capture (sanitised
capture files) and controller_runner (one fetch at a time off the UI thread). This file lays out
the widgets and wires them. Every dialog goes through a ControllerPrompts object (tests replace
it) and everything shown from a controller is drawn as plain text.

The password is typed each session: it is read from the field when a fetch starts, wrapped in a
Secret and given to the client, and cleared when the window closes. Only the host and user name
may be remembered, and only when the user ticks the box.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSettings,
    QSortFilterProxyModel,
    Qt,
    QTimer,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from . import controller_capture as ccap
from . import controller_client as cc
from . import controller_model as cm
from . import controller_runner as crun
from . import export, theme
from . import synthetic as syn

NOTICE = (
    "Read-only: this tool only reads from the controller (GET requests); it cannot change it. "
    "The documented requirement is a privilege-15 account, and a privilege-15 account can also "
    "change the controller, so use a dedicated account (see the README). The password is asked "
    "each session and never saved. The certificate is always checked."
)
AUTO_CHOICES = (
    (0, "Manual refresh"),
    (30, "Every 30 s"),
    (60, "Every minute"),
    (300, "Every 5 min"),
)
POLL_MS = 250
_NO_PARENT = QModelIndex()  # default argument for model methods


class SettingsStore(Protocol):
    def load(self) -> tuple[str, str] | None: ...
    def save(self, host: str, user: str) -> None: ...
    def clear(self) -> None: ...


class MemoryStore:
    """Nothing is written anywhere (demo mode, and tests)."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def load(self) -> tuple[str, str] | None:
        if "host" in self._data:
            return self._data["host"], self._data.get("user", "")
        return None

    def save(self, host: str, user: str) -> None:
        self._data = {"host": host, "user": user}

    def clear(self) -> None:
        self._data = {}

    def dump(self) -> dict[str, str]:
        return dict(self._data)


class QtSettingsStore:
    """The host and user name, in the user's own settings (registry or settings file). The
    password has no key here and is never given to this class."""

    def __init__(self) -> None:
        self._s = QSettings("ShowRunDigital", "WiFiAnalyzer")

    def load(self) -> tuple[str, str] | None:
        host = self._s.value("controller/host", "")
        user = self._s.value("controller/user", "")
        if isinstance(host, str) and host:
            return host, user if isinstance(user, str) else ""
        return None

    def save(self, host: str, user: str) -> None:
        self._s.setValue("controller/host", host)
        self._s.setValue("controller/user", user)
        self._s.sync()

    def clear(self) -> None:
        self._s.remove("controller")
        self._s.sync()


class ControllerPrompts:
    """Every dialog the tab can show. Tests replace this class."""

    def open_ca(self, parent: QWidget) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            parent,
            "CA or certificate file (PEM)",
            "",
            "Certificates (*.pem *.crt *.cer);;All files (*)",
        )
        return path or None

    def open_capture(self, parent: QWidget) -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            parent, "Open capture", "", "Controller capture (*.json)"
        )
        return path or None

    def save_capture(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Save capture (names and addresses replaced)", suggested,
            "Controller capture (*.json)",
        )  # fmt: skip
        return path or None

    def save_csv(self, parent: QWidget, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Export controller radios", suggested, "CSV file (*.csv)"
        )
        return path or None

    def confirm(self, parent: QWidget, title: str, text: str) -> bool:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            parent,
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def error(self, parent: QWidget, title: str, text: str) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Critical, title, text, QMessageBox.StandardButton.Ok, parent
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()


# ------------------------------------------------------------------------------ table
class ControllerModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.radios: list[cm.Radio] = []
        self.matches: dict[str, cm.HeardRadio] | None = None

    def set_data(self, radios: Sequence[cm.Radio], matches: dict[str, cm.HeardRadio] | None):
        self.beginResetModel()
        self.radios = list(radios)
        self.matches = matches
        self.endResetModel()

    def set_matches(self, matches: dict[str, cm.HeardRadio] | None) -> None:
        self.matches = matches
        if self.radios:
            last = self.index(len(self.radios) - 1, len(cm.COLUMNS) - 1)
            self.dataChanged.emit(self.index(0, 0), last)

    def heard(self, row: int) -> cm.HeardRadio | None:
        return cm.heard_for(self.radios[row], self.matches)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self.radios)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _NO_PARENT) -> int:
        return 0 if parent.isValid() else len(cm.COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = 0) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return cm.COLUMNS[section][1]
        if role == Qt.ItemDataRole.TextAlignmentRole and cm.COLUMNS[section][2]:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = 0) -> Any:
        if not index.isValid():
            return None
        col, radio = cm.COLUMNS[index.column()], self.radios[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return cm.cell_texts(radio, self.heard(index.row()))[col[0]]
        if role == Qt.ItemDataRole.UserRole:
            return cm.sort_value(radio, col[0], self.heard(index.row()))
        if role == Qt.ItemDataRole.TextAlignmentRole and col[2]:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole and col[0] == "ap_name":
            lines = [radio.ap_name or cm.UNKNOWN, f"AP MAC {radio.ap_mac}, radio slot {radio.slot}"]
            if radio.ap_ip:
                lines.append(f"Address {radio.ap_ip}")
            lines += [f"{b}  {s or ''}".rstrip() for b, s in radio.bssids]
            return theme.tooltip_text("\n".join(lines))
        return None


class _Proxy(QSortFilterProxyModel):
    """Sorts by real values (unknown last either way) and filters on every column."""

    def __init__(self, source: ControllerModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._src = source
        self.needle = ""
        self.setSourceModel(source)

    def set_needle(self, text: str) -> None:
        self.beginFilterChange()
        self.needle = text
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, row: int, parent: QModelIndex | QPersistentModelIndex) -> bool:
        return cm.filter_matches(self._src.radios[row], self._src.heard(row), self.needle)

    def lessThan(self, left: QModelIndex | QPersistentModelIndex, right: Any) -> bool:
        a = left.data(Qt.ItemDataRole.UserRole)
        b = right.data(Qt.ItemDataRole.UserRole)
        descending = self.sortOrder() == Qt.SortOrder.DescendingOrder
        if a is None or b is None:
            if a is None and b is None:
                return False
            return (a is None) == descending  # unknown is "last" whichever way it is sorted
        return bool(a < b)


def _label(text: str = "", muted: bool = False, wrap: bool = False) -> QLabel:
    lab = theme.MutedLabel(text) if muted else QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(wrap)
    return lab


# -------------------------------------------------------------------------------- tab
class ControllerTab(QWidget):
    def __init__(
        self,
        demo: bool = False,
        store: SettingsStore | None = None,
        prompts: ControllerPrompts | None = None,
        survey: Any = None,
        client_factory: Callable[[cc.ConnectionSettings, cc.Secret], cc.Client] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self.demo = demo
        self.store: Any = (
            store if store is not None else (MemoryStore() if demo else QtSettingsStore())
        )
        self.prompts = prompts or ControllerPrompts()
        self.survey = survey  # the Survey tab: names for its BSSIDs go there, on request
        self._factory = client_factory or cc.Client
        self.runner = crun.ControllerRunner(clock)
        self.docs: dict[str, Any] | None = None  # the last raw responses, in memory only
        self.snapshot: cm.Snapshot | None = None
        self.records: list[Any] = []
        self.matches: dict[str, cm.HeardRadio] | None = None
        self._token: Any = None
        self._source = ""
        self._demo_n = 0
        self._build()
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(POLL_MS)
        self.poll_timer.timeout.connect(self.poll)
        self.auto_timer = QTimer(self)
        self.auto_timer.timeout.connect(self.on_auto_tick)
        saved = None if demo else self.store.load()
        if saved:
            self.host_edit.setText(saved[0])
            self.user_edit.setText(saved[1])
            self.remember_box.setChecked(True)
        for edit in (self.host_edit, self.user_edit, self.ca_edit):
            edit.textChanged.connect(self._settings_changed)
        self.remember_box.toggled.connect(self._remember_toggled)
        self.auto_combo.currentIndexChanged.connect(self._auto_changed)
        if demo:
            self.show_docs(syn.demo_controller_docs(0), "demo")
        else:
            self._set_status("Enter the controller and an account, then press Get data.")

    def __repr__(self) -> str:
        return f"ControllerTab(source={self._source!r}, radios={self._radio_count()})"

    # ----------------------------------------------------------------------- layout
    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 8, 0, 8)
        col.setSpacing(6)
        self.notice = _label(NOTICE, muted=True, wrap=True)
        col.addWidget(self.notice)

        form = QGridLayout()
        form.setHorizontalSpacing(8)
        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("controller.example or 192.0.2.10:443")
        self.user_edit = QLineEdit()
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("asked every session, never saved")
        self.ca_edit = QLineEdit()
        self.ca_edit.setPlaceholderText("optional: CA or certificate file (PEM) to trust")
        self.browse_btn = QPushButton("Browse...")
        self.browse_btn.clicked.connect(lambda _c=False: self.on_browse_ca())
        self.remember_box = QCheckBox("Remember host and user name")
        self.remember_box.setToolTip("Only the host and user name. The password is never saved.")
        self.auto_combo = QComboBox()
        for seconds, text in AUTO_CHOICES:
            self.auto_combo.addItem(text, seconds)
        for edit in (self.host_edit, self.user_edit, self.password_edit, self.ca_edit):
            edit.setMinimumWidth(96)
        form.addWidget(_label("Controller"), 0, 0)
        form.addWidget(self.host_edit, 0, 1)
        form.addWidget(_label("User name"), 0, 2)
        form.addWidget(self.user_edit, 0, 3)
        form.addWidget(_label("Password"), 0, 4)
        form.addWidget(self.password_edit, 0, 5)
        form.addWidget(_label("CA file"), 1, 0)
        form.addWidget(self.ca_edit, 1, 1, 1, 2)
        form.addWidget(self.browse_btn, 1, 3)
        form.addWidget(self.auto_combo, 1, 4, 1, 2)
        form.setColumnStretch(1, 3)
        form.setColumnStretch(3, 2)
        form.setColumnStretch(5, 2)
        col.addLayout(form)
        self._form_widgets = (
            self.host_edit, self.user_edit, self.password_edit, self.ca_edit, self.browse_btn,
            self.remember_box,
        )  # fmt: skip
        if self.demo:
            for w in self._form_widgets:
                w.setEnabled(False)

        bar = QHBoxLayout()
        self.get_btn = QPushButton("Get demo data" if self.demo else "Get data")
        self.get_btn.clicked.connect(lambda _c=False: self.on_get())
        self.load_btn = QPushButton("Load capture...")
        self.load_btn.clicked.connect(lambda _c=False: self.on_load_capture())
        self.save_btn = QPushButton("Save capture...")
        self.save_btn.setToolTip("Writes the four responses with names and addresses replaced")
        self.save_btn.clicked.connect(lambda _c=False: self.on_save_capture())
        self.csv_btn = QPushButton("Export CSV...")
        self.csv_btn.clicked.connect(lambda _c=False: self.on_export_csv())
        self.names_btn = QPushButton("Use AP names in survey...")
        self.names_btn.clicked.connect(lambda _c=False: self.on_use_names())
        for b in (self.get_btn, self.load_btn, self.save_btn, self.csv_btn, self.names_btn):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.remember_box)
        col.addLayout(bar)
        self.status_label = _label("", wrap=True)
        col.addWidget(self.status_label)

        row = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter: AP name, model, SSID, BSSID, channel...")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._filter_changed)
        row.addWidget(self.filter_edit, 1)
        self.summary_label = _label("", muted=True)
        row.addWidget(self.summary_label, 2)
        col.addLayout(row)

        self.model = ControllerModel(self)
        self.proxy = _Proxy(self.model, self)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSortIndicatorShown(True)
        widths = (100, 80, 58, 62, 112, 92, 56, 62, 92, 96, 88)
        for i, w in enumerate(widths):
            self.table.setColumnWidth(i, w)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        col.addWidget(self.table, 1)

    # ------------------------------------------------------------------------ helpers
    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _radio_count(self) -> int:
        return len(self.snapshot.radios) if self.snapshot else 0

    def _filter_changed(self, text: str) -> None:
        self.proxy.set_needle(text)
        self._update_summary()

    def _update_summary(self) -> None:
        snap = self.snapshot
        if snap is None:
            self.summary_label.setText("")
            return
        aps = len({r.ap_mac for r in snap.radios})
        text = f"{len(snap.radios)} radios on {aps} APs."
        if self.matches is not None:
            only = cm.scan_only_count(snap.radios, self.records)
            text += (
                f" {len(self.matches)} heard here; {only} scanned BSSIDs are not on the controller."
            )
        else:
            text += " No scan yet: nothing is matched."
        shown = self.proxy.rowCount()
        if shown != len(snap.radios):
            text += f" Showing {shown}."
        if snap.notes:
            text += " " + " ".join(snap.notes[:2])
        self.summary_label.setText(text)
        self.summary_label.setToolTip(
            theme.tooltip_text("\n".join(snap.notes)) if snap.notes else ""
        )

    def _rematch(self) -> None:
        if self.snapshot is None or not self.records:
            self.matches = None
        else:
            self.matches = cm.match_scan(self.snapshot.radios, self.records)
        self.model.set_matches(self.matches)
        self._update_summary()

    # --------------------------------------------------------------------- data in
    def set_scan(self, records: list[Any]) -> None:
        """The laptop's latest scan: which controller radios it hears, and how loud."""
        self.records = list(records)
        self._rematch()

    def show_docs(self, docs: dict[str, Any], kind: str, where: str = "") -> bool:
        """Parse four responses and show them. kind: "live", "demo" or "capture". If they
        cannot be read, nothing changes and a message says so."""
        try:
            snapshot = cm.parse_all(docs)
        except Exception as exc:  # untrusted data: whatever it does, the window must survive
            self._set_status(
                f"The controller's data could not be read ({type(exc).__name__}). "
                "What was shown before is unchanged."
            )
            return False
        self.docs = docs
        self.snapshot = snapshot
        self._source = kind
        self.matches = cm.match_scan(self.snapshot.radios, self.records) if self.records else None
        self.model.set_data(self.snapshot.radios, self.matches)
        stamp = time.strftime("%H:%M:%S")
        if kind == "live":
            text = f"Live data from {where} at {stamp}."
        elif kind == "demo":
            text = f"Demo data (synthetic) at {stamp}. Nothing was sent over the network."
        else:
            text = (
                f"Offline: capture file {where} (names and addresses replaced). Not live data, "
                "and its BSSIDs will not match this laptop's scan."
            )
        missing = [n for n in cm.LIST_NAMES if docs.get(n) is None]
        if missing and kind != "capture":
            text += " Not available from the controller: " + ", ".join(missing) + "."
        self._set_status(text)
        self._update_summary()
        self.save_btn.setEnabled(True)
        return True

    # -------------------------------------------------------------------- fetching
    def _settings_changed(self, _text: str = "") -> None:
        """The connection settings were edited: a run in progress is for something else, and
        nothing refreshes by itself until Get data is pressed again."""
        if self.runner.busy() or self.auto_timer.isActive():
            self._set_status("The settings changed, so that request was dropped. Press Get data.")
        self._token = None
        self.runner.cancel()
        self.auto_timer.stop()

    def _remember_toggled(self, on: bool) -> None:
        if not on:
            self.store.clear()

    def on_browse_ca(self) -> None:
        path = self.prompts.open_ca(self)
        if path:
            self.ca_edit.setText(path)

    def on_get(self) -> None:
        self._start_fetch(auto=False)

    def on_auto_tick(self) -> None:
        if not self.runner.busy():
            self._start_fetch(auto=True)

    def _start_fetch(self, auto: bool) -> None:
        if self.demo:
            self._demo_n += 1
            n = self._demo_n
            token: Any = ("demo",)

            def source() -> cc.RawFetch:
                return cc.RawFetch(syn.demo_controller_docs(n))

        else:
            try:
                host, port = cc.parse_host(self.host_edit.text())
                settings = cc.ConnectionSettings(
                    host, port, self.user_edit.text().strip(), self.ca_edit.text().strip()
                )
                client = self._factory(settings, cc.Secret(self.password_edit.text()))
            except cc.ControllerError as exc:
                self._set_status(exc.message)
                self.auto_timer.stop()
                return
            token = (host, port, settings.username, settings.ca_file)
            source = client.fetch_all
            del client  # the bound method holds the only reference to the password
        self._token = token
        if self.runner.start(source, token, auto=auto) is None:
            if not auto:
                self._set_status(
                    "Still working on the last request."
                    if self.runner.busy()
                    else "Please wait a moment before refreshing again."
                )
            return
        if not self.demo:
            self._set_status(f"Contacting {token[0]}:{token[1]} ...")
        self.poll_timer.start()

    def poll(self) -> None:
        """Called by a timer on the UI thread: take finished runs, drop the stale ones."""
        for res in self.runner.poll():
            if not self.runner.is_current(res) or res.token != self._token:
                continue  # started for settings that have since changed, or replaced
            if res.error is not None:
                kind, words = res.error
                self._set_status(words)
                self.auto_timer.stop()
                continue
            assert res.fetch is not None
            if self.demo:
                self.show_docs(res.fetch.docs, "demo")
            else:
                if self.show_docs(res.fetch.docs, "live", f"{res.token[0]}:{res.token[1]}"):
                    self._remember()
            self._arm_auto()
            if not self.demo and not cc.clamp_auto_refresh(self.auto_combo.currentData()):
                self.password_edit.clear()  # manual refresh: the password is asked for again
        if not self.runner.busy():
            self.poll_timer.stop()

    def _remember(self) -> None:
        if self.remember_box.isChecked():
            self.store.save(self.host_edit.text().strip(), self.user_edit.text().strip())
        else:
            self.store.clear()

    def _auto_changed(self, _index: int = 0) -> None:
        self._arm_auto()
        if not self.demo and not cc.clamp_auto_refresh(self.auto_combo.currentData()):
            self.password_edit.clear()  # no refresh will need it any more

    def _arm_auto(self) -> None:
        seconds = cc.clamp_auto_refresh(self.auto_combo.currentData())
        ok = self._source in ("live", "demo") and self._token is not None
        if seconds and ok:
            self.auto_timer.setInterval(seconds * 1000)
            self.auto_timer.start()
        else:
            self.auto_timer.stop()

    # ------------------------------------------------------------------ capture files
    def on_load_capture(self) -> None:
        path = self.prompts.open_capture(self)
        if path:
            self.load_capture(path)

    def load_capture(self, path: Path | str) -> bool:
        try:
            docs = ccap.load_capture(path)
        except ccap.CaptureError as exc:
            self.prompts.error(self, "Capture", f"This file was not opened: {exc}")
            return False
        self._settings_changed()
        return self.show_docs(docs, "capture", Path(path).name)

    def on_save_capture(self) -> None:
        if self.docs is None:
            self._set_status("There is nothing to save yet. Get data first.")
            return
        path = self.prompts.save_capture(self, "controller-capture.json")
        if path:
            self.save_capture(path)

    def save_capture(self, path: Path | str) -> bool:
        if self.docs is None:
            return False
        try:
            ccap.save_capture(path, self.docs)
        except OSError as exc:
            self.prompts.error(self, "Capture", f"Could not save: {exc.strerror or exc}")
            return False
        self._set_status(
            f"Saved {Path(path).name}: the four responses with every name, address and "
            "other text replaced. Look it over before you send it."
        )
        return True

    # ------------------------------------------------------------------------- export
    def on_export_csv(self) -> None:
        if self.snapshot is None:
            self._set_status("There is nothing to export yet.")
            return
        path = self.prompts.save_csv(self, "controller-radios.csv")
        if path:
            self.export_csv(path)

    def export_csv(self, path: Path | str) -> bool:
        if self.snapshot is None:
            return False
        header, rows = cm.csv_table(self.snapshot.radios, self.matches)
        try:
            export.controller_to_csv(path, header, rows)
        except OSError as exc:
            self.prompts.error(self, "Export", f"Could not save: {exc.strerror or exc}")
            return False
        self._set_status(f"Exported {len(rows)} radios to {Path(path).name}.")
        return True

    # ----------------------------------------------------------------- survey names
    def on_use_names(self) -> None:
        if self.survey is None or self.snapshot is None:
            self._set_status("Open the Survey tab and get controller data first.")
            return
        names, left_out = cm.survey_names(self.snapshot.radios)
        use, replaced = self.survey.controller_names_preview(names)
        if not use:
            self._set_status(
                "The open survey has not heard any of the controller's radios (exact BSSIDs "
                "only), so there is nothing to name."
            )
            return
        text = (
            f"Use the controller's AP names for {len(use)} BSSIDs heard in the open survey?\n\n"
            f"{replaced} of them replace a different name that is already there. Names for "
            f"other BSSIDs are kept. {left_out} controller BSSIDs were left out (no usable "
            "name, or two different names). Only exact BSSID matches are used; nothing is "
            "guessed."
        )
        if not self.prompts.confirm(self, "AP names from the controller", text):
            return
        if self.survey.apply_controller_names(names):
            self._set_status(f"Named {len(use)} BSSIDs in the survey from the controller.")

    # ---------------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        """Stop everything and forget the password (the window is closing)."""
        self.runner.cancel()
        self.poll_timer.stop()
        self.auto_timer.stop()
        self.password_edit.clear()
