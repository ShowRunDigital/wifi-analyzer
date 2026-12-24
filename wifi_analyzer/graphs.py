"""Custom-painted graphs. Geometry comes from chart.py; colors come from the palette."""

from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import chart, parse, theme
from .monitor import ConnectionSample

GRAPH_WINDOW_S = 300.0
Y_TICKS = (-30, -50, -70, -90)
LEFT, RIGHT, TOP, BOTTOM = 56, 16, 16, 48  # plot margins in px, room for axis labels


class _Graph(QWidget):
    """Base: caches palette colors, refreshes them and repaints on a palette change."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._colors = theme.colors(self.palette())
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.PaletteChange:
            self._colors = theme.colors(self.palette())
            self.update()
        super().changeEvent(event)

    # helpers -------------------------------------------------------------
    def _plot_rect(self) -> QRectF:
        return QRectF(LEFT, TOP, self.width() - LEFT - RIGHT, self.height() - TOP - BOTTOM)

    def _small_font(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() * 0.9))
        return f

    def _y_of(self, rect: QRectF, dbm: float) -> float:
        frac = (dbm - chart.RSSI_MIN) / (chart.RSSI_MAX - chart.RSSI_MIN)
        return rect.bottom() - frac * rect.height()

    def _draw_y_axis(self, p: QPainter, rect: QRectF) -> None:
        c = self._colors
        p.setFont(self._small_font())
        for dbm in Y_TICKS:
            y = self._y_of(rect, dbm)
            p.setPen(QPen(c.grid, 1))
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            p.setPen(c.muted)
            p.drawText(
                QRectF(0, y - 10, LEFT - 8, 20),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                str(dbm),
            )
        p.save()
        p.translate(14, rect.center().y())
        p.rotate(-90)
        p.setPen(c.muted)
        p.drawText(QRectF(-80, -10, 160, 20), int(Qt.AlignmentFlag.AlignCenter), "Signal (dBm)")
        p.restore()
        p.setPen(QPen(c.axis, 1))
        p.drawLine(rect.bottomLeft(), rect.bottomRight())

    def _message(self, p: QPainter, rect: QRectF, text: str) -> None:
        p.setFont(self.font())
        p.setPen(self._colors.muted)
        p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)

    def _begin(self) -> QPainter:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), self._colors.surface)
        return p


class ChannelGraph(_Graph):
    """Signal strength against frequency for one band, one trapezoid per access point."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.records: list[parse.BssRecord] = []
        self.band = parse.BAND_24
        self.setMinimumSize(360, 220)
        self._shapes: list[tuple[QPolygonF, chart.Shape]] = []
        self._colors_by_ssid: dict[str, int] = {}

    def set_records(self, records: list[parse.BssRecord]) -> None:
        self.records = list(records)
        # Forget names that are no longer around, so the map cannot grow without bound.
        # Names still in the list keep their colour.
        seen = {r.ssid for r in self.records}
        self._colors_by_ssid = {k: v for k, v in self._colors_by_ssid.items() if k in seen}
        self.update()

    def set_band(self, band: str) -> None:
        self.band = band
        self.update()

    def _series_color(self, ssid: str) -> QColor:
        # One color per network name: the first free slot. With more than eight visible
        # names the colors repeat; every shape is also labelled, so identity is not color-only.
        n = len(self._colors.series)
        if ssid not in self._colors_by_ssid:
            used = set(self._colors_by_ssid.values())
            free = [i for i in range(n) if i not in used]
            self._colors_by_ssid[ssid] = free[0] if free else len(self._colors_by_ssid) % n
        return self._colors.series[self._colors_by_ssid[ssid]]

    def paintEvent(self, _event: object) -> None:
        p = self._begin()
        c = self._colors
        rect = self._plot_rect()
        self._shapes = []
        if rect.width() < 100 or rect.height() < 80:
            p.end()
            return
        lo, hi = chart.band_range(self.band)
        self._draw_y_axis(p, rect)
        p.setFont(self._small_font())
        for mhz, label in chart.axis_ticks(self.band):
            x = rect.left() + (mhz - lo) / (hi - lo) * rect.width()
            p.setPen(QPen(c.axis, 1))
            p.drawLine(QPointF(x, rect.bottom()), QPointF(x, rect.bottom() + 4))
            p.setPen(c.muted)
            p.drawText(
                QRectF(x - 16, rect.bottom() + 6, 32, 16),
                int(Qt.AlignmentFlag.AlignCenter),
                label,
            )
        p.setPen(c.muted)
        p.drawText(
            QRectF(rect.left(), rect.bottom() + 26, rect.width(), 18),
            int(Qt.AlignmentFlag.AlignCenter),
            f"Channel ({self.band})",
        )
        shapes = chart.channel_shapes(self.records, self.band, rect.width(), rect.height())
        if not shapes:
            self._message(p, rect, f"No {self.band} networks seen yet")
            p.end()
            return
        placed: list[QRectF] = []
        for s in sorted(shapes, key=lambda s: s.rssi_dbm):  # strongest drawn last, on top
            pts = [
                QPointF(rect.left() + s.points[i], rect.top() + s.points[i + 1])
                for i in range(0, len(s.points), 2)
            ]
            poly = QPolygonF(pts)
            self._shapes.append((poly, s))
            color = self._series_color(s.label)
            if s.nominal:
                fill = QColor(color)
                fill.setAlpha(28)
                pen = QPen(color, 2, Qt.PenStyle.DashLine)
            else:
                fill = QColor(color)
                fill.setAlpha(70)
                pen = QPen(color, 2)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(fill)
            p.drawPolygon(poly)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setFont(self._small_font())
        fm = p.fontMetrics()
        for poly, s in reversed(self._shapes):  # strongest first claims its label spot
            w = fm.horizontalAdvance(s.label) + 4
            cx = (poly[1].x() + poly[2].x()) / 2
            for lift in range(0, 4):
                r = QRectF(cx - w / 2, poly[1].y() - 18 - lift * 14, w, 16)
                if not any(r.intersects(q) for q in placed) and r.top() > 0:
                    placed.append(r)
                    p.setPen(c.text)
                    p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), s.label)
                    break
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()  # reason: Qt event typing
        hits = [
            s
            for poly, s in reversed(self._shapes)
            if poly.containsPoint(pos, Qt.FillRule.OddEvenFill)
        ]
        if hits:
            s = hits[0]
            width = "width not reported" if s.nominal else "width known"
            QToolTip.showText(
                event.globalPosition().toPoint(),
                theme.tooltip_text(f"{s.label}\n{s.bssid}\n{s.rssi_dbm} dBm ({width})"),
                self,
            )
        else:
            QToolTip.hideText()


