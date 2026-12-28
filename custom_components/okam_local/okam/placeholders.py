"""Pure-stdlib PNG placeholder renderer for sleeping and waking cameras."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

DEFAULT_PLACEHOLDER_WIDTH = 960
DEFAULT_PLACEHOLDER_HEIGHT = 540
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_FONT_5X7: dict[str, tuple[str, ...]] = {
    " ": ("00000",) * 7,
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ":": ("00000", "01100", "01100", "00000", "01100", "01100", "00000"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01110"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "10101", "01010"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
}


@dataclass(frozen=True)
class PlaceholderTheme:
    """Color and text theme for a state placeholder image."""

    background: tuple[int, int, int]
    accent: tuple[int, int, int]
    foreground: tuple[int, int, int]
    muted: tuple[int, int, int]
    title: str
    subtitle: str


PLACEHOLDER_THEMES: dict[str, PlaceholderTheme] = {
    "sleeping": PlaceholderTheme(
        background=(18, 24, 38),
        accent=(96, 165, 250),
        foreground=(241, 245, 249),
        muted=(148, 163, 184),
        title="SLEEPING",
        subtitle="CAMERA ASLEEP",
    ),
    "waking": PlaceholderTheme(
        background=(20, 30, 46),
        accent=(251, 191, 36),
        foreground=(241, 245, 249),
        muted=(180, 192, 208),
        title="WAKING UP",
        subtitle="PLEASE WAIT A MOMENT",
    ),
}

_PLACEHOLDER_CACHE: dict[tuple[str, int, int, str, str], bytes] = {}


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", crc)
    )


def encode_rgb_png(width: int, height: int, rgb_pixels: bytes | bytearray) -> bytes:
    """Encode packed 24-bit RGB pixels into a minimal valid PNG image."""
    if width <= 0 or height <= 0:
        raise ValueError("PNG width and height must be positive")
    stride = width * 3
    if len(rgb_pixels) != stride * height:
        raise ValueError(
            f"Expected {stride * height} RGB bytes for {width}x{height}, "
            f"got {len(rgb_pixels)}"
        )
    scanlines = bytearray(height * (stride + 1))
    dst = 0
    src = 0
    for _ in range(height):
        scanlines[dst] = 0
        scanlines[dst + 1 : dst + 1 + stride] = rgb_pixels[src : src + stride]
        dst += stride + 1
        src += stride
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(scanlines), level=6)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def parse_png_header(data: bytes) -> dict[str, object]:
    """Parse and validate PNG signature, chunk CRCs, IHDR, IDAT, and IEND."""
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("Invalid PNG signature")
    pos = len(PNG_SIGNATURE)
    ihdr: dict[str, int] | None = None
    idat_parts: list[bytes] = []
    chunks: list[str] = []
    seen_iend = False
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("Truncated PNG chunk header")
        length = struct.unpack_from(">I", data, pos)[0]
        chunk_type = data[pos + 4 : pos + 8]
        payload_start = pos + 8
        payload_end = payload_start + length
        crc_end = payload_end + 4
        if crc_end > len(data):
            raise ValueError(f"Truncated PNG chunk {chunk_type!r}")
        payload = data[payload_start:payload_end]
        expected_crc = struct.unpack_from(">I", data, payload_end)[0]
        actual_crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ValueError(
                f"CRC mismatch in chunk {chunk_type!r}: "
                f"expected {expected_crc:#x}, got {actual_crc:#x}"
            )
        name = chunk_type.decode("ascii")
        chunks.append(name)
        if name == "IHDR":
            if length != 13:
                raise ValueError(f"Invalid IHDR length: {length}")
            w, h, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            ihdr = {
                "width": w,
                "height": h,
                "bit_depth": bit_depth,
                "color_type": color_type,
                "compression": comp,
                "filter": filt,
                "interlace": interlace,
            }
        elif name == "IDAT":
            idat_parts.append(payload)
        elif name == "IEND":
            if length != 0:
                raise ValueError(f"Invalid IEND length: {length}")
            seen_iend = True
            pos = crc_end
            break
        pos = crc_end
    if ihdr is None:
        raise ValueError("Missing IHDR chunk")
    if not idat_parts:
        raise ValueError("Missing IDAT chunk")
    if not seen_iend:
        raise ValueError("Missing IEND chunk")
    if pos != len(data):
        raise ValueError("Trailing bytes after IEND")
    raw_scanlines = zlib.decompress(b"".join(idat_parts))
    return {
        "chunks": chunks,
        "ihdr": ihdr,
        "raw_scanline_bytes": len(raw_scanlines),
    }


def _fill_rect(
    buf: bytearray,
    width: int,
    height: int,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: tuple[int, int, int],
) -> None:
    cx1 = max(0, x1)
    cy1 = max(0, y1)
    cx2 = min(width, x2)
    cy2 = min(height, y2)
    if cx1 >= cx2 or cy1 >= cy2:
        return
    run = bytes(color) * (cx2 - cx1)
    stride = width * 3
    for y in range(cy1, cy2):
        off = y * stride + cx1 * 3
        buf[off : off + len(run)] = run


def _stroke_rect(
    buf: bytearray,
    width: int,
    height: int,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    thickness: int,
    color: tuple[int, int, int],
) -> None:
    _fill_rect(buf, width, height, x1, y1, x2, y1 + thickness, color)
    _fill_rect(buf, width, height, x1, y2 - thickness, x2, y2, color)
    _fill_rect(buf, width, height, x1, y1, x1 + thickness, y2, color)
    _fill_rect(buf, width, height, x2 - thickness, y1, x2, y2, color)


def _draw_text_centered(
    buf: bytearray,
    width: int,
    height: int,
    value: str,
    y: int,
    scale: int,
    color: tuple[int, int, int],
) -> None:
    text = value.upper()
    glyph_w = 5 * scale
    gap = scale
    total_w = len(text) * (glyph_w + gap) - gap if text else 0
    x_cursor = (width - total_w) // 2
    for ch in text:
        glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
        for row_idx, bits in enumerate(glyph):
            col_idx = 0
            while col_idx < 5:
                if bits[col_idx] == "1":
                    run_start = col_idx
                    while col_idx < 5 and bits[col_idx] == "1":
                        col_idx += 1
                    _fill_rect(
                        buf,
                        width,
                        height,
                        x_cursor + run_start * scale,
                        y + row_idx * scale,
                        x_cursor + col_idx * scale,
                        y + (row_idx + 1) * scale,
                        color,
                    )
                else:
                    col_idx += 1
        x_cursor += glyph_w + gap


def _draw_camera_badge(
    buf: bytearray,
    width: int,
    height: int,
    cx: int,
    cy: int,
    unit: int,
    accent: tuple[int, int, int],
    variant: str,
) -> None:
    body_w = unit * 16
    body_h = unit * 10
    x1 = cx - body_w // 2
    y1 = cy - body_h // 2
    x2 = x1 + body_w
    y2 = y1 + body_h
    stroke = max(2, unit)
    _stroke_rect(buf, width, height, x1, y1, x2, y2, stroke, accent)

    lens_r = unit * 3
    _stroke_rect(
        buf,
        width,
        height,
        cx - lens_r,
        cy - lens_r,
        cx + lens_r,
        cy + lens_r,
        max(2, unit // 2 + 1),
        accent,
    )

    hood_y1 = cy - unit * 2
    hood_y2 = cy + unit * 2
    _fill_rect(buf, width, height, x2, hood_y1, x2 + unit * 2, hood_y2, accent)

    if variant == "waking":
        for offset, bar_h in ((unit * 3, unit * 3), (unit * 5, unit * 5)):
            _fill_rect(
                buf,
                width,
                height,
                x1 - offset - stroke,
                cy - bar_h,
                x1 - offset,
                cy + bar_h,
                accent,
            )
            _fill_rect(
                buf,
                width,
                height,
                x2 + unit * 2 + offset,
                cy - bar_h,
                x2 + unit * 2 + offset + stroke,
                cy + bar_h,
                accent,
            )
    else:
        zx = x2 + unit
        zy = y1 - unit * 4
        s = max(2, unit // 2 + 1)
        _fill_rect(buf, width, height, zx, zy, zx + unit * 3, zy + s, accent)
        _fill_rect(
            buf,
            width,
            height,
            zx + unit,
            zy + unit,
            zx + unit * 2,
            zy + unit * 2,
            accent,
        )
        _fill_rect(
            buf,
            width,
            height,
            zx,
            zy + unit * 2,
            zx + unit * 3,
            zy + unit * 2 + s,
            accent,
        )


def render_placeholder_png(
    variant: str,
    *,
    width: int = DEFAULT_PLACEHOLDER_WIDTH,
    height: int = DEFAULT_PLACEHOLDER_HEIGHT,
    title: str | None = None,
    subtitle: str | None = None,
) -> bytes:
    """Render (and memoize) a deterministic PNG placeholder for a state variant."""
    key_variant = variant.lower().strip()
    if key_variant not in PLACEHOLDER_THEMES:
        raise ValueError(f"Unknown placeholder variant: {variant!r}")
    if width < 64 or height < 64:
        raise ValueError("Placeholder dimensions must be at least 64x64")
    theme = PLACEHOLDER_THEMES[key_variant]
    label_title = theme.title if title is None else title
    label_subtitle = theme.subtitle if subtitle is None else subtitle
    cache_key = (key_variant, width, height, label_title, label_subtitle)
    cached = _PLACEHOLDER_CACHE.get(cache_key)
    if cached is not None:
        return cached

    pixels = bytearray(bytes(theme.background) * (width * height))
    unit = max(3, min(width, height) // 72)

    _fill_rect(pixels, width, height, 0, 0, width, max(3, unit // 2), theme.accent)
    _draw_camera_badge(
        pixels, width, height, width // 2, int(height * 0.34), unit, theme.accent, key_variant
    )

    title_scale = max(2, min(width // (max(1, len(label_title)) * 8), height // 72))
    subtitle_scale = max(
        1, min(width // (max(1, len(label_subtitle)) * 8), max(1, title_scale - 2))
    )
    title_y = int(height * 0.56)
    subtitle_y = title_y + title_scale * 7 + max(12, unit * 3)

    _draw_text_centered(
        pixels, width, height, label_title, title_y, title_scale, theme.foreground
    )
    _draw_text_centered(
        pixels, width, height, label_subtitle, subtitle_y, subtitle_scale, theme.muted
    )

    png_bytes = encode_rgb_png(width, height, pixels)
    _PLACEHOLDER_CACHE[cache_key] = png_bytes
    return png_bytes
