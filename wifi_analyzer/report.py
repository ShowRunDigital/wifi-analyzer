"""The PDF report of a walk survey (A4). Qt only; every result comes from analysis.py.

All text that came from outside (network names, BSSIDs, AP names, floor-plan text) is drawn
with QPainter.drawText on a plain string. Nothing here ever builds HTML or rich text, so a
network called "<b>x</b>" is printed as those characters. The report is written from the
Analysis's own frozen copy of the survey, never from the live one, and written to a temporary
file that replaces the target only when it is a PDF.

The page is laid out in points (the PDF's resolution is set to 72 per inch). Colour is never
the only cue: pass and fail carry a label and a different glyph, and the maps keep the
hatching the Survey tab uses for areas below the pass level.
"""

from __future__ import annotations

import math
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QMarginsF, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
)

from . import __version__, parse, survey_active
from . import analysis as an
from . import heatmap as hm
from . import predict as pr
from . import survey_aps as sa
from . import survey_compare as sc
from . import survey_model as sm
from .predict_runner import PredictResult
from .survey_compare_view import render_ap_image, render_diff_image
from .survey_plan_view import render_prediction_image
from .survey_view import coverage_mask, nice_length, render_map_image

MARGIN = 40.0
INK = QColor("#191919")
MUTED = QColor("#595959")
RULE = QColor("#c8c8c8")
GOOD, BAD, NEUTRAL = QColor("#0aac23"), QColor("#dc3c3d"), QColor("#767676")
MAX_SSIDS_PER_CELL = 6  # more are counted, never cut off mid-name
MAP_MAX_HEIGHT = 285.0
MAP_PIXELS_PER_POINT = 2.2
MASKED_BSSID = "xx:xx:xx:xx:xx:xx"
PRIVACY_NOTE = (
    "This report contains real network names and addresses (SSIDs and BSSIDs) from the "
    "place that was surveyed. Share it only with people who may see them, or mask them "
    "when you create the report."
)
MASK_NOTE = (
    "Network names (SSIDs), addresses (BSSIDs) and AP names (virtual APs included) are masked in "
    "this report. "
    "Not masked: any text inside the floor-plan picture, the times of the points and the "
    "size of the plan."
)

LIMITS = (
    "Laptop adapter only. Every reading comes from this computer's Wi-Fi adapter, held "
    "where the surveyor stood. A phone, a scanner or a different laptop can hear more or "
    "less. Nothing was measured from the client side.",
    "Signal level only, in dBm as the adapter reports it. Noise, interference from "
    "non-Wi-Fi sources and signal-to-noise ratio were not measured, so a pass here does not "
    "prove the Wi-Fi is usable. How accurate the adapter's dBm figure is has not been "
    "verified.",
    "Access points are grouped by an assumption: BSSIDs on the same band and channel that "
    "differ only in the last hex digit are one AP (one radio, several network names). It "
    "can merge two radios or split one. A BSSID-to-name file overrides it. This grouping "
    "has not been checked against vendor documentation.",
    "The survey cannot tell which access points belong to this site. Neighbours' APs are "
    "listed and counted like any other.",
    "Only the measured area is judged: the part of the plan within the survey radius of a "
    "measured point. Between points the map is an estimate (inverse-distance weighting, "
    "this project's choice). A map cell that holds measured points shows the WORST of them, "
    "so no result is better than a measurement, but a weak spot between points that nobody "
    "measured cannot be seen.",
    "Co-channel counts only APs on the same channel and band. Adjacent-channel overlap and "
    "channel width are not counted.",
    "The default thresholds of the profiles are this project's choices, not a standard and "
    "not a vendor's figures. Edit them to match your requirement.",
    "Channels 1, 6 and 11 are the usual non-overlapping plan for 2.4 GHz where local rules "
    "allow those channels; this program does not know your country's rules or your design.",
    "Access point positions are ESTIMATES made from where each AP was heard strongest (a "
    "weighted centre of its strongest readings), not measurements of where it is. An AP "
    "outside the walked area is placed at its edge. A position placed by hand is the "
    "surveyor's word, not a measurement.",
    "A comparison needs two walks of the same plan. Differences within a few dB are "
    "measurement noise and are shown as unchanged; the walks are not repeated measurements of "
    "one thing, so a change may also come from the surveyor, the device or the time of day.",
    "Predicted coverage, where the report has it, is a PREDICTION from a planning model, not a "
    "measurement. Its wall losses and exponent are planning estimates that published sources "
    "disagree on widely, and the error shown against the walk describes that walk only. A "
    "virtual AP is matched to a measured radio as this program groups radios (the assumption "
    "above), so two radios it cannot tell apart are one.",
    "Active measurements (the connection, the latency and the weaker-AP check) describe what "
    "this laptop experienced at each point, are kept apart from the requirement results and "
    "change no verdict. The weaker-AP threshold is this project's choice. Only the start and "
    "the end of each point are checked, so a drop and a return in between is not seen. The "
    "latency test is a few TCP connects; it measures the time to connect, not throughput, and "
    "the server it used is deliberately not recorded anywhere.",
    "This program has not been compared with a calibrated survey tool, and its survey has "
    "not yet been run on real hardware at a real site. Treat the results as indicative.",
)


class ReportError(Exception):
    """The report could not be written. The message is plain wording that is safe to show."""


@dataclass(frozen=True)
class ReportOptions:
    mask: bool = False  # hide SSIDs and BSSIDs (replaced by numbers and x's)
    now: float | None = None  # the report date, epoch seconds; None: the current time


def clean(text: str) -> str:
    """Text for drawing: control and format characters removed, on one line. Never shortened:
    anything that could be too long is bounded and counted by the caller, in words."""
    return parse.sanitize_text(" ".join(str(text).split()))


