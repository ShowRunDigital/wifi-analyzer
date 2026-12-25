"""Where to put the labels of a map so they do not hide each other or a measured point.
Pure Python, no Qt: rectangles in screen pixels.

The rule is the same for every label: try the same fixed list of places around its marker,
nearest first (right, left, above, below, then the four corners, then the same again one
line farther out), and take the first place that is inside the map and touches no other label
and nothing that must stay visible. A label may instead bring its own short list of places
(an error number: only the places where it plainly belongs to its ring, see `owns`). When no
place is free the caller chooses: the place that hides the least, or none.
"""

from __future__ import annotations

import math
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
    # the only places this label may take, nearest first (None: the usual places)
    places: tuple[Box, ...] | None = None


def candidate_rings(item: Item, gap: float = 3.0) -> list[list[Box]]:
    """The places tried for a label, nearest first, in three rings: every centre in turn at the
    nearest distance, then every centre again one and two lines farther out. A label with its
    own places has those only."""
    if item.places is not None:
        return [list(item.places)]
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
        self.tests = 0  # how many boxes have been compared so far

    def _keys(self, b: Box) -> list[tuple[int, int]]:
        c = self.CELL
        x0, x1 = int(b.x // c), int(b.right // c)
        y0, y1 = int(b.y // c), int(b.bottom // c)
        return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]

    def add(self, b: Box) -> None:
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
                    total += box.overlap_area(b)
        return total


class Placer:
    """Places labels one at a time among everything that must stay visible (`fixed`) and the
    labels placed so far; earlier labels have the better places."""

    def __init__(self, bounds: Box, fixed: list[Box]) -> None:
        self.bounds = bounds
        self._index = _Index()
        for b in fixed:
            self._index.add(b)

    def put(self, item: Item, gap: float = 3.0, drop: bool = False) -> Box | None:
        """The first free place of the nearest ring that has one. With none free: None with
        `drop` (the caller says it some other way), else the place that hides least. An item
        whose own list of places is empty gets None either way."""
        rings = candidate_rings(item, gap)
        if not any(rings):
            return None
        if self._index.tests > BUDGET:  # a map this crowded has no clear place to find
            return None if drop else next(r[0] for r in rings if r)
        best: Box | None = None
        best_cost = math.inf
        for ring in rings:
            for box in ring:
                cost = box.outside_area(self.bounds) * 4.0 + self._index.overlap(box)
                if cost < best_cost:
                    best, best_cost = box, cost
                if cost == 0.0:
                    break
            if best_cost == 0.0:
                break
        assert best is not None
        if drop and best_cost > 0.0:  # no free place
            return None
        self._index.add(best)
        return best


def place(
    items: list[Item],
    bounds: Box,
    fixed: list[Box],
    gap: float = 3.0,
    drop: bool = False,
) -> list[Box | None]:
    """One box per item, in the same order (Placer.put for each in turn)."""
    placer = Placer(bounds, fixed)
    return [placer.put(item, gap, drop) for item in items]


# --------------------------------------------------------------- which ring a number is of
OWN_RATIO = 2.0  # every other ring at least this many times as far from the number as its own
OWN_MARGIN = 6.0  # px at mark scale 1: and at least this much farther


def distance(box: Box, x: float, y: float) -> float:
    """From the nearest edge of `box` to a point (0 inside)."""
    dx = max(box.x - x, 0.0, x - box.right)
    dy = max(box.y - y, 0.0, y - box.bottom)
    return math.hypot(dx, dy)


def owns(
    box: Box,
    own: tuple[float, float],
    others: list[tuple[float, float]],
    margin: float = OWN_MARGIN,
) -> bool:
    """True when a number in `box` plainly belongs to the ring at `own`: every other ring is
    at least OWN_RATIO times as far from the box, and `margin` farther, than its own."""
    d = distance(box, *own)
    need = max(OWN_RATIO * d, d + margin)
    return all(distance(box, *o) >= need for o in others)


class CentreIndex:
    """Ring centres bucketed in a coarse grid, so `owns` looks only at the rings near a box.
    Its work is bounded: past BUDGET distance tests it answers False (a number that cannot be
    checked is not printed; the ring still shows its error)."""

    CELL = 32.0
    BUDGET = 60000

    def __init__(self, centres: list[tuple[float, float]]) -> None:
        self.centres = centres
        self._cells: dict[tuple[int, int], list[int]] = {}
        for k, (x, y) in enumerate(centres):
            self._cells.setdefault((int(x // self.CELL), int(y // self.CELL)), []).append(k)
        self.tests = 0

    def owns(self, box: Box, k: int, margin: float = OWN_MARGIN) -> bool:
        """`owns` for the ring numbered `k`, against every other ring."""
        if self.tests > self.BUDGET:
            return False
        own = self.centres[k]
        d = distance(box, *own)
        need = max(OWN_RATIO * d, d + margin)
        c = self.CELL  # a ring closer than `need` lies in a cell this reach overlaps
        x0, x1 = int((box.x - need) // c), int((box.right + need) // c)
        y0, y1 = int((box.y - need) // c), int((box.bottom + need) // c)
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                for j in self._cells.get((cx, cy), ()):
                    if j == k:
                        continue
                    self.tests += 1
                    if distance(box, *self.centres[j]) < need:
                        return False
        return True


def overlapping_pairs(boxes: list[Box]) -> list[tuple[int, int]]:
    """Indices of every two boxes that share area (for tests and diagnostics)."""
    return [
        (i, j)
        for i in range(len(boxes))
        for j in range(i + 1, len(boxes))
        if boxes[i].overlaps(boxes[j])
    ]
