"""Output format constraints and offline checks for returned image bytes."""

from __future__ import annotations

import argparse
import re
import struct
import xml.etree.ElementTree as ET
import zlib


def normalize_output_format(fmt: str | None) -> str:
    if fmt is None:
        return "png"
    if not isinstance(fmt, str) or fmt.lower() not in ("png", "jpeg", "jpg", "webp", "svg", "gif"):
        raise ValueError("--output-format must be png, jpeg, jpg, webp, svg, or gif.")
    return "jpeg" if fmt.lower() == "jpg" else fmt.lower()


def output_extension(output_format: str) -> str:
    fmt = normalize_output_format(output_format)
    return ".jpg" if fmt == "jpeg" else f".{fmt}"


def _validate_size(size: str, gif: bool) -> None:
    if size == "auto":
        return
    if not isinstance(size, str) or not re.fullmatch(r"[1-9][0-9]{0,3}x[1-9][0-9]{0,3}", size):
        raise ValueError("--size must be auto or WIDTHxHEIGHT.")
    w, h = map(int, size.split("x"))
    if w % 16 or h % 16:
        raise ValueError("--size dimensions must be multiples of 16.")
    # GIF frame and total pixel budgets are model-specific, unlike still images.
    if not gif and (
        max(w, h) > 3840 or max(w, h) > 3 * min(w, h)
        or not 655_360 <= w * h <= 8_294_400
    ):
        raise ValueError("--size requires edges <= 3840, ratio 1:3 to 3:1 and 655360-8294400 pixels.")


def validate_format_args(args: argparse.Namespace) -> None:
    """Resolve streaming defaults after merging all CLI and per-job options."""
    fmt = args.output_format = normalize_output_format(args.output_format)
    mask, markup = getattr(args, "mask", None), getattr(args, "markup", None)
    if mask and markup:
        raise ValueError("--mask and --markup are mutually exclusive.")
    if args.background not in (None, "transparent", "opaque", "auto"):
        raise ValueError("--background must be transparent, opaque, or auto.")
    if args.background == "transparent" and fmt not in ("png", "webp"):
        raise ValueError("Transparent backgrounds require png or webp.")
    if args.output_compression is not None and fmt not in ("jpeg", "webp"):
        raise ValueError("--output-compression requires jpeg or webp.")
    if fmt == "svg" and args.n != 1:
        raise ValueError("SVG requires --n 1.")
    if fmt == "gif" and mask:
        raise ValueError("GIF does not support --mask.")
    for name, value, lo, hi in (
        ("frame-count", args.frame_count, 2, 16),
        ("frame-duration-ms", args.frame_duration_ms, 20, 2000),
    ):
        if value is None:
            continue
        if fmt != "gif":
            raise ValueError(f"--{name} requires GIF output.")
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError(f"--{name} must be an integer between {lo} and {hi}.")

    # Only enforce OpenAI's version-specific limits for recognized model IDs.
    model = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", args.model)
    modern = re.fullmatch(r"gpt-image-2\.[56]-(sunburst|flare)", model)
    if modern or model == "gpt-image-2":
        _validate_size(args.size, fmt == "gif")
        if args.quality not in ("auto", "low", "medium", "high", "xhigh", "max"):
            raise ValueError("--quality must be auto, low, medium, high, xhigh, or max.")
        if getattr(args, "input_fidelity", None) is not None:
            raise ValueError("Omit --input-fidelity for GPT Image 2 and later.")
        if not modern and (markup or args.quality in ("xhigh", "max")):
            raise ValueError("Markup and xhigh/max quality require GPT Image 2.5 or later.")
        if not model.startswith("gpt-image-2.6-") and (args.complexity or fmt in ("svg", "gif")):
            raise ValueError("Complexity, SVG, and GIF require GPT Image 2.6.")
    if args.stream is not None and type(args.stream) is not bool:
        raise ValueError("stream must be a boolean.")
    if fmt in ("gif", "svg"):
        if args.stream or args.partial_images is not None:
            raise ValueError(f"{fmt.upper()} does not support --stream or --partial-images.")
        args.stream = False
    elif args.stream is None:
        args.stream = True
    if not args.stream:
        args.partial_images = None
    elif args.partial_images is None:
        args.partial_images = 1


