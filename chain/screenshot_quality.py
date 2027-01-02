"""Small PNG quality checks shared by the UI shooter and review gate."""

import struct
import zlib
from pathlib import Path

# Bit depths the PNG spec allows for each color type (0 gray, 2 RGB, 3 palette, 4 gray+alpha, 6 RGBA).
VALID_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
# Adam7 passes as (x start, y start, x step, y step). A pass with no pixels has no scanlines and no filter bytes.
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
BLANK_REASON = "blank or unreadable"
UNCHECKED_REASON = "screenshot format not checkable (16-bit or interlaced PNG); re-shoot as an 8-bit non-interlaced PNG"
IDENTICAL_THEME_REASON = "dark and light screenshots are identical"


def expected_data_size(width, height, bits_per_pixel, interlace):
    """Bytes the decompressed data must hold: a filter byte per scanline plus packed pixels, one set per Adam7 pass."""
    passes = ADAM7 if interlace else ((0, 0, 1, 1),)
    total = 0
    for x0, y0, dx, dy in passes:
        pass_width = (max(0, width - x0) + dx - 1) // dx
        pass_height = (max(0, height - y0) + dy - 1) // dy
        if pass_width and pass_height:
            total += pass_height * (1 + (pass_width * bits_per_pixel + 7) // 8)
    return total


def screenshot_color_count(path, limit=5):
    """Count visible colors, stopping at limit. 0 for a malformed, truncated or blank PNG; None for a valid PNG this reader
    does not decode (bit depth other than 8, or Adam7 interlace). Callers must treat None as not acceptable evidence."""
    try:
        data = Path(path).read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return 0
        width = height = bit_depth = color_type = None
        palette = transparency = None
        image_data = bytearray()
        seen_ihdr = seen_idat = seen_iend = idat_ended = False
        offset = 8
        while offset + 12 <= len(data):
            length = struct.unpack_from(">I", data, offset)[0]
            end = offset + 8 + length
            if end + 4 > len(data):
                return 0
            kind = data[offset + 4:offset + 8]
            content = data[offset + 8:end]
            expected_crc = struct.unpack_from(">I", data, end)[0]
            actual_crc = zlib.crc32(data[offset + 4:end]) & 0xFFFFFFFF
            if (offset == 8 and kind != b"IHDR") or actual_crc != expected_crc:
                return 0
            if seen_idat and kind != b"IDAT":
                idat_ended = True
            if kind == b"IHDR":
                if seen_ihdr or offset != 8 or len(content) != 13:
                    return 0
                seen_ihdr = True
                width, height, bit_depth, color_type, compression, method, interlace = struct.unpack(
                    ">IIBBBBB", content
                )
                if compression or method or interlace > 1:
                    return 0
            elif kind == b"PLTE":
                if (not seen_ihdr or seen_idat or palette is not None or not 3 <= len(content) <= 768
                        or len(content) % 3):
                    return 0
                palette = content
            elif kind == b"tRNS":
                if not seen_ihdr or seen_idat or transparency is not None:
                    return 0
                transparency = content
            elif kind == b"IDAT":
                if not seen_ihdr or idat_ended:
                    return 0
                seen_idat = True
                image_data.extend(content)
            elif kind == b"IEND":
                if not seen_ihdr or not seen_idat or content or end + 4 != len(data):
                    return 0
                seen_iend = True
                offset = end + 4
                break
            elif not (kind[0] & 0x20):
                return 0
            offset = end + 4

        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
        if (not seen_iend or not width or not height or width * height > 50_000_000
                or bit_depth not in VALID_DEPTHS.get(color_type, ()) or channels is None or not image_data):
            return 0
        expected_size = expected_data_size(width, height, channels * bit_depth, interlace)
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(image_data, expected_size + 1)
        if (len(raw) != expected_size or decompressor.unconsumed_tail or not decompressor.eof
                or decompressor.unused_data):
            return 0
        if bit_depth != 8 or interlace:
            # ponytail: 16-bit, 1/2/4-bit and Adam7 PNGs are not decoded, so they come back None and callers hold them; decode them if the shooter has to produce them
            return None
        row_size = width * channels

        colors = set()
        previous = bytearray(row_size)
        cursor = 0
        for _ in range(height):
            filter_type = raw[cursor]
            row = bytearray(raw[cursor + 1:cursor + 1 + row_size])
            cursor += row_size + 1
            if filter_type:
                for index in range(row_size):
                    left = row[index - channels] if index >= channels else 0
                    above = previous[index]
                    upper_left = previous[index - channels] if index >= channels else 0
                    if filter_type == 1:
                        predictor = left
                    elif filter_type == 2:
                        predictor = above
                    elif filter_type == 3:
                        predictor = (left + above) // 2
                    elif filter_type == 4:
                        estimate = left + above - upper_left
                        left_distance = abs(estimate - left)
                        above_distance = abs(estimate - above)
                        corner_distance = abs(estimate - upper_left)
                        predictor = (left if left_distance <= above_distance and left_distance <= corner_distance
                                     else above if above_distance <= corner_distance else upper_left)
                    else:
                        return 0
                    row[index] = (row[index] + predictor) & 255

            for index in range(0, row_size, channels):
                if color_type == 0:
                    gray = row[index]
                    if transparency and len(transparency) == 2 and gray == struct.unpack(">H", transparency)[0]:
                        continue
                    color = (gray, gray, gray)
                elif color_type == 2:
                    color = tuple(row[index:index + 3])
                    if transparency and len(transparency) == 6 and color == tuple(
                            struct.unpack(">HHH", transparency)):
                        continue
                elif color_type == 3:
                    palette_index = row[index]
                    palette_offset = palette_index * 3
                    if palette is None or palette_offset + 2 >= len(palette):
                        return 0
                    alpha = transparency[palette_index] if transparency and palette_index < len(transparency) else 255
                    if alpha == 0:
                        continue
                    color = (*palette[palette_offset:palette_offset + 3], alpha)
                elif color_type == 4:
                    gray, alpha = row[index:index + 2]
                    if alpha == 0:
                        continue
                    color = (gray, gray, gray, alpha)
                else:
                    color = tuple(row[index:index + 4])
                    if color[3] == 0:
                        continue
                if len(color) == 4:
                    alpha = color[3]
                    color = tuple((channel * alpha + 255 * (255 - alpha) + 127) // 255
                                  for channel in color[:3])
                if len(colors) < limit:
                    colors.add(color)
            previous = row
        return len(colors)
    except (OSError, ValueError, struct.error, zlib.error):
        return 0


def screenshot_problems(shots):
    """Map each PNG name that cannot pass as evidence to its reason. None (a valid PNG this reader cannot decode) is never
    blank and never accepted: it gets UNCHECKED_REASON, so the gate and the review hold it. Identical dark/light pairs
    also fail because they do not show that both themes were reviewed."""
    problems = {}
    paths = sorted(Path(shots).glob("*.png"))
    for path in paths:
        count = screenshot_color_count(path)
        if count is None:
            problems[path.name] = UNCHECKED_REASON
        elif count < 5:
            problems[path.name] = BLANK_REASON
    for dark in paths:
        if not dark.name.endswith("-dark.png"):
            continue
        light = dark.with_name(dark.name[:-len("-dark.png")] + "-light.png")
        if not light.is_file():
            continue
        try:
            identical = dark.read_bytes() == light.read_bytes()
        except OSError:
            continue
        if identical:
            problems.setdefault(dark.name, IDENTICAL_THEME_REASON)
            problems.setdefault(light.name, IDENTICAL_THEME_REASON)
    return problems


def describe_problems(problems):
    return "; ".join(f"{name}: {reason}" for name, reason in problems.items())


def blank_screenshots(shots):
    """Return PNG names with fewer than five visible colors or an unreadable image. An unknown (None) image is not blank."""
    return [name for name, reason in screenshot_problems(shots).items() if reason == BLANK_REASON]