class Masker:
    """Replaces SSIDs by 'SSID n', AP names by 'AP name n' and BSSIDs by x's when masking is on,
    else changes nothing. The numbers follow the sorted order, so they are stable."""

    def __init__(self, on: bool, ssids: list[str], names: list[str] | None = None) -> None:
        self.on = on
        self._name = {
            n: f"AP name {i}" for i, n in enumerate(sorted({x for x in names or [] if x}), 1)
        }
        names = sorted({s for s in ssids if s not in (parse.HIDDEN_LABEL, parse.INVALID_LABEL)})
        self._ssid = {s: f"SSID {i}" for i, s in enumerate(names, start=1)}

    def ssid(self, text: str) -> str:
        return self._ssid.get(text, text) if self.on else text

    def name(self, text: str) -> str:
        return self._name.get(text, text) if self.on else text

    def bssid(self, text: str) -> str:
        return MASKED_BSSID if self.on else text


def _iso_date(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d")


def _iso_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d %H:%M UTC")


class _Doc:
    """A cursor that lays text, tables and pictures down the pages. Units are points: the
    painter is scaled from the PDF's 1200 dpi so that fonts are laid out at full precision."""

    def __init__(
        self, writer: QPdfWriter, p: QPainter, capture: list[str] | None, footer: str
    ) -> None:
        self.writer, self.p = writer, p
        self.capture = capture
        self.footer = footer
        self.scale = writer.resolution() / 72.0
        p.scale(self.scale, self.scale)
        self.width = writer.width() / self.scale
        self.height = writer.height() / self.scale
        self.left = MARGIN
        self.cw = self.width - 2 * MARGIN
        self.bottom = self.height - MARGIN - 14
        self.y = MARGIN
        self.pages = 1
        self.family = QFont().family()
        self._fm: dict[tuple[float, bool], QFontMetricsF] = {}

    # -- fonts and measuring
    def font(self, px: float, bold: bool = False) -> QFont:
        f = QFont(self.family)
        f.setPointSizeF(px)  # one point is one logical unit here
        f.setBold(bold)
        return f

    def metrics(self, px: float, bold: bool) -> QFontMetricsF:
        key = (px, bold)
        if key not in self._fm:
            self._fm[key] = QFontMetricsF(self.font(px, bold), self.p.device())
        return self._fm[key]

    def line_height(self, px: float, bold: bool) -> float:
        return self.metrics(px, bold).lineSpacing() / self.scale

    def wrap(self, text: str, px: float, bold: bool, width: float) -> list[str]:
        """Break text into lines no wider than `width`: at spaces, and inside a word only
        when that one word is wider than the line (a long hostile name cannot spill out)."""
        fm = self.metrics(px, bold)

        def adv(t: str) -> float:
            return fm.horizontalAdvance(t) / self.scale

        out: list[str] = []
        cur = ""
        for word in text.split(" "):
            while adv(word) > width and len(word) > 1:
                if cur:
                    out.append(cur)
                    cur = ""
                n = 1
                while n < len(word) and adv(word[: n + 1]) <= width:
                    n += 1
                out.append(word[:n])
                word = word[n:]
            cand = word if not cur else cur + " " + word
            if adv(cand) <= width:
                cur = cand
            else:
                out.append(cur)
                cur = word
        if cur or not out:
            out.append(cur)
        return out

    def measure(self, text: str, px: float, bold: bool, width: float) -> float:
        return len(self.wrap(text, px, bold, width)) * self.line_height(px, bold)

    def draw(
        self, x: float, y: float, width: float, text: str, px: float, bold: bool = False, color=INK
    ) -> float:
        """The one place text is drawn: plain strings, line by line. Returns the height used."""
        if self.capture is not None:
            self.capture.append(text)
        self.p.setFont(self.font(px, bold))
        self.p.setPen(color)
        fm = self.metrics(px, bold)
        step = self.line_height(px, bold)
        lines = self.wrap(text, px, bold, width)
        for i, line in enumerate(lines):
            self.p.drawText(QPointF(x, y + i * step + fm.ascent() / self.scale), line)
        return len(lines) * step

    # -- pages
    def _draw_footer(self) -> None:
        self.p.setPen(QPen(RULE, 0.5))
        y = self.height - MARGIN
        self.p.drawLine(QPointF(self.left, y), QPointF(self.left + self.cw, y))
        self.draw(self.left, y + 3, self.cw, f"{self.footer}  |  page {self.pages}", 7, color=MUTED)

    def new_page(self) -> None:
        self._draw_footer()
        if not self.writer.newPage():
            raise ReportError("Could not add a page to the PDF.")
        self.pages += 1
        self.y = MARGIN

    def ensure(self, h: float) -> None:
        if self.y + h > self.bottom and self.y > MARGIN:
            self.new_page()

    def finish(self) -> int:
        self._draw_footer()
        return self.pages

    # -- content
    def gap(self, h: float) -> None:
        self.y += h

    def para(
        self, text: str, px: float = 9, bold: bool = False, indent: float = 0, color=INK
    ) -> None:
        text = clean(text)
        width = self.cw - indent
        step = self.line_height(px, bold)
        lines = self.wrap(text, px, bold, width)
        if self.capture is not None:
            self.capture.append(text)
        self.p.setFont(self.font(px, bold))
        self.p.setPen(color)
        ascent = self.metrics(px, bold).ascent() / self.scale
        for i, line in enumerate(lines):
            # a paragraph longer than a page simply continues on the next one
            if self.y + step > self.bottom and self.y > MARGIN:
                self.new_page()
                self.p.setFont(self.font(px, bold))
                self.p.setPen(color)
            self.p.drawText(QPointF(self.left + indent, self.y + ascent), line)
            self.y += step
            if i == len(lines) - 1:
                self.y += 3

    def heading(self, text: str, px: float = 14) -> None:
        self.ensure(px * 3)
        self.gap(8)
        self.draw(self.left, self.y, self.cw, clean(text), px, True)
        self.y += px * 1.5 + 2
        self.p.setPen(QPen(RULE, 0.75))
        self.p.drawLine(QPointF(self.left, self.y), QPointF(self.left + self.cw, self.y))
        self.y += 6

    def table(
        self,
        columns: list[tuple[str, float]],
        rows: list[list[str]],
        px: float = 8,
    ) -> None:
        """Columns are (title, share of the width). Long cells wrap; the title row repeats
        on every page."""
        total = sum(w for _, w in columns)
        widths = [self.cw * w / total for _, w in columns]
        pad = 3.0

        def row_height(cells: list[str], bold: bool) -> float:
            return (
                max(
                    self.measure(c, px, bold, w - 2 * pad)
                    for c, w in zip(cells, widths, strict=True)
                )
                + 2 * pad
            )

        def draw_row(cells: list[str], bold: bool, shade: bool) -> None:
            h = row_height(cells, bold)
            if self.y + h > self.bottom and self.y > MARGIN:
                self.new_page()
                head()
            if shade:
                self.p.fillRect(QRectF(self.left, self.y, self.cw, h), QColor("#f1f1f1"))
            x = self.left
            for c, w in zip(cells, widths, strict=True):
                self.draw(x + pad, self.y + pad, w - 2 * pad, c, px, bold)
                x += w
            self.p.setPen(QPen(RULE, 0.5))
            self.p.drawLine(
                QPointF(self.left, self.y + h), QPointF(self.left + self.cw, self.y + h)
            )
            self.y += h

        def head() -> None:
            draw_row([t for t, _ in columns], True, True)

        head()
        for cells in rows:
            draw_row([clean(c) for c in cells], False, False)
        self.gap(6)

    def badge(self, ok: bool | None, x: float, y: float, size: float = 14) -> None:
        """A pass or fail mark that does not rely on colour: a check or a cross in a box."""
        colour = NEUTRAL if ok is None else GOOD if ok else BAD
        self.p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.p.setPen(QPen(colour, 1.5))
        self.p.setBrush(Qt.BrushStyle.NoBrush)
        self.p.drawRoundedRect(QRectF(x, y, size, size), 2, 2)
        self.p.setPen(QPen(colour, 2.0))
        s = size
        if ok is True:
            self.p.drawPolyline(
                [
                    QPointF(x + 0.22 * s, y + 0.55 * s),
                    QPointF(x + 0.42 * s, y + 0.75 * s),
                    QPointF(x + 0.8 * s, y + 0.27 * s),
                ]
            )
        elif ok is False:
            self.p.drawLine(
                QPointF(x + 0.25 * s, y + 0.25 * s), QPointF(x + 0.75 * s, y + 0.75 * s)
            )
            self.p.drawLine(
                QPointF(x + 0.75 * s, y + 0.25 * s), QPointF(x + 0.25 * s, y + 0.75 * s)
            )
        else:
            self.p.drawLine(QPointF(x + 0.25 * s, y + 0.5 * s), QPointF(x + 0.75 * s, y + 0.5 * s))

    def legend(self, spec: hm.LayerSpec, note: str | None = None) -> None:
        """Band swatches (the colour the map shows, then the hatch for failing bands) and the
        two keys the map needs: unpainted areas and the rings."""
        labels = hm.band_labels(spec)
        sw_w = self.cw / (hm.N_BANDS + 0.5)
        self.ensure(40)
        top = self.y
        for i, label in enumerate(labels):
            box = QRectF(self.left + i * sw_w, top, sw_w - 6, 11)
            r, g, b = hm.band_rgb(i, False)
            self.p.fillRect(box, QColor(r, g, b))
            if hm.band_failing(spec, i):
                self._hatch(box)
            self.p.setPen(QPen(MUTED, 0.5))
            self.p.setBrush(Qt.BrushStyle.NoBrush)
            self.p.drawRect(box)
            self.draw(box.left(), top + 13, sw_w - 4, label, 7.5)
        self.y = top + 26
        if note is not None:  # a legend that is not about measured points (a prediction)
            self.para(f"Hatched: below {spec.level_dbm} dBm. " + note, 7.5, color=MUTED)
            return
        note = "Numbers are measured points. A white area has no measurement within the radius."
        if hm.LAYERS[spec.kind].signal:
            note = f"Hatched: below {spec.level_dbm} dBm. " + note
        self.para(note + " " + hm.cell_rule(spec) + "; cells are not blended.", 7.5, color=MUTED)

    def _hatch_h(self, box: QRectF) -> None:
        self.p.save()
        self.p.setClipRect(box)
        self.p.setPen(QPen(INK, 0.8))
        y = box.top() + 1
        while y < box.bottom():
            self.p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
            y += 2.5
        self.p.restore()

    def diff_legend(self, cmp: sc.Comparison) -> None:
        """The five difference classes (colour, and horizontal lines for 'got worse') and the
        keys for the other things the difference map shows."""
        heads = ("much worse", "worse", "unchanged", "better", "much better")
        ranges = (
            f"below -{sc.MUCH_DB:g} dB",
            f"-{sc.MUCH_DB:g} to -{sc.NOISE_BAND_DB:g} dB",
            f"within {sc.NOISE_BAND_DB:g} dB",
            f"+{sc.NOISE_BAND_DB:g} to +{sc.MUCH_DB:g} dB",
            f"above +{sc.MUCH_DB:g} dB",
        )
        sw_w = self.cw / (sc.N_CLASSES + 0.5)
        self.ensure(52)
        top = self.y
        for i in range(sc.N_CLASSES):
            box = QRectF(self.left + i * sw_w, top, sw_w - 6, 11)
            r, g, b = sc.diff_rgb(i, False)
            self.p.fillRect(box, QColor(r, g, b))
            if i in (sc.C_MUCH_WORSE, sc.C_WORSE):
                self._hatch_h(box)
            self.p.setPen(QPen(MUTED, 0.5))
            self.p.setBrush(Qt.BrushStyle.NoBrush)
            self.p.drawRect(box)
            self.draw(box.left(), top + 13, sw_w - 4, heads[i], 7.5)
            self.draw(box.left(), top + 22, sw_w - 4, ranges[i], 7.5, color=MUTED)
        self.y = top + 34
        radius = _length(cmp.after, cmp.radius_m)
        self.para(
            "Grey vertical stripes: measured in one walk only, so not comparable. White: not "
            f"within {radius} of a measured point in both walks, so nothing is claimed. Circles "
            "are the after walk's points, squares the before walk's. A cell holding several "
            "points shows the worse of its changes.",
            7.5,
            color=MUTED,
        )

    def _hatch(self, box: QRectF) -> None:
        self.p.save()
        self.p.setClipRect(box)
        self.p.setPen(QPen(INK, 0.8))
        step = 4.0
        x = box.left() - box.height()
        while x < box.right():
            self.p.drawLine(QPointF(x, box.bottom()), QPointF(x + box.height(), box.top()))
            x += step
        self.p.restore()

    def picture(self, image: QImage, max_h: float, survey: sm.Survey) -> None:
        """The map, with a scale bar under it (not on it: it could hide a measured point)."""
        aspect = image.width() / image.height()
        w = min(self.cw, max_h * aspect)
        h = w / aspect
        self.ensure(h + 40)
        self.p.drawImage(QRectF(self.left, self.y, w, h), image)
        self.p.setPen(QPen(RULE, 0.5))
        self.p.setBrush(Qt.BrushStyle.NoBrush)
        self.p.drawRect(QRectF(self.left, self.y, w, h))
        self.y += h + 6
        ppm = survey.scale.px_per_m
        if ppm:
            per_unit = (w / (survey.plan.width / ppm)) * (
                sm.M_PER_FT if survey.scale.unit == sm.UNIT_FT else 1.0
            )
            length = nice_length(90 / per_unit)
            bar = length * per_unit
            self.p.setPen(QPen(INK, 1.2))
            y = self.y + 4
            self.p.drawLine(QPointF(self.left, y), QPointF(self.left + bar, y))
            self.p.drawLine(QPointF(self.left, y - 3), QPointF(self.left, y + 3))
            self.p.drawLine(QPointF(self.left + bar, y - 3), QPointF(self.left + bar, y + 3))
            self.draw(self.left + bar + 6, y - 5, 80, f"{length:g} {survey.scale.unit}", 8)
            self.y += 12


# ----------------------------------------------------------------------------- sections
def _length(s: sm.Survey, metres: float) -> str:
    return s.scale.format_length(metres)


def _area(s: sm.Survey, m2: float) -> str:
    if s.scale.unit == sm.UNIT_FT:
        return f"{m2 / sm.M_PER_FT**2:,.0f} sq ft"
    return f"{m2:,.0f} sq m"


def _section_title(d: _Doc, a: an.Analysis, o: ReportOptions, now: float) -> None:
    s = a.snapshot
    d.para("Wi-Fi survey report", 24, True)
    d.para(f"Requirement: {a.requirement.profile}", 12)
    times = [p.time for p in s.points]
    walked = (
        "no points measured"
        if not times
        else _iso_time(min(times))
        if min(times) == max(times)
        else f"{_iso_time(min(times))} to {_iso_time(max(times))}"
    )
    d.para(f"Report date: {_iso_date(now)} (UTC).   Survey walked: {walked}.", 9, color=MUTED)
    d.para(MASK_NOTE if o.mask else PRIVACY_NOTE, 8.5, color=MUTED)


def _section_results(d: _Doc, a: an.Analysis) -> None:
    s = a.snapshot
    d.heading("Result")
    if not a.checks:
        d.badge(None, d.left, d.y, 16)
        d.para(f"Not judged. {a.note}", 11, True, indent=24)
        return
    d.badge(a.passed, d.left, d.y, 16)
    headline = {
        True: "PASS: every measured area meets the requirement",
        False: "FAIL: part of the measured area does not meet the requirement",
        None: "NOT FULLY JUDGED: nothing that could be judged failed, but part could not be judged",
    }[a.passed]
    d.para(headline, 11, True, indent=24)
    if a.passed is None and a.note:
        d.para(a.note, 9, indent=24)
    rows = []
    for c in a.checks:
        share = "-" if c.share_pct is None else f"{c.share_pct:.1f} %"
        rows.append(
            [
                c.title,
                c.rule,
                f"{share} of {_area(s, c.measured_m2 or 0)}",
                c.worst,
                c.verdict,
            ]
        )
    d.table(
        [
            ("Requirement", 2.0),
            ("Rule", 5.0),
            ("Measured area that meets it", 3.2),
            ("Worst measured", 2.6),
            ("Result", 1.4),
        ],
        rows,
        8.5,
    )
    total = max((c.measured_m2 or 0.0) for c in a.checks)
    d.para(
        f"Measured area: the part of the plan within {_length(s, s.radius_m)} of a measured "
        f"point, {_area(s, total)} in all. Areas farther from every point are not judged. "
        "A map cell that holds measured points shows the worst of them, so the share is "
        "never better than the measurements, and it is rounded down and never shown as "
        "100 % while any measured area fails.",
        8,
        color=MUTED,
    )


def _section_settings(d: _Doc, a: an.Analysis) -> None:
    s, r = a.snapshot, a.requirement
    d.heading("Survey settings")
    ppm = s.scale.px_per_m
    plan = (
        f"{_length(s, s.plan.width / ppm)} by {_length(s, s.plan.height / ppm)}"
        if ppm
        else "scale not set"
    )
    rows = [
        ["Requirement profile", r.profile],
        ["Primary signal (strongest AP)", f"{r.primary_dbm} dBm or stronger"],
        ["Second AP", f"{r.second_dbm} dBm or stronger"],
        [
            "Co-channel",
            f"at most {r.cochannel_max} APs (strongest included) at {r.cochannel_dbm} dBm "
            "or stronger",
        ],
        ["Measured points", str(len(s.points))],
        ["Floor plan", f"{s.plan.width} by {s.plan.height} pixels, {plan}"],
        ["Radius around a point", _length(s, s.radius_m)],
        ["Named APs from a names file", str(len(s.ap_names))],
    ]
    d.table([("Setting", 3.0), ("Value", 7.0)], rows, 8.5)
    d.para(
        "The thresholds of the Voice and video, General data and Handheld scanners profiles "
        "are this project's choices, not a standard.",
        8,
        color=MUTED,
    )


def _section_findings(d: _Doc, a: an.Analysis) -> None:
    d.ensure(90)  # the heading stays with its first finding
    d.heading("Findings")
    if not a.findings:
        text = (
            "No findings in the measured area for the checks above."
            if a.checks
            else "No findings. Nothing could be judged (see the result)."
        )
        d.para(text, 9)
        return
    for n, f in enumerate(a.findings, start=1):
        d.ensure(70)
        d.para(f"{n}. {f.title}", 10, True)
        d.para(f.detail, 9, indent=12)
        d.para(f"Where: {f.where}", 9, indent=12)
        d.para(f"Next step: {f.next_step}", 9, indent=12)
        d.gap(4)


MAP_TITLES = {
    an.KIND_PRIMARY: ("Strongest AP", "The strongest AP at each place, in dBm."),
    an.KIND_SECOND: (
        "Second-strongest AP",
        "The second-strongest AP (another radio, not another network name) at each place, "
        "in dBm. A place where none was heard counts as -100 dBm.",
    ),
    an.KIND_COCHANNEL: (
        "Co-channel overlap",
        "How many OTHER APs share the strongest AP's channel at each place, at the "
        "co-channel level. The requirement counts the strongest too, so it allows one "
        "fewer than its maximum here.",
    ),
}


def _section_maps(d: _Doc, a: an.Analysis, plan_image: QImage | None) -> None:
    s = a.snapshot
    if not a.checks:
        return
    cover = coverage_mask(s)
    for kind in (an.KIND_PRIMARY, an.KIND_SECOND, an.KIND_COCHANNEL):
        grid, spec = a.grids[kind], a.specs[kind]
        title, text = MAP_TITLES[kind]
        aspect = s.plan.width / s.plan.height
        d.ensure(min(d.cw, MAP_MAX_HEIGHT * aspect) / aspect + 135)
        d.heading(f"Map: {title}")
        if kind == an.KIND_COCHANNEL and any(c.unjudged_points for c in a.checks):
            text += (
                " Points whose strongest AP has no known channel are not judged and not "
                "painted; their rings show 0 only because nothing could be counted."
            )
        d.para(text, 8.5, color=MUTED)
        px = round(min(d.cw, 600) * MAP_PIXELS_PER_POINT)
        image = render_map_image(s, plan_image, grid, spec, a.values[kind], px, cover)
        d.picture(image, MAP_MAX_HEIGHT, s)
        d.legend(spec)


def _walked(s: sm.Survey) -> str:
    times = [p.time for p in s.points]
    if not times:
        return "no points measured"
    if min(times) == max(times):
        return _iso_time(min(times))
    return f"{_iso_time(min(times))} to {_iso_time(max(times))}"


def _section_comparison(
    d: _Doc, a: an.Analysis, cmp: sc.Comparison, plan_image: QImage | None
) -> None:
    """The comparison with another walk. It holds no name from either survey (no SSID, BSSID,
    AP name or file name), so masking has nothing to hide here."""
    s = cmp.after
    d.heading("Comparison with another walk")
    d.para(
        f"Before: {len(cmp.before.points)} points, walked {_walked(cmp.before)}. "
        f"After: {len(cmp.after.points)} points, walked {_walked(cmp.after)}. Judged against "
        f"the requirement of the survey this report is about ({cmp.requirement.profile}). "
        f"Compared only where both walks have a measurement within {_length(s, cmp.radius_m)} "
        "(the smaller of their two radii).",
        9,
    )
    if cmp.note:
        d.para(cmp.note, 8.5, color=MUTED)
    rows = []
    for row in cmp.shares:
        if row.before_pct is None or row.after_pct is None or row.change_pp is None:
            rows.append([row.title, row.rule, "-", "-", "-", row.verdict])
            continue
        rows.append(
            [
                row.title,
                row.rule,
                f"{row.before_pct:.1f} % of {_area(s, row.common_m2 or 0)}",
                f"{row.after_pct:.1f} %",
                f"{row.change_pp:+.1f} points",
                row.verdict,
            ]
        )
    d.table(
        [
            ("Requirement", 2.5),
            ("Rule", 4.2),
            ("Before: share of the common area", 3.0),
            ("After", 1.6),
            ("Change", 1.8),
            ("Result", 2.2),
        ],
        rows,
        8.5,
    )
    d.para(
        "The common area is what both walks measured. Shares are rounded down and the change "
        "is never better than the rounded shares show. A change is called improved or worse "
        f"only if it still holds with the two walks judged {sc.NOISE_BAND_DB:g} dB apart in "
        "the unfavourable direction; otherwise it is 'no supported change'. The co-channel "
        "count has no dB margin, so its change is shown but not rated. " + sc.RULE_TEXT,
        8,
        color=MUTED,
    )
    ppm = s.scale.px_per_m or 1.0
    for kind in sc.DIFF_KINDS:
        dg = cmp.diffs[kind]
        aspect = s.plan.width / s.plan.height
        d.ensure(min(d.cw, MAP_MAX_HEIGHT * aspect) / aspect + 150)
        d.heading(f"Difference map: {sc.DIFF_TITLES[kind]}")
        d.para(
            "After minus before, in dB. Positive is better. Only where both walks measured.",
            8.5,
            color=MUTED,
        )
        px = round(min(d.cw, 600) * MAP_PIXELS_PER_POINT)
        marks = list(a.positions) if kind == hm.STRONGEST else None
        d.picture(render_diff_image(cmp, kind, plan_image, px, marks), MAP_MAX_HEIGHT, s)
        d.diff_legend(cmp)
        areas = sc.class_areas(dg, s.plan, ppm)
        better = sum(areas.get(c, 0.0) for c in (sc.C_BETTER, sc.C_MUCH_BETTER))
        worse = sum(areas.get(c, 0.0) for c in (sc.C_WORSE, sc.C_MUCH_WORSE))
        same, other = areas.get(sc.C_SAME, 0.0), areas.get(sc.C_NOT_COMPARABLE, 0.0)
        d.para(
            f"Area: better {_area(s, math.floor(better))} (rounded down), worse "
            f"{_area(s, math.ceil(worse))} (rounded up), unchanged {_area(s, same)}; not "
            f"comparable {_area(s, other)}.",
            8.5,
        )


def _section_positions(d: _Doc, a: an.Analysis, plan_image: QImage | None, mask: Masker) -> None:
    s = a.snapshot
    d.heading("Estimated access point positions")
    d.para(
        "Where each AP probably is, from where it was heard strongest (a weighted centre of "
        "its strongest readings). These are ESTIMATES, not measurements of where an AP is: "
        "one is placed within the walked area even if the AP is outside it. A low-confidence "
        'estimate is drawn dashed, labelled "(low)", and says why. A position placed by hand '
        '(solid diamond, labelled "(hand)") is the surveyor\'s word. Every other AP label is '
        "an estimate.",
        8.5,
        color=MUTED,
    )
    aspect = s.plan.width / s.plan.height
    d.ensure(min(d.cw, MAP_MAX_HEIGHT * aspect) / aspect + 60)
    px = round(min(d.cw, 600) * MAP_PIXELS_PER_POINT)
    d.picture(render_ap_image(s, plan_image, list(a.positions), px), MAP_MAX_HEIGHT, s)
    names = {e.number: e for e in a.inventory}
    ppm = s.scale.px_per_m
    rows = []
    for pos in a.positions:
        e = names[pos.number]
        where = (
            f"{_length(s, pos.x / ppm)}, {_length(s, pos.y / ppm)}"
            if ppm
            else f"{pos.x:.0f}, {pos.y:.0f} px"
        )
        rows.append(
            [
                str(pos.number),
                mask.name(e.name) if e.name else "-",
                where,
                sa.basis_text(pos),
            ]
        )
    d.table(
        [("AP", 1.0), ("Name", 2.4), ("From the plan's top left", 3.2), ("How it is known", 7.0)],
        rows,
        8,
    )
    d.para(
        "AP numbers are those of the access point inventory. Positions are measured from the "
        "plan's top left corner.",
        8,
        color=MUTED,
    )


def _compare_section(
    d: _Doc, a: an.Analysis, cmp: sc.Comparison | None, plan_image: QImage | None
) -> None:
    if cmp is not None and a.checks:
        _section_comparison(d, a, cmp, plan_image)


def _positions_section(d: _Doc, a: an.Analysis, plan_image: QImage | None, mask: Masker) -> None:
    if a.positions:
        _section_positions(d, a, plan_image, mask)


def _section_prediction(
    d: _Doc, a: an.Analysis, result: PredictResult | None, plan_image: QImage | None, mask: Masker
) -> None:
    """The planning prediction. It is a PREDICTION and says so in its heading, its text and
    on every picture; it is kept apart from the measured results above and takes no part in
    their verdicts. Virtual AP names are the user's own; masking replaces them by numbers, and
    no BSSID is printed (a matched radio is named by its inventory number)."""
    if result is None:
        return
    inp, points = result.token[0], result.token[1]
    s = a.snapshot
    if points != tuple(s.points):
        raise ReportError("The prediction does not match the survey. Save the report again.")
    ps = sm.Survey(
        s.plan,
        s.scale,
        list(s.points),
        s.level_dbm,
        s.radius_m,
        walls=list(inp.walls),
        virtual_aps=list(inp.aps),
        wall_losses=dict(inp.losses),
        exponent_n=inp.exponent_n,
    )
    d.heading("Predicted coverage (planning)")
    d.para(pr.BANNER.upper() + ".", 11, bold=True)
    d.para(
        "Everything in this section comes from a planning model and the walls and virtual APs "
        "that were drawn, not from the walk. It takes no part in the pass or fail results "
        "above. " + pr.LIMITS_TEXT,
        8.5,
    )
    d.para(pr.MODEL_TEXT, 8.5, color=MUTED)
    d.para(f"Distance exponent used: N = {inp.exponent_n:g}. " + pr.EXPONENT_NOTE, 8.5, color=MUTED)
    names = {b: e for e in a.inventory for b in e.bssids}
    ppm = s.scale.px_per_m or 1.0
    rows = []
    for i, ap in enumerate(inp.aps, start=1):
        radio = "-"
        if ap.match_bssid is not None:
            e = names.get(ap.match_bssid)
            radio = f"AP {e.number}" if e is not None else "not in the inventory"
        rows.append(
            [
                str(i),
                f"masked ({i})" if mask.on else ap.name,
                ap.band,
                f"{ap.eirp_dbm:g} dBm",
                f"{_length(s, ap.x / ppm)}, {_length(s, ap.y / ppm)}",
                radio,
            ]
        )
    d.heading("Virtual APs", 11)
    d.table(
        [("#", 0.8), ("Name", 3.0), ("Band", 1.4), ("EIRP", 1.4), ("From top left", 3.4),
         ("Matched to", 2.2)],
        rows,
        8,
    )  # fmt: skip
    groups: dict[tuple[str, float], int] = {}
    for w, db in zip(inp.walls, inp.wall_dbs, strict=True):
        groups[(w.material, db)] = groups.get((w.material, db), 0) + 1
    d.heading("Walls", 11)
    if groups:
        d.table(
            [("Material", 3.0), ("Loss (planning estimate)", 3.0), ("Walls", 1.4)],
            [[m, f"{db:g} dB", str(n)] for (m, db), n in sorted(groups.items())],
            8,
        )
    else:
        d.para("No walls were drawn, so nothing but distance lowers the prediction.", 8.5)
    d.para(sm.WALL_LOSS_NOTE, 8, color=MUTED)
    for kind in (pr.PREDICT_STRONGEST, pr.PREDICT_SECOND):
        aspect = s.plan.width / s.plan.height
        d.ensure(min(d.cw, MAP_MAX_HEIGHT * aspect) / aspect + 135)
        d.heading(f"Map: {pr.PREDICT_TITLES[kind]} ({pr.BANNER})", 11)
        px = round(min(d.cw, 600) * MAP_PIXELS_PER_POINT)
        image = render_prediction_image(
            ps, plan_image, result.prediction, kind, px, result.walk, numbers_only=mask.on
        )
        d.picture(image, MAP_MAX_HEIGHT, s)
        cell = result.prediction.cell_px / ppm
        d.legend(
            hm.LayerSpec(hm.STRONGEST, level_dbm=s.level_dbm),
            f"PREDICTION, not a measurement. Each cell is {_length(s, cell)} and shows the "
            "model's value at its centre. Walls are lines with their loss written beside "
            "them; squares are virtual APs. Where a virtual AP is matched to a measured radio "
            "each measured point is a mark for its largest error (predicted minus measured), "
            "keyed under the picture: a triangle up when the prediction is too high, down when "
            "too low, hollow for 3 to 5 dB and filled for 6 dB or more; a grey circle within "
            "2 dB. A number is printed only where it plainly belongs to one mark; the table "
            "below lists every error.",
        )
    _prediction_error_table(d, result, mask, inp, s)


def _prediction_error_table(
    d: _Doc, result: PredictResult, mask: Masker, inp: pr.PlanInput, s: sm.Survey
) -> None:
    walk = result.walk
    d.heading("Prediction against the measured walk", 11)
    d.para(pr.summary_text(walk), 8.5)
    if walk.summary is None:
        return
    rows = []
    for i, sm_ in walk.per_ap:
        ap = inp.aps[i]
        rows.append(
            [
                f"masked ({i + 1})" if mask.on else ap.name,
                str(sm_.n),
                f"{sm_.bias_db:+.1f} dB",
                f"{sm_.mae_db:.1f} dB",
                f"{sm_.rmse_db:.1f} dB",
                f"{sm_.worst_under_db:+.1f} to {sm_.worst_over_db:+.1f} dB",
            ]
        )
    d.table(
        [("Virtual AP", 3.0), ("Points", 1.2), ("Mean", 1.6), ("Typical", 1.6), ("RMS", 1.6),
         ("Range", 3.0)],
        rows,
        8,
    )  # fmt: skip
    d.para(
        f"All {len(walk.entries)} errors are listed, one row per measured point and matched "
        "virtual AP, with the point's place on the plan (the maps above mark each point by "
        "its largest error).",
        8,
        color=MUTED,
    )
    points = result.token[1]
    ppm = s.scale.px_per_m or 1.0
    d.table(
        [("Point", 1.0), ("From top left", 2.6), ("Virtual AP", 2.6), ("Measured", 1.6),
         ("Predicted", 1.6), ("Error", 1.4)],
        [
            [
                str(e.point + 1),
                f"{_length(s, points[e.point].x / ppm)}, {_length(s, points[e.point].y / ppm)}",
                f"masked ({e.ap + 1})" if mask.on else inp.aps[e.ap].name,
                f"{e.measured_dbm} dBm",
                f"{e.predicted_dbm:.0f} dBm",
                f"{e.error_db:+.1f} dB",
            ]
            for e in sorted(walk.entries, key=lambda e: (e.point, e.ap))
        ],
        8,
    )  # fmt: skip


def _prediction_section(
    d: _Doc, a: an.Analysis, result: PredictResult | None, plan_image: QImage | None, mask: Masker
) -> None:
    if a.checks:
        _section_prediction(d, a, result, plan_image, mask)


def _section_inventory(d: _Doc, a: an.Analysis, mask: Masker) -> None:
    d.heading("Access point inventory")
    if not a.inventory:
        d.para("No access point was heard.", 9)
        return
    rows = []
    for e in a.inventory:
        extra = f" (+{len(e.bssids) - 1})" if len(e.bssids) > 1 else ""
        shown = [mask.ssid(x) for x in e.ssids[:MAX_SSIDS_PER_CELL]]
        if len(e.ssids) > MAX_SSIDS_PER_CELL:
            shown.append(f"and {len(e.ssids) - MAX_SSIDS_PER_CELL} more (see the inventory CSV)")
        rows.append(
            [
                str(e.number),
                mask.name(e.name) if e.name else "-",
                mask.bssid(e.bssids[0]) + extra,
                ", ".join(shown),
                e.band,
                "?" if e.channel is None else str(e.channel),
                f"{e.strongest_dbm} (pt {e.strongest_point})",
                str(e.points_heard),
            ]
        )
    d.table(
        [
            ("AP", 1.0),
            ("Name", 2.4),
            ("Address (BSSID)", 3.4),
            ("Network names (SSIDs)", 3.4),
            ("Band", 1.4),
            ("Ch", 1.0),
            ("Strongest dBm", 2.2),
            ("Points heard", 1.4),
        ],
        rows,
        7.5,
    )
    d.para(
        "One row per radio: the AP grouping assumption below applies. '(+n)' means n more "
        "BSSIDs on the same radio. Points heard: how many measured points heard it.",
        8,
        color=MUTED,
    )


def _section_active(d: _Doc, a: an.Analysis, mask: Masker) -> None:
    """The active measurements: separate from the requirement results. Network names and
    addresses go through the masker, so masking covers them. Nothing here can name the
    latency test's server: the survey never holds it."""
    if a.active is None or not a.active.has_data:
        return
    names = a.snapshot.ap_names

    def where(bssid: str) -> str:
        name = names.get(bssid)
        shown = mask.bssid(bssid)
        return f"{mask.name(name)} ({shown})" if name else shown

    d.ensure(120)  # the heading stays with its first lines
    d.heading("Active measurements (separate from the requirement results)")
    notes = (survey_active.SEPARATE_NOTE, survey_active.LIMITS_NOTE)
    for line in survey_active.describe(a.active, mask.ssid, where):
        if not line:
            d.gap(4)
        elif line in notes:
            d.para(line, 8.5, color=MUTED)
        elif line.startswith(" "):
            d.para(line.strip(), 9, indent=12)
        else:  # a sub-heading: Connection, Latency, Stayed on a weaker AP
            d.ensure(40)
            d.para(line, 10, True)


def _section_limits(d: _Doc) -> None:
    d.ensure(160)  # the heading and the first items stay together
    d.heading("Limits of this report")
    for text in LIMITS:
        d.para("-  " + text, 8.5, indent=6)


# ------------------------------------------------------------------------------ writing
def _render(
    target: str,
    a: an.Analysis,
    o: ReportOptions,
    capture: list[str] | None,
    progress: Callable[[str], None] | None,
    comparison: sc.Comparison | None = None,
    prediction: PredictResult | None = None,
) -> int:
    s = a.snapshot
    now = o.now if o.now is not None else datetime.now(UTC).timestamp()
    writer = QPdfWriter(target)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(0, 0, 0, 0))
    writer.setResolution(72)  # one unit is one point
    writer.setTitle("Wi-Fi survey report")
    writer.setCreator(f"Wi-Fi Analyzer {__version__}")
    plan_image = QImage.fromData(s.plan.png, "PNG") if s.plan.png else None
    if plan_image is not None and plan_image.isNull():
        plan_image = None
    ssids = [x for e in a.inventory for x in e.ssids]
    if a.active is not None:  # a connected network may not be in the inventory: mask it too
        ssids += list(a.active.ssids)
    mask = Masker(o.mask, ssids, [*(e.name for e in a.inventory), *s.ap_names.values()])
    p = QPainter()
    if not p.begin(writer):
        raise ReportError("Could not start writing the PDF.")
    try:
        d = _Doc(writer, p, capture, f"Wi-Fi Analyzer {__version__}")
        for step, fn in (
            ("title", lambda: _section_title(d, a, o, now)),
            ("results", lambda: _section_results(d, a)),
            ("comparison", lambda: _compare_section(d, a, comparison, plan_image)),
            ("prediction", lambda: _prediction_section(d, a, prediction, plan_image, mask)),
            ("settings", lambda: _section_settings(d, a)),
            ("findings", lambda: _section_findings(d, a)),
            ("active", lambda: _section_active(d, a, mask)),
            ("maps", lambda: _section_maps(d, a, plan_image)),
            ("positions", lambda: _positions_section(d, a, plan_image, mask)),
            ("inventory", lambda: _section_inventory(d, a, mask)),
            ("limits", lambda: _section_limits(d)),
        ):
            if progress is not None:
                progress(step)
            fn()
        pages = d.finish()
    finally:
        p.end()
    return pages


def write_pdf(
    path: Path | str,
    a: an.Analysis,
    options: ReportOptions | None = None,
    capture: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
    comparison: sc.Comparison | None = None,
    prediction: PredictResult | None = None,
) -> int:
    """Write the report and return its page count. Raises ReportError. Needs a Qt application
    object (the program has one). `capture`, if given, receives every string that was drawn.
    `comparison`, if given, adds the comparison section; it must be for the survey the
    analysis is of (the caller checks that). `prediction`, if given, adds the planning section,
    clearly marked as a prediction; it must have been calculated from this survey's points."""
    if QGuiApplication.instance() is None:
        raise ReportError("The report needs the Qt application to be running.")
    target = Path(path)
    options = options or ReportOptions()
    tmp: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
        os.close(fd)
        tmp = Path(tmp_name)
        pages = _render(str(tmp), a, options, capture, progress, comparison, prediction)
        with tmp.open("rb") as fh:
            head = fh.read(5)
        if head != b"%PDF-":
            raise ReportError("The PDF could not be written.")
        os.replace(tmp, target)
        tmp = None
        return pages
    except OSError as exc:
        raise ReportError(f"Could not save the report: {exc.strerror or exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