class SignalGraph(_Graph):
    """Signal over the last five minutes; the line breaks at disconnects, dashed lines are roams."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.samples: list[ConnectionSample] = []
        self.connected_now: bool | None = None
        self.now: float | None = None  # fixed clock for screenshots; None means time.time()
        self.setMinimumSize(360, 200)

    def set_samples(self, samples: list[ConnectionSample], connected_now: bool | None) -> None:
        self.samples = samples
        self.connected_now = connected_now
        self.update()

    def _clock(self) -> float:
        return self.now if self.now is not None else time.time()

    def paintEvent(self, _event: object) -> None:
        p = self._begin()
        c = self._colors
        rect = self._plot_rect()
        if rect.width() < 100 or rect.height() < 80:
            p.end()
            return
        self._draw_y_axis(p, rect)
        p.setFont(self._small_font())
        minutes = int(GRAPH_WINDOW_S // 60)
        for m in range(minutes + 1):
            x = rect.left() + rect.width() * m / minutes
            p.setPen(QPen(c.axis, 1))
            p.drawLine(QPointF(x, rect.bottom()), QPointF(x, rect.bottom() + 4))
            p.setPen(c.muted)
            p.drawText(
                QRectF(x - 20, rect.bottom() + 6, 40, 16),
                int(Qt.AlignmentFlag.AlignCenter),
                "now" if m == minutes else str(minutes - m),
            )
        p.setPen(c.muted)
        p.drawText(
            QRectF(rect.left(), rect.bottom() + 26, rect.width(), 18),
            int(Qt.AlignmentFlag.AlignCenter),
            "Minutes ago",
        )
        segments, roams = chart.signal_segments(
            self.samples, rect.width(), rect.height(), GRAPH_WINDOW_S, self._clock()
        )
        if not segments:
            self._message(
                p,
                rect,
                "Disconnected" if self.connected_now is False else "Waiting for connection data",
            )
            p.end()
            return
        p.setPen(QPen(c.roam, 1.5, Qt.PenStyle.DashLine))
        for x in roams:
            p.drawLine(
                QPointF(rect.left() + x, rect.top()), QPointF(rect.left() + x, rect.bottom())
            )
        if roams:
            p.setPen(c.roam)
            p.drawText(
                QRectF(rect.right() - 160, rect.top() + 2, 156, 16),
                int(Qt.AlignmentFlag.AlignRight),
                "dashed line = roam",
            )
        line = QPen(c.line, 2)
        line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        line.setCapStyle(Qt.PenCapStyle.RoundCap)
        for seg in segments:
            pts = [QPointF(rect.left() + x, rect.top() + y) for x, y in seg]
            p.setPen(line)
            if len(pts) >= 2:
                p.drawPolyline(QPolygonF(pts))
            else:
                p.setBrush(c.line)
                p.drawEllipse(pts[0], 3, 3)
                p.setBrush(Qt.BrushStyle.NoBrush)
        if self.connected_now is False:
            p.setPen(c.muted)
            p.drawText(
                QRectF(rect.left() + 8, rect.top() + 2, 200, 16),
                int(Qt.AlignmentFlag.AlignLeft),
                "Disconnected now",
            )
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        rect = self._plot_rect()
        pos = event.position()
        if not rect.contains(pos) or not self.samples:
            QToolTip.hideText()
            return
        now = self._clock()
        t = now - GRAPH_WINDOW_S + (pos.x() - rect.left()) / rect.width() * GRAPH_WINDOW_S
        near = min(
            (s for s in self.samples if s.connected and s.rssi_dbm is not None),
            key=lambda s: abs(s.time - t),
            default=None,
        )
        if near is None or abs(near.time - t) > 10:
            QToolTip.hideText()
            return
        QToolTip.showText(
            event.globalPosition().toPoint(),
            theme.tooltip_text(
                f"{near.rssi_dbm} dBm, {now - near.time:.0f} s ago\n{near.bssid or ''}"
            ),
            self,
        )
