"""PNG comparisons, diff image rendering, artifact saving, and atomic baseline updates."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import zlib

from .errors import E2EError
from .image import _encode
from .pixelmatch import decode_png_rgba, pixelmatch_rgba

_SAFE_STEM = re.compile(r"[^A-Za-z0-9._-]+")
_HEX_COLOR = re.compile(r"^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$")


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Validate a ``#rrggbb`` color string and return its ``(r, g, b)`` tuple."""
    if not isinstance(value, str):
        raise E2EError("INVALID_ARGUMENT", "mask_color must be a #rrggbb hex color string")
    match = _HEX_COLOR.fullmatch(value)
    if match is None:
        raise E2EError("INVALID_ARGUMENT", f"mask_color must be a #rrggbb hex color string, got {value!r}")
    return int(match.group(1), 16), int(match.group(2), 16), int(match.group(3), 16)


def fill_png_boxes(
    png_bytes: bytes,
    boxes: list[dict[str, float]] | tuple[dict[str, float], ...],
    color: tuple[int, int, int] = (255, 0, 255),
) -> bytes:
    """Paint solid ``color`` rectangles over ``png_bytes`` in CSS-pixel coordinates."""
    if not boxes:
        return png_bytes
    width, height, bpp, pixels = _decode_png_pixels(png_bytes)
    rgba = _rgba_pixels(pixels, bpp)
    cr, cg, cb = color
    for box in boxes:
        x0 = max(0, min(width, math.floor(float(box["x"]))))
        y0 = max(0, min(height, math.floor(float(box["y"]))))
        x1 = max(0, min(width, math.ceil(float(box["x"]) + float(box["width"]))))
        y1 = max(0, min(height, math.ceil(float(box["y"]) + float(box["height"]))))
        if x1 <= x0 or y1 <= y0:
            continue
        for row in range(y0, y1):
            row_start = row * width * 4
            for col in range(x0, x1):
                pos = row_start + col * 4
                rgba[pos] = cr
                rgba[pos + 1] = cg
                rgba[pos + 2] = cb
                rgba[pos + 3] = 255
    return _encode(rgba, width, height, 4)


@dataclass(frozen=True)
class VisualComparison:
    """Detailed outcome of comparing two PNG images, with an optional diff PNG."""

    matched: bool
    ratio: float
    diff_pixels: int
    total_pixels: int
    detail: str
    diff_png: bytes | None = None


def _decode_png_pixels(data: bytes) -> tuple[int, int, int, bytearray]:
    width, height, rgba = decode_png_rgba(data)
    return width, height, 4, rgba


def validate_png_bytes(data: bytes, path: str | Path) -> None:
    """Validate that a stored screenshot file is a readable PNG before polling."""
    try:
        _decode_png_pixels(data)
    except Exception as exc:
        raise E2EError(
            "INVALID_ARGUMENT",
            f"could not read stored screenshot {path} as a PNG; delete it or re-run with update=True ({exc})",
        ) from None


def _to_rgba_pixel(pixels: bytearray, offset: int, bpp: int) -> tuple[int, int, int, int]:
    if bpp == 4:
        return pixels[offset], pixels[offset + 1], pixels[offset + 2], pixels[offset + 3]
    if bpp == 3:
        return pixels[offset], pixels[offset + 1], pixels[offset + 2], 255
    if bpp == 2:
        g = pixels[offset]
        return g, g, g, pixels[offset + 1]
    g = pixels[offset]
    return g, g, g, 255


