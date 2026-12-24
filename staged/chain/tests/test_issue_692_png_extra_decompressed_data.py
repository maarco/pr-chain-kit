"""PNG image data must match the scanlines declared by its dimensions."""

import importlib.util
import struct
import tempfile
import zlib
from pathlib import Path

quality_path = Path(__file__).resolve().parents[1] / "screenshot_quality.py"
quality_spec = importlib.util.spec_from_file_location("screenshot_quality_issue_692", quality_path)
quality = importlib.util.module_from_spec(quality_spec)
quality_spec.loader.exec_module(quality)


def png_with_raw_data(raw):
    def chunk(kind, payload):
        checksum = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", 2, 3, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_extra_decompressed_scanline_data_returns_zero():
    raw = b"".join(b"\0" + bytes(range(start, start + 6)) for start in (1, 7, 13))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "extra-data.png"
        path.write_bytes(png_with_raw_data(raw + b"\0" * 1_000_000))
        assert quality.screenshot_color_count(path) == 0, "extra decompressed image data must make a PNG unreadable"


def test_exact_decompressed_scanline_data_still_counts_colors():
    raw = b"".join(b"\0" + bytes(range(start, start + 6)) for start in (1, 7, 13))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "exact-data.png"
        path.write_bytes(png_with_raw_data(raw))
        assert quality.screenshot_color_count(path) == 5, "a valid PNG with exact scanline data must remain usable"


if __name__ == "__main__":
    test_extra_decompressed_scanline_data_returns_zero()
    test_exact_decompressed_scanline_data_still_counts_colors()
