"""Creates oled.ico: a warm ivory crescent moon resting on an ink tile, with a soft glow around it and a faint
rim light along the top of the tile. Standard library only - build_exe.bat runs this before building the .exe.

The tile is not flat: it is a vertical gradient from ink to near-black, lit very slightly along the top edge the
way a bezel catches light, with an ambient glow behind the moon. The crescent is drawn a little fuller than a
thin sickle because at 16 px a thin one disappears."""
import struct
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
TILE_TOP = (27, 27, 33)        # the ink at the top of the tile
TILE_BOTTOM = (11, 11, 14)     # and the near-black at the bottom
RIM = (74, 76, 88)             # the faint light a bezel catches along the top edge
GLOW = (214, 208, 190)         # the warm light the moon spills onto the tile
MOON = (242, 239, 230)         # the moon itself, ivory rather than clinic white

RADIUS = 0.22                  # corner radius of the rounded square, as a share of the size
MOON_X, MOON_Y, MOON_R = 0.45, 0.50, 0.30   # the full moon, centred a little left
BITE_X, BITE_Y, BITE_R = 0.66, 0.42, 0.32   # the circle that bites the crescent out of it: bigger than the moon,
                                            # so what is left is one clean lune and not a ring with a hole in it


def in_tile(px, py, size):
    """Is this point inside the rounded square?"""
    radius = size * RADIUS
    qx, qy = min(px, size - px), min(py, size - py)
    if qx >= radius or qy >= radius:
        return True
    return (radius - qx) ** 2 + (radius - qy) ** 2 <= radius ** 2


def is_moon(px, py, size):
    """Is this point on the crescent itself?"""
    if (px - size * MOON_X) ** 2 + (py - size * MOON_Y) ** 2 > (size * MOON_R) ** 2:
        return False
    return (px - size * BITE_X) ** 2 + (py - size * BITE_Y) ** 2 > (size * BITE_R) ** 2


def tile_colour(px, py, size):
    """The tile under one point: the vertical gradient, plus the bezel's catch-light and the moon's glow."""
    fall = py / size
    r = TILE_TOP[0] + (TILE_BOTTOM[0] - TILE_TOP[0]) * fall
    g = TILE_TOP[1] + (TILE_BOTTOM[1] - TILE_TOP[1]) * fall
    b = TILE_TOP[2] + (TILE_BOTTOM[2] - TILE_TOP[2]) * fall
    rim = max(0.0, 1.0 - py / (size * 0.10)) ** 2 * 0.5
    r += (RIM[0] - r) * rim
    g += (RIM[1] - g) * rim
    b += (RIM[2] - b) * rim
    dist = ((px - size * MOON_X) ** 2 + (py - size * MOON_Y) ** 2) ** 0.5
    halo = max(0.0, 1.0 - (dist - size * MOON_R) / (size * 0.22)) ** 2 * 0.30 if dist >= size * MOON_R else 0.0
    r += (GLOW[0] - r) * halo
    g += (GLOW[1] - g) * halo
    b += (GLOW[2] - b) * halo
    return r, g, b


def pixel(x, y, size):
    """(r, g, b, alpha) for one pixel, averaged over 3x3 sub-samples so edges and glow are smooth, or None
    outside the rounded tile."""
    total_r = total_g = total_b = 0.0
    count = 0
    for sy in range(3):
        for sx in range(3):
            px, py = x + (sx + 0.5) / 3, y + (sy + 0.5) / 3
            if not in_tile(px, py, size):
                continue
            count += 1
            if is_moon(px, py, size):
                total_r += MOON[0]
                total_g += MOON[1]
                total_b += MOON[2]
            else:
                r, g, b = tile_colour(px, py, size)
                total_r += r
                total_g += g
                total_b += b
    if not count:
        return None
    return (round(total_r / count), round(total_g / count), round(total_b / count), round(255 * count / 9))


def png_bytes(size):
    rows = []
    for y in range(size):
        row = bytearray([0])  # filter type 0 (none)
        for x in range(size):
            colour = pixel(x, y, size)
            row += bytes(colour) if colour else bytes((0, 0, 0, 0))
        rows.append(bytes(row))

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def build_ico(path):
    images = [(size, png_bytes(size)) for size in SIZES]
    offset = 6 + 16 * len(images)
    directory, blobs = b"", b""
    for size, data in images:
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    Path(path).write_bytes(struct.pack("<HHH", 0, 1, len(images)) + directory + blobs)


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "oled.ico"
    build_ico(target)
    print(f"Created {target} ({target.stat().st_size} bytes)")
