"""
Minimal 8-bit RGB PNG encoding and downsampling (stdlib only).
"""

import struct
import zlib


def _check_rgb(width: int, height: int, rgb: bytes) -> None:
    if width < 1 or height < 1:
        raise ValueError(f"Image dimensions must be positive, got {width}x{height}")
    expected = width * height * 3
    if len(rgb) != expected:
        raise ValueError(
            f"RGB buffer is {len(rgb)} bytes, expected {expected} for {width}x{height}"
        )


def _chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def encode_rgb_png(width: int, height: int, rgb: bytes) -> bytes:
    """Encode packed 8-bit RGB pixels as a PNG. ``ValueError`` on a wrong buffer length."""
    _check_rgb(width, height, rgb)
    # Bit depth 8, colour type 2 (truecolour), no interlace.
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    stride = width * 3
    # Each scanline is prefixed with filter byte 0.
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def downsample_rgb(
    width: int, height: int, rgb: bytes, max_width: int, max_height: int
) -> tuple[int, int, bytes]:
    """
    Nearest-neighbour downsample into ``max_width`` x ``max_height``, keeping aspect ratio.

    An image that already fits is returned unchanged; nothing is ever upscaled.
    """
    _check_rgb(width, height, rgb)
    if max_width < 1 or max_height < 1:
        raise ValueError(f"Maximum size must be positive, got {max_width}x{max_height}")
    if width <= max_width and height <= max_height:
        return width, height, rgb

    scale = min(max_width / width, max_height / height)
    new_width = max(1, int(width * scale))
    new_height = max(1, int(height * scale))
    columns = [x * width // new_width * 3 for x in range(new_width)]
    out = bytearray()
    for y in range(new_height):
        row = (y * height // new_height) * width * 3
        for column in columns:
            out += rgb[row + column:row + column + 3]
    return new_width, new_height, bytes(out)
