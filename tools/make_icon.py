"""Generate wifi_analyzer/assets/app.ico (16, 24, 32, 48 and 256 px, PNG-compressed).

The mark is a floor-plan tile with a coverage glow spreading from one point: warm near
the source, cool at the edges. Standard library only. The output is deterministic, so
running it twice gives the same bytes.

    python tools/make_icon.py            write the icon
    python tools/make_icon.py --check    exit 1 if the committed icon differs
    python tools/make_icon.py --dry-run  say what would be written
"""

from __future__ import annotations

import argparse
import functools
import math
import struct
import sys
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 256)
OUT = Path(__file__).resolve().parent.parent / "wifi_analyzer" / "assets" / "app.ico"

SOURCE = (0.38, 0.42)  # where the signal comes from, in tile coordinates (0..1)
RADIUS = 0.17  # corner radius of the tile
INSET = 0.04  # transparent margin around the tile

# (distance from source, color) warm to cool. The last stop is the tile's edge color.
RAMP = (
    (0.00, (255, 92, 52)),
    (0.22, (255, 160, 40)),
    (0.42, (240, 214, 64)),
    (0.62, (60, 190, 140)),
    (0.82, (40, 130, 200)),
    (1.05, (32, 60, 120)),
)


def _ramp(d: float) -> tuple[float, float, float]:
    if d <= RAMP[0][0]:
        return tuple(float(c) for c in RAMP[0][1])
    for (d0, c0), (d1, c1) in zip(RAMP, RAMP[1:], strict=False):
        if d <= d1:
            t = (d - d0) / (d1 - d0)
            return tuple(a + (b - a) * t for a, b in zip(c0, c1, strict=True))
    return tuple(float(c) for c in RAMP[-1][1])


def _rounded_box_dist(x: float, y: float) -> float:
    """Signed distance to the rounded tile (negative inside), tile coordinates."""
    lo, hi = INSET, 1.0 - INSET
    cx, cy = (lo + hi) / 2, (lo + hi) / 2
    hx, hy = (hi - lo) / 2 - RADIUS, (hi - lo) / 2 - RADIUS
    qx, qy = abs(x - cx) - hx, abs(y - cy) - hy
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - RADIUS


def _sample(x: float, y: float, size: int) -> tuple[float, float, float, float]:
    """Premultiplied RGBA (0..1) at one point."""
    px = 1.0 / size
    inside = _rounded_box_dist(x, y)
    if inside > 0:
        return (0.0, 0.0, 0.0, 0.0)
    d = math.hypot(x - SOURCE[0], y - SOURCE[1])
    r, g, b = _ramp(d * 1.25)
    # Floor-plan lines: one wall each way, drawn only where they stay legible.
    if size >= 32:
        line = 0.016 if size < 128 else 0.012
        for pos in (0.5, 0.74):
            if abs(x - pos) < line / 2 or abs(y - pos) < line / 2:
                r, g, b = (r * 0.55 + 255 * 0.45, g * 0.55 + 255 * 0.45, b * 0.55 + 255 * 0.45)
    # A thin lighter rim keeps the tile edge readable on dark and light backgrounds.
    if inside > -1.5 * px * (2 if size < 32 else 1):
        r, g, b = (r * 0.7 + 255 * 0.3, g * 0.7 + 255 * 0.3, b * 0.7 + 255 * 0.3)
    # The access point: a white dot with a dark ring so it reads against the warm glow.
    dot = 0.085 if size < 32 else 0.07
    if d < dot + 0.035:
        if d < dot:
            r = g = b = 255.0
        elif size >= 24:
            r, g, b = (r * 0.35, g * 0.35, b * 0.35)
    return (r / 255, g / 255, b / 255, 1.0)


