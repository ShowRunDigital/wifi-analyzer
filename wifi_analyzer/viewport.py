"""Pan and zoom between floor-plan pixels and screen pixels. Pure Python."""

from __future__ import annotations


class Viewport:
    """screen = plan * zoom + offset. Positions are always kept in plan pixels."""

    MIN_ZOOM = 0.02
    MAX_ZOOM = 40.0

    def __init__(self) -> None:
        self.zoom = 1.0
        self.ox = 0.0
        self.oy = 0.0

    def fit(self, plan_w: float, plan_h: float, view_w: float, view_h: float, margin: float = 8):
        """Show the whole plan, centred."""
        avail_w, avail_h = max(view_w - 2 * margin, 1.0), max(view_h - 2 * margin, 1.0)
        self.zoom = min(max(min(avail_w / plan_w, avail_h / plan_h), self.MIN_ZOOM), self.MAX_ZOOM)
        self.ox = (view_w - plan_w * self.zoom) / 2
        self.oy = (view_h - plan_h * self.zoom) / 2

    def to_screen(self, x: float, y: float) -> tuple[float, float]:
        return x * self.zoom + self.ox, y * self.zoom + self.oy

    def to_plan(self, sx: float, sy: float) -> tuple[float, float]:
        return (sx - self.ox) / self.zoom, (sy - self.oy) / self.zoom

    def zoom_at(self, sx: float, sy: float, factor: float) -> None:
        """Zoom about a screen point so the plan point under it stays under it."""
        px, py = self.to_plan(sx, sy)
        self.zoom = min(max(self.zoom * factor, self.MIN_ZOOM), self.MAX_ZOOM)
        self.ox = sx - px * self.zoom
        self.oy = sy - py * self.zoom

    def pan(self, dx: float, dy: float) -> None:
        self.ox += dx
        self.oy += dy