def _rgba_pixels(pixels: bytearray, bpp: int) -> bytearray:
    if bpp == 4:
        return pixels
    rgba = bytearray(len(pixels) // bpp * 4)
    for index, offset in enumerate(range(0, len(pixels), bpp)):
        start = index * 4
        rgba[start:start + 4] = bytes(_to_rgba_pixel(pixels, offset, bpp))
    return rgba


def _render_diff_png(
    apix: bytearray,
    epix: bytearray,
    width: int,
    height: int,
    bpp: int,
    tolerance: int,
) -> tuple[int, bytes]:
    """Count differing pixels and render an RGBA diff PNG (crimson diffs over dimmed baseline)."""
    diff_rgba = bytearray(width * height * 4)
    differing = 0
    out_offset = 0
    for offset in range(0, len(apix), bpp):
        changed = any(abs(apix[offset + c] - epix[offset + c]) > tolerance for c in range(bpp))
        if changed:
            differing += 1
            diff_rgba[out_offset] = 255
            diff_rgba[out_offset + 1] = 48
            diff_rgba[out_offset + 2] = 84
            diff_rgba[out_offset + 3] = 255
        else:
            r, g, b, a = _to_rgba_pixel(epix, offset, bpp)
            luma = (r * 77 + g * 150 + b * 29) >> 8
            muted = (luma + 255 * 2) // 3
            diff_rgba[out_offset] = muted
            diff_rgba[out_offset + 1] = muted
            diff_rgba[out_offset + 2] = muted
            diff_rgba[out_offset + 3] = a
        out_offset += 4
    return differing, _encode(diff_rgba, width, height, 4)


def _effective_pixel_tolerance(pixel_tolerance: int, threshold: float | None) -> int:
    if threshold is None:
        return pixel_tolerance
    return max(pixel_tolerance, round(threshold * 255))


def compare_png_with_diff(
    actual: bytes,
    expected: bytes,
    *,
    max_diff_ratio: float | None = None,
    pixel_tolerance: int = 0,
    max_diff_pixels: int | None = None,
    threshold: float | None = None,
    render_diff: bool = True,
) -> VisualComparison:
    """Compare two PNG images and optionally render a crimson-highlighted diff PNG on mismatch."""
    validate_tolerance(max_diff_ratio, pixel_tolerance, max_diff_pixels, threshold=threshold)
    effective_ratio = (0.0 if max_diff_pixels is None else 1.0) if max_diff_ratio is None else max_diff_ratio
    if actual == expected:
        return VisualComparison(True, 0.0, 0, 0, "exact PNG match")
    try:
        aw, ah, abpp, apix = _decode_png_pixels(actual)
        ew, eh, ebpp, epix = _decode_png_pixels(expected)
    except (ValueError, zlib.error):
        return VisualComparison(False, 1.0, 0, 0, "PNG bytes differ and could not be decoded for tolerant comparison")

    if (aw, ah) != (ew, eh):
        return VisualComparison(False, 1.0, 0, aw * ah, f"screenshot dimensions differ: actual {aw}x{ah} vs baseline {ew}x{eh}")
    if abpp != ebpp:
        apix, epix = _rgba_pixels(apix, abpp), _rgba_pixels(epix, ebpp)
        abpp = 4

    total_pixels = aw * ah
    if total_pixels == 0:
        return VisualComparison(True, 0.0, 0, 0, "empty image")

    if threshold is not None and pixel_tolerance == 0:
        differing, diff_rgba = pixelmatch_rgba(apix, epix, aw, ah, threshold=threshold)
        ratio = differing / total_pixels
        exceeded_pixels = max_diff_pixels is not None and differing > max_diff_pixels
        exceeded_ratio = ratio > effective_ratio
        if exceeded_pixels or exceeded_ratio:
            diff_png = _encode(diff_rgba, aw, ah, 4) if render_diff else None
            detail = (
                f"{differing}/{total_pixels} pixels differ (maximum {max_diff_pixels})"
                if exceeded_pixels
                else f"{differing}/{total_pixels} pixels differ ({ratio:.4%} > {effective_ratio:.4%})"
            )
            return VisualComparison(False, ratio, differing, total_pixels, detail, diff_png=diff_png)
        return VisualComparison(True, ratio, differing, total_pixels, f"{differing}/{total_pixels} pixels differ ({ratio:.4%} <= {effective_ratio:.4%})")

    tolerance = _effective_pixel_tolerance(pixel_tolerance, threshold)
    differing = 0
    for offset in range(0, len(apix), abpp):
        for channel in range(abpp):
            if abs(apix[offset + channel] - epix[offset + channel]) > tolerance:
                differing += 1
                break
    ratio = differing / total_pixels
    exceeded_pixels = max_diff_pixels is not None and differing > max_diff_pixels
    exceeded_ratio = ratio > effective_ratio
    if exceeded_pixels or exceeded_ratio:
        diff_png = _render_diff_png(apix, epix, aw, ah, abpp, tolerance)[1] if render_diff else None
        if exceeded_pixels:
            detail = f"{differing}/{total_pixels} pixels differ (maximum {max_diff_pixels})"
        else:
            detail = f"{differing}/{total_pixels} pixels differ ({ratio:.4%} > {effective_ratio:.4%})"
        return VisualComparison(False, ratio, differing, total_pixels, detail, diff_png=diff_png)
    detail = f"{differing}/{total_pixels} pixels differ ({ratio:.4%} <= {effective_ratio:.4%})"
    return VisualComparison(True, ratio, differing, total_pixels, detail)


def compare_png_bytes(
    actual: bytes,
    expected: bytes,
    *,
    max_diff_ratio: float | None = None,
    pixel_tolerance: int = 0,
    max_diff_pixels: int | None = None,
    threshold: float | None = None,
) -> tuple[bool, float, str]:
    """Compare two PNG images using pure-Python decoding from ``image.py``."""
    result = compare_png_with_diff(
        actual,
        expected,
        max_diff_ratio=max_diff_ratio,
        pixel_tolerance=pixel_tolerance,
        max_diff_pixels=max_diff_pixels,
        threshold=threshold,
        render_diff=False,
    )
    return result.matched, result.ratio, result.detail


def validate_tolerance(
    max_diff_ratio: float | None,
    pixel_tolerance: int,
    max_diff_pixels: int | None,
    *,
    threshold: float | None = None,
) -> None:
    if max_diff_ratio is not None and (
        type(max_diff_ratio) not in {int, float} or not math.isfinite(max_diff_ratio) or not 0.0 <= max_diff_ratio <= 1.0
    ):
        raise E2EError("INVALID_ARGUMENT", "max_diff_ratio must be between 0.0 and 1.0")
    if type(pixel_tolerance) is not int or not 0 <= pixel_tolerance <= 255:
        raise E2EError("INVALID_ARGUMENT", "pixel_tolerance must be an integer between 0 and 255")
    if max_diff_pixels is not None and (type(max_diff_pixels) is not int or max_diff_pixels < 0):
        raise E2EError("INVALID_ARGUMENT", "max_diff_pixels must be a non-negative integer")
    if threshold is not None and (
        type(threshold) not in {int, float} or not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0
    ):
        raise E2EError("INVALID_ARGUMENT", "threshold must be between 0.0 and 1.0")


def replace_baseline(path: Path, image: bytes) -> None:
    """Atomically write or replace a baseline PNG file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(image)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_visual_diff_artifacts(
    artifacts_dir: Path | None,
    stem: str,
    *,
    actual: bytes | None,
    expected: bytes | None = None,
    diff_png: bytes | None = None,
    diff_path: str | Path | None = None,
) -> dict[str, str]:
    """Write actual, expected, and diff PNG artifacts on a visual mismatch."""
    saved: dict[str, str] = {}
    if diff_path is not None and diff_png is not None:
        explicit = Path(diff_path)
        replace_baseline(explicit, diff_png)
        saved["diff"] = str(explicit)
    if artifacts_dir is None:
        return saved
    safe_stem = _SAFE_STEM.sub("_", stem).strip("._")[:64] or "screenshot"
    out_dir = artifacts_dir / "screenshots"
    for suffix, payload in (("actual", actual), ("expected", expected), ("diff", diff_png)):
        if payload is None:
            continue
        target = out_dir / f"{safe_stem}.{suffix}.png"
        replace_baseline(target, payload)
        saved.setdefault(suffix, str(target))
    return saved
