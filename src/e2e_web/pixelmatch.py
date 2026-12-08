"""Pure-Python full-format PNG RGBA decoding and perceptual YIQ pixelmatch comparison."""

from __future__ import annotations

import math
import struct
import zlib

from .image import _chunks, _unfilter

_COLOR_SAMPLES = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_MAX_YIQ_DELTA = 35215.0


def _read_png_chunks(data: bytes) -> tuple[tuple[int, ...], bytes, bytes | None, bytes | None]:
    header = None
    compressed: list[bytes] = []
    palette: bytes | None = None
    trns: bytes | None = None
    for kind, body in _chunks(data):
        if kind == b"IHDR":
            if len(body) != 13:
                raise ValueError("bad IHDR")
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            compressed.append(body)
    if header is None or not compressed:
        raise ValueError("no image data")
    return header, b"".join(compressed), palette, trns


def _unpack_subbyte_row(row: bytearray, width: int, depth: int) -> list[int]:
    mask = (1 << depth) - 1
    values: list[int] = []
    for byte in row:
        for shift in range(8 - depth, -1, -depth):
            if len(values) < width:
                values.append((byte >> shift) & mask)
    return values


def _unfilter_general(raw: bytes, width: int, height: int, stride: int, bpp: int) -> list[bytearray]:
    if len(raw) < (stride + 1) * height:
        raise ValueError("short image data")
    rows: list[bytearray] = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        row = bytearray(raw[offset:offset + stride])
        offset += stride
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + previous[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                above = previous[i]
                ul = previous[i - bpp] if i >= bpp else 0
                p = left + above - ul
                da, db, dc = abs(p - left), abs(p - above), abs(p - ul)
                pred = left if da <= db and da <= dc else (above if db <= dc else ul)
                row[i] = (row[i] + pred) & 0xFF
        elif ftype != 0:
            raise ValueError("unsupported PNG filter")
        rows.append(row)
        previous = row
    return rows


def _decode_palette_rows(
    rows: list[bytearray], width: int, depth: int, palette: bytes | None, trns: bytes | None,
) -> bytearray:
    if palette is None or len(palette) % 3 != 0:
        raise ValueError("missing or invalid PNG palette")
    entries = len(palette) // 3
    out = bytearray(width * len(rows) * 4)
    pos = 0
    for row in rows:
        indices = list(row[:width]) if depth == 8 else _unpack_subbyte_row(row, width, depth)
        for idx in indices:
            if idx >= entries:
                raise ValueError("palette index out of range")
            out[pos] = palette[idx * 3]
            out[pos + 1] = palette[idx * 3 + 1]
            out[pos + 2] = palette[idx * 3 + 2]
            out[pos + 3] = trns[idx] if (trns is not None and idx < len(trns)) else 255
            pos += 4
    return out


def _decode_non_palette_rows(
    rows: list[bytearray], width: int, depth: int, color_type: int, trns: bytes | None,
) -> bytearray:
    samples = _COLOR_SAMPLES[color_type]
    out = bytearray(width * len(rows) * 4)
    scale = 255 // ((1 << depth) - 1) if depth < 8 else 1
    trns_gray = struct.unpack(">H", trns[:2])[0] if (color_type == 0 and trns and len(trns) >= 2) else None
    trns_rgb = struct.unpack(">HHH", trns[:6]) if (color_type == 2 and trns and len(trns) >= 6) else None
    pos = 0
    for row in rows:
        if depth == 16:
            vals = [struct.unpack(">H", row[i:i + 2])[0] for i in range(0, width * samples * 2, 2)]
        elif depth == 8:
            vals = list(row[:width * samples])
        else:
            vals = _unpack_subbyte_row(row, width * samples, depth)
        for p in range(width):
            base = p * samples
            if color_type == 0:
                raw_g = vals[base]
                g = (raw_g >> 8) if depth == 16 else raw_g * scale
                a = 0 if (trns_gray is not None and raw_g == trns_gray) else 255
                out[pos:pos + 4] = bytes((g, g, g, a))
            elif color_type == 2:
                r0, g0, b0 = vals[base], vals[base + 1], vals[base + 2]
                r, g, b = ((r0 >> 8, g0 >> 8, b0 >> 8) if depth == 16 else (r0, g0, b0))
                a = 0 if (trns_rgb is not None and (r0, g0, b0) == trns_rgb) else 255
                out[pos:pos + 4] = bytes((r, g, b, a))
            elif color_type == 4:
                g = (vals[base] >> 8) if depth == 16 else vals[base]
                a = (vals[base + 1] >> 8) if depth == 16 else vals[base + 1]
                out[pos:pos + 4] = bytes((g, g, g, a))
            else:
                if depth == 16:
                    r, g, b, a = vals[base] >> 8, vals[base + 1] >> 8, vals[base + 2] >> 8, vals[base + 3] >> 8
                else:
                    r, g, b, a = vals[base], vals[base + 1], vals[base + 2], vals[base + 3]
                out[pos:pos + 4] = bytes((r, g, b, a))
            pos += 4
    return out


def decode_png_rgba(data: bytes) -> tuple[int, int, bytearray]:
    """Decode any non-interlaced PNG (color types 0, 2, 3, 4, 6; depths 1/2/4/8/16 + tRNS) to RGBA."""
    header, compressed, palette, trns = _read_png_chunks(data)
    width, height, depth, color_type, _comp, _filt, interlace = header
    if interlace != 0 or color_type not in _COLOR_SAMPLES or depth not in {1, 2, 4, 8, 16}:
        raise ValueError("unsupported PNG format for pixel comparison")
    if color_type == 3 and depth == 16:
        raise ValueError("invalid 16-bit palette PNG")
    if color_type in {2, 4, 6} and depth not in {8, 16}:
        raise ValueError("invalid bit depth for PNG color type")
    raw = zlib.decompress(compressed)
    if depth == 8 and color_type == 6 and trns is None:
        return width, height, _unfilter(raw, width, height, 4)
    samples = _COLOR_SAMPLES[color_type]
    stride = (width * samples * depth + 7) // 8
    bpp = max(1, (samples * depth) // 8)
    rows = _unfilter_general(raw, width, height, stride, bpp)
    if color_type == 3:
        return width, height, _decode_palette_rows(rows, width, depth, palette, trns)
    return width, height, _decode_non_palette_rows(rows, width, depth, color_type, trns)


def _blend(channel: int, alpha: float) -> float:
    return 255.0 + (channel - 255.0) * alpha


def yiq_color_delta(img1: bytearray, img2: bytearray, k: int, *, y_only: bool = False) -> float:
    """Compute perceptual YIQ color distance between two RGBA pixels at byte offset ``k``."""
    r1, g1, b1, a1 = img1[k], img1[k + 1], img1[k + 2], img1[k + 3]
    r2, g2, b2, a2 = img2[k], img2[k + 1], img2[k + 2], img2[k + 3]
    if r1 == r2 and g1 == g2 and b1 == b2 and a1 == a2:
        return 0.0
    if a1 < 255:
        alpha = a1 / 255.0
        r1, g1, b1 = _blend(r1, alpha), _blend(g1, alpha), _blend(b1, alpha)
    if a2 < 255:
        alpha = a2 / 255.0
        r2, g2, b2 = _blend(r2, alpha), _blend(g2, alpha), _blend(b2, alpha)
    y = (r1 * 0.29889531 + g1 * 0.58662247 + b1 * 0.11448223) - (
        r2 * 0.29889531 + g2 * 0.58662247 + b2 * 0.11448223
    )
    if y_only:
        return y
    i = (r1 * 0.59597799 - g1 * 0.27417610 - b1 * 0.32180189) - (
        r2 * 0.59597799 - g2 * 0.27417610 - b2 * 0.32180189
    )
    q = (r1 * 0.21147017 - g1 * 0.52261711 + b1 * 0.31114694) - (
        r2 * 0.21147017 - g2 * 0.52261711 + b2 * 0.31114694
    )
    delta = 0.5053 * y * y + 0.299 * i * i + 0.1957 * q * q
    return -delta if y > 0 else delta


def _has_many_siblings(img: bytearray, x1: int, y1: int, width: int, height: int) -> bool:
    x0, y0 = max(x1 - 1, 0), max(y1 - 1, 0)
    x2, y2 = min(x1 + 1, width - 1), min(y1 + 1, height - 1)
    pos = (y1 * width + x1) * 4
    zeroes = 1 if (x1 == x0 or x1 == x2 or y1 == y0 or y1 == y2) else 0
    for x in range(x0, x2 + 1):
        for y in range(y0, y2 + 1):
            if x == x1 and y == y1:
                continue
            p = (y * width + x) * 4
            if img[pos:pos + 4] == img[p:p + 4]:
                zeroes += 1
                if zeroes > 2:
                    return True
    return False


def _is_antialiased(img: bytearray, x1: int, y1: int, width: int, height: int, img2: bytearray) -> bool:
    x0, y0 = max(x1 - 1, 0), max(y1 - 1, 0)
    x2, y2 = min(x1 + 1, width - 1), min(y1 + 1, height - 1)
    pos = (y1 * width + x1) * 4
    zeroes = 1 if (x1 == x0 or x1 == x2 or y1 == y0 or y1 == y2) else 0
    min_d = max_d = 0.0
    min_x = min_y = max_x = max_y = 0
    for x in range(x0, x2 + 1):
        for y in range(y0, y2 + 1):
            if x == x1 and y == y1:
                continue
            delta = yiq_color_delta(img, img, pos, y_only=True)
            other_pos = (y * width + x) * 4
            delta = (
                (img[pos] * 0.29889531 + img[pos + 1] * 0.58662247 + img[pos + 2] * 0.11448223)
                - (img[other_pos] * 0.29889531 + img[other_pos + 1] * 0.58662247 + img[other_pos + 2] * 0.11448223)
            )
            if delta == 0:
                zeroes += 1
                if zeroes > 2:
                    return False
            elif delta < min_d:
                min_d, min_x, min_y = delta, x, y
            elif delta > max_d:
                max_d, max_x, max_y = delta, x, y
    if min_d == 0 or max_d == 0:
        return False
    return (_has_many_siblings(img, min_x, min_y, width, height) and _has_many_siblings(img2, min_x, min_y, width, height)) or (
        _has_many_siblings(img, max_x, max_y, width, height) and _has_many_siblings(img2, max_x, max_y, width, height)
    )


def pixelmatch_rgba(
    actual: bytearray,
    expected: bytearray,
    width: int,
    height: int,
    *,
    threshold: float,
    include_aa: bool = False,
) -> tuple[int, bytearray]:
    """Count differing pixels using perceptual YIQ distance and optional anti-aliasing detection."""
    max_delta = _MAX_YIQ_DELTA * threshold * threshold
    diff = bytearray(width * height * 4)
    count = 0
    for y in range(height):
        for x in range(width):
            pos = (y * width + x) * 4
            delta = abs(yiq_color_delta(actual, expected, pos))
            if delta > max_delta:
                if not include_aa and (
                    _is_antialiased(actual, x, y, width, height, expected)
                    or _is_antialiased(expected, x, y, width, height, actual)
                ):
                    diff[pos:pos + 4] = b"\xff\xff\x00\xff"
                    continue
                count += 1
                diff[pos:pos + 4] = b"\xff\x30\x54\xff"
            else:
                r, g, b, a = expected[pos], expected[pos + 1], expected[pos + 2], expected[pos + 3]
                luma = (r * 77 + g * 150 + b * 29) >> 8
                muted = (luma + 510) // 3
                diff[pos:pos + 4] = bytes((muted, muted, muted, a))
    return count, diff
