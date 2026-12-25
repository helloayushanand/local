"""Draws Karigar's icon (a two-tone pen nib on a dark tile) and saves it as karigar.ico. Stdlib only."""
import struct
import zlib
from pathlib import Path

ICON = Path(__file__).with_name("karigar.ico")
SIZES = (16, 24, 32, 48, 64, 256)
SAMPLES = 4  # per pixel in each direction, to smooth the edges

# Outlines are drawn on a 64 x 64 grid: a start point, then Bezier segments (control, control, end).
def curve(start, *segments):
    return (tuple(v / 64 for v in start),
            [tuple(tuple(v / 64 for v in point) for point in segment) for segment in segments])


def line(p, q):
    """A straight segment, written as a Bezier curve."""
    return tuple(tuple(a + (b - a) * t for a, b in zip(p, q)) for t in (1 / 3, 2 / 3, 1))


def straight(*points):
    return curve(points[0], *(line(p, q) for p, q in zip(points, points[1:])))


def nib_half(side):
    """One half of the nib: side is -1 for the left, 1 for the right."""
    def x(offset):
        return 32 + side * offset
    return curve((32, 8),
                 ((x(3), 17), (x(15), 25), (x(15), 35)),
                 ((x(15), 40), (x(11), 45), (x(9), 49)),
                 line((x(9), 49), (32, 49)))


def circle(cx, cy, r):
    k = 0.5523 * r
    return curve((cx + r, cy),
                 ((cx + r, cy + k), (cx + k, cy + r), (cx, cy + r)),
                 ((cx - k, cy + r), (cx - r, cy + k), (cx - r, cy)),
                 ((cx - r, cy - k), (cx - k, cy - r), (cx, cy - r)),
                 ((cx + k, cy - r), (cx + r, cy - k), (cx + r, cy)))


TILE, LIGHT, DARK = (28, 27, 34), (255, 208, 137), (232, 119, 46)
# Drawn in this order, each on top of the one before.
SHAPES = (
    (nib_half(-1), LIGHT),
    (nib_half(1), DARK),
    (straight((22, 52), (32, 52), (32, 57), (22, 57)), LIGHT),  # collar
    (straight((32, 52), (42, 52), (42, 57), (32, 57)), DARK),
    (straight((30.5, 9), (33.5, 9), (33.5, 31), (30.5, 31)), TILE),  # slit
    (circle(32, 34, 4.5), TILE),
)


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
    """The rounded square behind the nib."""
    edge = min(y, 1 - y)
    inset = radius - (radius ** 2 - (radius - edge) ** 2) ** 0.5 if edge < radius else 0
    return [(inset, 1 - inset)]


def render(size):
    """RGBA pixel rows for one icon size."""
    n = size * SAMPLES
    shapes = [(polygon(shape), colour) for shape, colour in SHAPES]
    rows = []
    for py in range(size):
        lines = []
        for sy in range(SAMPLES):
            y = (py * SAMPLES + sy + 0.5) / n
            line = [None] * n  # None is transparent
            layers = [(tile_span(y), TILE)] + [(spans(points, y), colour) for points, colour in shapes]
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
