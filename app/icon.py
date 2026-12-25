"""Draws Ember's icon (a flame on a dark tile) and saves it as icon.ico. Stdlib only."""
import struct
import zlib
from pathlib import Path

ICON = Path(__file__).with_name("icon.ico")
SIZES = (16, 24, 32, 48, 64, 256)
SAMPLES = 4  # per pixel in each direction, to smooth the edges

# Outlines in a 0..1 square: a start point, then Bezier segments (control, control, end).
FLAME = ((0.54, 0.11), [
    ((0.57, 0.29), (0.80, 0.39), (0.79, 0.62)),
    ((0.78, 0.79), (0.66, 0.89), (0.50, 0.89)),
    ((0.33, 0.89), (0.21, 0.78), (0.21, 0.62)),
    ((0.21, 0.50), (0.28, 0.42), (0.35, 0.34)),
    ((0.35, 0.43), (0.38, 0.49), (0.44, 0.50)),
    ((0.38, 0.35), (0.44, 0.21), (0.54, 0.11))])
CORE = ((0.52, 0.48), [
    ((0.55, 0.59), (0.66, 0.63), (0.66, 0.74)),
    ((0.66, 0.82), (0.59, 0.87), (0.50, 0.87)),
    ((0.41, 0.87), (0.35, 0.82), (0.35, 0.74)),
    ((0.35, 0.64), (0.49, 0.60), (0.52, 0.48))])


def polygon(shape, steps=24):
    point, segments = shape
    points = [point]
    for c1, c2, end in segments:
        for i in range(1, steps + 1):
            t = i / steps
            points.append(tuple(
                (1 - t) ** 3 * point[k] + 3 * (1 - t) ** 2 * t * c1[k]
                + 3 * (1 - t) * t ** 2 * c2[k] + t ** 3 * end[k] for k in (0, 1)))
        point = end
    return points


def spans(points, y):
    """The stretches of the horizontal line at height y that are inside the polygon."""
    xs = sorted(x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1])
                if (y1 <= y) != (y2 <= y))
    return zip(xs[::2], xs[1::2])


def tile_span(y, radius=0.22):
    """The rounded square behind the flame."""
    edge = min(y, 1 - y)
    inset = radius - (radius ** 2 - (radius - edge) ** 2) ** 0.5 if edge < radius else 0
    return [(inset, 1 - inset)]


def mix(top, bottom, t):
    return tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))


def render(size):
    """RGBA pixel rows for one icon size."""
    n = size * SAMPLES
    flame, core = polygon(FLAME), polygon(CORE)
    rows = []
    for py in range(size):
        lines = []
        for sy in range(SAMPLES):
            y = (py * SAMPLES + sy + 0.5) / n
            line = [None] * n  # None is transparent
            layers = ((tile_span(y), (31, 29, 28)),
                      (spans(flame, y), mix((255, 184, 46), (232, 62, 30), y)),
                      (spans(core, y), mix((255, 240, 170), (255, 170, 40), y)))
            for stretches, colour in layers:
                for left, right in stretches:
                    a, b = max(0, round(left * n)), min(n, round(right * n))
                    line[a:b] = [colour] * (b - a)
            lines.append(line)
        row = bytearray()
        for px in range(size):
            cell = [c for line in lines for c in line[px * SAMPLES:(px + 1) * SAMPLES] if c]
            rgb = [sum(channel) // len(cell) for channel in zip(*cell)] if cell else [0, 0, 0]
            row += bytes(rgb + [255 * len(cell) // SAMPLES ** 2])
        rows.append(bytes(row))
    return rows


def png(size):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\0" + row for row in render(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def write():
    images = [png(size) for size in SIZES]
    offset = 6 + 16 * len(images)
    directory = struct.pack("<HHH", 0, 1, len(images))
    for size, data in zip(SIZES, images):
        side = size % 256  # 0 means 256
        directory += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    ICON.write_bytes(directory + b"".join(images))


if __name__ == "__main__":
    write()
    print("Wrote", ICON)