@functools.cache
def render(size: int) -> bytes:
    """RGBA bytes, size x size, 4x4 supersampled."""
    ss = 4
    rows = bytearray()
    for j in range(size):
        rows.append(0)  # PNG filter type: none
        for i in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sj in range(ss):
                for si in range(ss):
                    x = (i + (si + 0.5) / ss) / size
                    y = (j + (sj + 0.5) / ss) / size
                    r, g, b, a = _sample(x, y, size)
                    acc[0] += r * a
                    acc[1] += g * a
                    acc[2] += b * a
                    acc[3] += a
            n = ss * ss
            a = acc[3] / n
            if a <= 0:
                rows += b"\x00\x00\x00\x00"
            else:
                rows += bytes(
                    [
                        round(min(1.0, acc[0] / n / a) * 255),
                        round(min(1.0, acc[1] / n / a) * 255),
                        round(min(1.0, acc[2] / n / a) * 255),
                        round(a * 255),
                    ]
                )
    return bytes(rows)


def png(size: int, level: int = 9) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(render(size), level))
        + chunk(b"IEND", b"")
    )


def build_ico(level: int = 9) -> bytes:
    images = [(s, png(s, level)) for s in SIZES]
    out = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for size, data in images:
        dim = 0 if size >= 256 else size  # 0 means 256 in an ICO directory
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for _size, data in images:
        out += data
    return bytes(out)


def decode(data: bytes) -> list[tuple[tuple[int, ...], tuple[int, ...], bytes]]:
    """Per image: (directory fields), (PNG header fields), raw decompressed pixel rows.

    Leaves out what depends on the compressor (compressed sizes, offsets, zlib bytes), so two
    icons that look identical compare equal on any zlib build. Raises ValueError if the
    data is not an ICO of PNG images.
    """
    try:
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        if (reserved, kind) != (0, 1):
            raise ValueError("not an ICO file")
        images = []
        for i in range(count):
            w, h, colors, res, planes, bpp, size, offset = struct.unpack(
                "<BBBBHHII", data[6 + 16 * i : 22 + 16 * i]
            )
            png_bytes = data[offset : offset + size]
            if len(png_bytes) != size or not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("entry is not a PNG")
            pos, header, idat = 8, (), b""
            while pos < len(png_bytes):
                (length,) = struct.unpack(">I", png_bytes[pos : pos + 4])
                kind_ = png_bytes[pos + 4 : pos + 8]
                body = png_bytes[pos + 8 : pos + 8 + length]
                if kind_ == b"IHDR":
                    header = struct.unpack(">IIBBBBB", body)
                elif kind_ == b"IDAT":
                    idat += body
                pos += 12 + length
            images.append(((w, h, colors, res, planes, bpp), header, zlib.decompress(idat)))
        return images
    except (struct.error, zlib.error) as exc:
        raise ValueError(f"unreadable icon: {exc}") from exc


def same_icon(a: bytes, b: bytes) -> bool:
    """True if both files hold the same images (structure and decoded pixels)."""
    if a == b:
        return True
    try:
        return decode(a) == decode(b)
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the application icon.")
    ap.add_argument("--check", action="store_true", help="exit 1 if the committed icon differs")
    ap.add_argument(
        "--dry-run", action="store_true", help="say what would be written; write nothing"
    )
    ap.add_argument("--out", type=Path, default=OUT, help="output path (default: the asset)")
    args = ap.parse_args(argv)
    data = build_ico()
    if args.check:
        if not args.out.exists() or not same_icon(args.out.read_bytes(), data):
            print(f"{args.out} is out of date; run tools/make_icon.py", file=sys.stderr)
            return 1
        print("icon is up to date")
        return 0
    if args.out.exists() and same_icon(args.out.read_bytes(), data):
        print("nothing to do: icon is up to date")
        return 0
    if args.dry_run:
        print(f"dry run: would write {args.out} ({len(data)} bytes)")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".ico.tmp")
    tmp.write_bytes(data)
    tmp.replace(args.out)
    print(f"wrote {args.out} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
