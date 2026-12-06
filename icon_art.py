"""The app's icon art, shared by the build (make_icon.py writes oled.ico from it) and by the running app (its
window icon follows the chosen theme). Standard library only, so both sides stay dependency-free.

One crescent moon on a rounded tile: the tile is a vertical gradient with a faint rim light along the top edge,
the way a bezel catches light, and an ambient glow spills onto it around the moon. The crescent is deliberately
fuller than a thin sickle, because at 16 px a thin one disappears. The palette is the only thing that changes
between themes: the tile comes from the theme's background, the moon from its foreground, the glow from its
accent softened toward the moon so it spills rather than glares, and the rim from its border colour."""
import struct
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)

RADIUS = 0.22                                   # corner radius of the rounded square, as a share of the size
MOON_X, MOON_Y, MOON_R = 0.45, 0.50, 0.30       # the full moon, centred a little left
BITE_X, BITE_Y, BITE_R = 0.66, 0.42, 0.32       # the circle that bites the crescent out of it: bigger than the
                                                # moon, so what is left is one clean lune and not a ring with a
                                                # hole in it

# The icon as shipped: an ink tile, a warm halo, an ivory moon - the Sumi theme's mood, and the .exe's icon.
DEFAULT_PALETTE = {"tile_top": (27, 27, 33), "tile_bottom": (11, 11, 14), "rim": (74, 76, 88),
                   "glow": (214, 208, 190), "moon": (242, 239, 230)}


def hex_rgb(colour):
    """'#rrggbb' as an (r, g, b) tuple."""
    number = int(colour.lstrip("#"), 16)
    return (number >> 16 & 0xFF, number >> 8 & 0xFF, number & 0xFF)


def mix(one, two, amount):
    """Two #rrggbb colours blended: 0 is all 'one', 1 is all 'two'."""
    a, b = hex_rgb(one), hex_rgb(two)
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


def palette_for(theme):
    """The icon's five colours, derived from one THEMES entry, so picking a theme recolours the icon too.
    A dark theme gets a tile darker than its own window; a light one a tile that keeps its mass on a pale
    taskbar. The moon is the theme's foreground, which is what its own interface guarantees to be readable on
    that background - the same guarantee the tile is drawn from."""
    bg, fg, accent, stroke = theme["bg"], theme["fg"], theme["accent"], theme["stroke"]
    if theme["dark"]:
        tile_top = mix(bg, "#000000", 0.15)
        tile_bottom = mix(bg, "#000000", 0.55)
        rim = mix(stroke, "#ffffff", 0.18)
    else:
        tile_top = mix(bg, "#000000", 0.08)
        tile_bottom = mix(bg, "#000000", 0.22)
        rim = mix(stroke, "#ffffff", 0.5)
    return {"tile_top": tile_top, "tile_bottom": tile_bottom, "rim": rim,
            "glow": mix(accent, fg, 0.45), "moon": hex_rgb(fg)}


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


def tile_colour(px, py, size, palette):
    """The tile under one point: the vertical gradient, plus the bezel's catch-light and the moon's glow."""
    top, bottom, rim, glow = palette["tile_top"], palette["tile_bottom"], palette["rim"], palette["glow"]
    fall = py / size
    r = top[0] + (bottom[0] - top[0]) * fall
    g = top[1] + (bottom[1] - top[1]) * fall
    b = top[2] + (bottom[2] - top[2]) * fall
    lit = max(0.0, 1.0 - py / (size * 0.10)) ** 2 * 0.5
    r += (rim[0] - r) * lit
    g += (rim[1] - g) * lit
    b += (rim[2] - b) * lit
    dist = ((px - size * MOON_X) ** 2 + (py - size * MOON_Y) ** 2) ** 0.5
    halo = max(0.0, 1.0 - (dist - size * MOON_R) / (size * 0.22)) ** 2 * 0.30 if dist >= size * MOON_R else 0.0
    r += (glow[0] - r) * halo
    g += (glow[1] - g) * halo
    b += (glow[2] - b) * halo
    return r, g, b


def pixel(x, y, size, palette):
    """(r, g, b, alpha) for one pixel, averaged over 3x3 sub-samples so edges and glow are smooth, or None
    outside the rounded tile."""
    total_r = total_g = total_b = 0.0
    count = 0
    moon = palette["moon"]
    for sy in range(3):
        for sx in range(3):
            px, py = x + (sx + 0.5) / 3, y + (sy + 0.5) / 3
            if not in_tile(px, py, size):
                continue
            count += 1
            r, g, b = moon if is_moon(px, py, size) else tile_colour(px, py, size, palette)
            total_r += r
            total_g += g
            total_b += b
    if not count:
        return None
    return (round(total_r / count), round(total_g / count), round(total_b / count), round(255 * count / 9))


def png_bytes(size, palette):
    """One size of the icon as a PNG file's bytes."""
    rows = []
    for y in range(size):
        row = bytearray([0])  # filter type 0 (none)
        for x in range(size):
            colour = pixel(x, y, size, palette)
            row += bytes(colour) if colour else bytes((0, 0, 0, 0))
        rows.append(bytes(row))

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def ico_bytes(sizes, palette):
    """The whole icon as a .ico file's bytes, one PNG entry per size."""
    images = [(size, png_bytes(size, palette)) for size in sizes]
    offset = 6 + 16 * len(images)
    directory, blobs = b"", b""
    for size, data in images:
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    return struct.pack("<HHH", 0, 1, len(images)) + directory + blobs


def build_ico(path, palette):
    """Write the icon to path."""
    Path(path).write_bytes(ico_bytes(SIZES, palette))