def png_validation_error(data: bytes) -> str | None:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "missing PNG signature"

    pos = 8
    seen_ihdr = False
    seen_idat = False
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        crc_end = chunk_end + 4
        if crc_end > len(data):
            return f"truncated PNG chunk {chunk_type.decode('latin1', errors='replace')}"

        expected_crc = struct.unpack(">I", data[chunk_end:crc_end])[0]
        actual_crc = zlib.crc32(chunk_type + data[chunk_start:chunk_end]) & 0xFFFFFFFF
        if expected_crc != actual_crc:
            return f"bad PNG CRC in chunk {chunk_type.decode('latin1', errors='replace')}"

        if chunk_type == b"IHDR":
            if seen_ihdr or pos != 8:
                return "invalid PNG IHDR position"
            seen_ihdr = True
        elif chunk_type == b"IDAT":
            seen_idat = True
        elif chunk_type == b"IEND":
            if not seen_ihdr or not seen_idat:
                return "PNG ended before image data"
            if crc_end != len(data):
                return "trailing bytes after PNG IEND"
            return None

        pos = crc_end

    return "missing PNG IEND"


def image_validation_error(data: bytes, output_format: str) -> str | None:
    fmt = normalize_output_format(output_format)
    if fmt == "svg":
        return _svg_error(data)
    if fmt == "gif":
        return _gif_error(data)
    if fmt == "png":
        return png_validation_error(data)
    if fmt == "jpeg":
        if not (data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")):
            return "invalid JPEG markers"
        return None
    if fmt == "webp":
        if not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
            return "invalid WebP signature"
        return None
    return None


def _gif_error(data: bytes) -> str | None:
    """Walk tables and GIF sub-blocks, without decoding the LZW pixel stream."""
    if len(data) < 14 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return "invalid GIF header"
    if 0 in struct.unpack_from("<HH", data, 6):
        return "invalid GIF dimensions"

    def table_size(flags: int) -> int:
        return (6 << (flags & 7)) if flags & 128 else 0

    pos = 13 + table_size(data[10])
    frames = 0
    while pos < len(data):
        block = data[pos]
        pos += 1
        if block == 0x3B:
            return None if frames and pos == len(data) else "invalid GIF trailer"
        if block == 0x21:  # extension label, followed by sub-blocks
            pos += 1
        elif block == 0x2C and pos + 9 <= len(data):
            if 0 in struct.unpack_from("<HH", data, pos + 4):
                return "invalid GIF frame dimensions"
            pos += 9 + table_size(data[pos + 8])
            if pos + 1 >= len(data) or not 2 <= data[pos] <= 8 or not data[pos + 1]:
                return "invalid GIF image data"
            pos += 1
            frames += 1
        else:
            return "invalid GIF block"
        while pos < len(data) and data[pos]:
            pos += 1 + data[pos]
        pos += 1
    return "missing GIF trailer"


_SVG_NS = "{http://www.w3.org/2000/svg}"
_SVG_ELEMENTS = frozenset("""
    svg title desc metadata defs style g symbol use path rect circle ellipse line polyline
    polygon text tspan textPath linearGradient radialGradient stop pattern clipPath mask marker
    filter feBlend feColorMatrix feComponentTransfer feComposite feConvolveMatrix feDiffuseLighting
    feDisplacementMap feDistantLight feDropShadow feFlood feFuncA feFuncB feFuncG feFuncR
    feGaussianBlur feMerge feMergeNode feMorphology feOffset fePointLight feSpecularLighting
    feSpotLight feTile feTurbulence
""".split())


def _svg_error(data: bytes) -> str | None:
    """Accept static UTF-8 vectors with document-local references only."""
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text or re.search(r"<!DOCTYPE|<!ENTITY|<\?(?!xml\s)", text, re.IGNORECASE):
            return "unsafe SVG document declaration"
        encoding = re.match(r"""<\?xml\s[^?]*\bencoding\s*=\s*["']([^"']+)""", text, re.I)
        if encoding and encoding[1].lower() != "utf-8":
            return "SVG encoding must be UTF-8"
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError, ValueError):
        return "invalid SVG XML"
    if root.tag not in ("svg", _SVG_NS + "svg"):
        return "missing SVG root"
    for node in root.iter():
        tag = node.tag.removeprefix(_SVG_NS)
        if tag not in _SVG_ELEMENTS:
            return "unsupported SVG element"
        for key, value in node.attrib.items():
            name = key.split("}")[-1].lower()
            if name.startswith("on") or name in ("base", "src"):
                return "unsafe SVG attribute"
            if name == "href" and not value.startswith("#"):
                return "external SVG reference"
        styles = list(node.attrib.values())
        if tag == "style":
            styles.append("".join(node.itertext()))
        for value in styles:
            # Permit gradients, filters and clips via url(#id), but no CSS imports or escapes.
            value = re.sub(r"""url\(\s*(['"]?)#[\w.:-]+\1\s*\)""", "", value, flags=re.I)
            if re.search(r"@|\\|/\*|(?:url|image|image-set|src|expression)\s*\(", value, re.I):
                return "unsafe SVG style"
    return None
