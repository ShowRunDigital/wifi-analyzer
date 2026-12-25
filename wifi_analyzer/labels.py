"""Where to put the labels of a map so they do not hide each other or a measured point.
Pure Python, no Qt: rectangles in screen pixels.

The rule is the same for every label: try the same fixed list of places around its marker,
nearest first (right, left, above, below, then the four corners, then the same again one
line farther out), and take the first place that is inside the map and touches no other label
and nothing that must stay visible. When no place is free the one that hides the least wins,
so a label is never dropped (the labels are what an exported picture has to keep).
"""

from __future__ import annotations

from dataclasses import dataclass

EPS = 1e-6  # px squared: smaller areas are rounding, not overlap


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle: left, top, width, height."""

    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    def overlap_area(self, other: Box) -> float:
        """The area they share; boxes that only touch share none."""
        dx = min(self.right, other.right) - max(self.x, other.x)
        dy = min(self.bottom, other.bottom) - max(self.y, other.y)
        return dx * dy if dx > 0 and dy > 0 else 0.0

    def overlaps(self, other: Box) -> bool:
        return self.overlap_area(other) > 0.0

    def inflated(self, d: float) -> Box:
        return Box(self.x - d, self.y - d, self.w + 2 * d, self.h + 2 * d)

    def outside_area(self, bounds: Box) -> float:
        """The part of this box that lies outside `bounds`."""
        out = self.w * self.h - self.overlap_area(bounds)
        return out if out > EPS else 0.0  # a box exactly inside is not "outside" by rounding


@dataclass(frozen=True)
class Item:
    """A label of size (w, h) for a marker centred on (cx, cy) with radius r."""

    cx: float
    cy: float
    r: float
    w: float
    h: float
    # other centres the label may hang from (a long wall: along it), tried after the first
    also: tuple[tuple[float, float], ...] = ()


def candidate_rings(item: Item, gap: float = 3.0) -> list[list[Box]]:
    """The places tried for a label, nearest first, in three rings: every centre in turn at the
    nearest distance, then every centre again one and two lines farther out."""
    rings: list[list[Box]] = []
    for extra in (0.0, item.h + gap, 2 * (item.h + gap)):
        out: list[Box] = []
        for cx, cy in ((item.cx, item.cy), *item.also):
            d = item.r + gap + extra
            k = d * 0.7071
            w, h = item.w, item.h
            out += [
                Box(cx + d, cy - h / 2, w, h),  # right
                Box(cx - d - w, cy - h / 2, w, h),  # left
                Box(cx - w / 2, cy - d - h, w, h),  # above
                Box(cx - w / 2, cy + d, w, h),  # below
                Box(cx + k, cy - k - h, w, h),  # above right
                Box(cx + k, cy + k, w, h),  # below right
                Box(cx - k - w, cy - k - h, w, h),  # above left
                Box(cx - k - w, cy + k, w, h),  # below left
            ]
            # above and below again, slid sideways (the marker stays under the label): in a
            # row of markers closer together than a label is wide this lets labels share a band
            for shift in (-0.5, 0.5, -0.25, 0.25, -0.75, 0.75):
                out.append(Box(cx - w / 2 + shift * w, cy - d - h, w, h))
                out.append(Box(cx - w / 2 + shift * w, cy + d, w, h))
        rings.append(out)
    return rings


def candidates(item: Item, gap: float = 3.0) -> list[Box]:
    """All the places tried for a label, nearest first."""
    return [box for ring in candidate_rings(item, gap) for box in ring]


BUDGET = 20000  # box comparisons one place() call may spend, so a huge survey paints at once


class _Index:
    """Boxes bucketed in a coarse grid, so a candidate is only tested against its neighbours
    (a survey can have thousands of points and AP positions)."""

    CELL = 48.0

    def __init__(self) -> None:
        self._cells: dict[tuple[int, int], list[Box]] = {}
        self._weight: dict[int, float] = {}
        self.tests = 0  # how many boxes have been compared so far

    def _keys(self, b: Box) -> list[tuple[int, int]]:
        c = self.CELL
        x0, x1 = int(b.x // c), int(b.right // c)
        y0, y1 = int(b.y // c), int(b.bottom // c)
        return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]

    def add(self, b: Box, weight: float = 1.0) -> None:
        if weight != 1.0:
            self._weight[id(b)] = weight
        for k in self._keys(b):
            self._cells.setdefault(k, []).append(b)

    def overlap(self, box: Box) -> float:
        """The total area the boxes near `box` share with it."""
        seen: set[int] = set()
        total = 0.0
        for k in self._keys(box):
            for b in self._cells.get(k, ()):
                if id(b) not in seen:
                    seen.add(id(b))
                    self.tests += 1
                    total += box.overlap_area(b) * self._weight.get(id(b), 1.0)
        return total


def place(
    items: list[Item],
    bounds: Box,
    fixed: list[Box],
    gap: float = 3.0,
    drop: bool = False,
    soft: list[tuple[Box, float]] | None = None,
) -> list[Box | None]:
    """One box per item, in the same order. `fixed` is everything that must stay visible
    (markers, measured points, the scale bar); earlier items have the better places. With
    `drop` an item that has no free place gets None (the caller says it some other way)
    instead of the place that hides least. `soft` are boxes a label may cover if it must, each
    with the cost of covering it (per unit area): among the free places the one that covers
    the least of them is taken, so what is covered is what matters least."""
    index = _Index()
    for b in fixed:
        index.add(b)
    sidx = _Index()
    for b, w in soft or ():
        sidx.add(b, w)
    placed: list[Box | None] = []
    for item in items:
        if index.tests > BUDGET:  # a map this crowded has no clear place to find
            placed.append(None if drop else candidates(item, gap)[0])
            continue
        best: Box | None = None
        best_cost = 0.0
        for ring in candidate_rings(item, gap):
            # within the nearest ring that has a free place, the free place that covers the
            # least of the soft boxes (the first one, when none covers anything)
            free_best: Box | None = None
            free_cost = 0.0
            for box in ring:
                cost = box.outside_area(bounds) * 4.0 + index.overlap(box)
                if cost == 0.0:
                    covered = sidx.overlap(box) if soft else 0.0
                    if free_best is None or covered < free_cost:
                        free_best, free_cost = box, covered
                    if covered == 0.0:
                        break
                elif best is None or cost < best_cost:
                    best, best_cost = box, cost
            if free_best is not None:
                best = free_best
                break
        assert best is not None
        if drop and index.overlap(best) + best.outside_area(bounds) > 0.0:  # no free place
            placed.append(None)
            continue
        placed.append(best)
        index.add(best)
    return placed


def overlapping_pairs(boxes: list[Box]) -> list[tuple[int, int]]:
    """Indices of every two boxes that share area (for tests and diagnostics)."""
    return [
        (i, j)
        for i in range(len(boxes))
        for j in range(i + 1, len(boxes))
        if boxes[i].overlaps(boxes[j])
    ]
