"""A grayscale PNG's tRNS sample is fully transparent and must not count as visible."""

import importlib.util
import struct
import tempfile
import zlib
from pathlib import Path

quality_path = Path(__file__).resolve().parents[1] / "screenshot_quality.py"
quality_spec = importlib.util.spec_from_file_location("screenshot_quality_issue_805", quality_path)
quality = importlib.util.module_from_spec(quality_spec)
quality_spec.loader.exec_module(quality)


def grayscale_png(values, transparent=None):
    def chunk(kind, payload):
        checksum = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", len(values), 1, 8, 0, 0, 0, 0)
    transparency = chunk(b"tRNS", struct.pack(">H", transparent)) if transparent is not None else b""
    image_data = chunk(b"IDAT", zlib.compress(b"\0" + bytes(values)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + transparency
            + image_data + chunk(b"IEND", b""))


def test_transparent_grayscale_sample_is_not_counted_as_visible():
    with tempfile.TemporaryDirectory() as directory:
        shots = Path(directory)
        path = shots / "transparent-gray.png"
        path.write_bytes(grayscale_png((16, 48, 80, 112, 144), transparent=144))

        assert quality.screenshot_color_count(path) == 4, "the tRNS grayscale sample is transparent"
        assert quality.screenshot_problems(shots) == {
            path.name: quality.BLANK_REASON
        }, "four visible colors must fail the five-color screenshot threshold"


def test_nonmatching_transparent_grayscale_sample_preserves_all_colors():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "opaque-gray.png"
        path.write_bytes(grayscale_png((16, 48, 80, 112, 144), transparent=160))

        assert quality.screenshot_color_count(path) == 5, "only the matching tRNS sample is transparent"


if __name__ == "__main__":
    test_transparent_grayscale_sample_is_not_counted_as_visible()
    test_nonmatching_transparent_grayscale_sample_preserves_all_colors()
