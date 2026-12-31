"""Boundary checks for image options and responses, without a live endpoint."""

from __future__ import annotations

import pytest

from imagegen_cli import DEFAULT_MODEL, build_parser
from imagegen_formats import image_validation_error, output_extension, validate_format_args


def options(**overrides):
    args = build_parser().parse_args(["generate", "--prompt", "test"])
    args.model = DEFAULT_MODEL
    vars(args).update(overrides)
    validate_format_args(args)
    return args


def test_normalize_still_image_options():
    args = options(output_format="JPG", output_compression=90, size="3840x2160", quality="max")
    assert (args.output_format, output_extension(args.output_format)) == ("jpeg", ".jpg")
    assert args.stream and args.partial_images == 1
    assert options(partial_images=0).partial_images == 0
    assert options(stream=False, partial_images=1).partial_images is None
    assert options(output_format="webp", background="transparent").stream


def test_custom_model_options_are_forwarded():
    args = options(model="vendor/custom", quality="hd", size="600x600", input_fidelity="high")
    assert (args.quality, args.size) == ("hd", "600x600")


@pytest.mark.parametrize("fmt", ["svg", "gif"])
def test_special_formats_are_nonstreaming(fmt):
    args = options(output_format=fmt)
    assert args.stream is False and args.partial_images is None
    assert output_extension(fmt) == "." + fmt
    for extra in [dict(stream=True), dict(partial_images=0), dict(output_compression=50)]:
        with pytest.raises(ValueError):
            options(output_format=fmt, **extra)


def test_gif_frames_have_separate_size_limits():
    for count, duration in ((2, 20), (16, 2000)):
        args = options(output_format="gif", size="256x256", frame_count=count, frame_duration_ms=duration)
        assert args.frame_count == count and args.frame_duration_ms == duration


@pytest.mark.parametrize("values", [
    dict(size="256x256"), dict(size="1024x1025"), dict(quality="hd"),
    dict(size="720x2880"), dict(size="3200x3200"), dict(size="4096x1536"), dict(size="large"),
    dict(background="unknown"), dict(output_format="jpg", background="transparent"),
    dict(output_format="bmp"), dict(output_compression=50), dict(output_format="svg", n=2),
    dict(frame_count=8), dict(frame_duration_ms=200), dict(output_format="gif", frame_count=17),
    dict(output_format="gif", frame_count=1), dict(output_format="gif", frame_count=4.5),
    dict(output_format="gif", frame_duration_ms=19), dict(output_format="gif", frame_duration_ms=2001),
    dict(output_format="gif", mask="mask.png"), dict(output_format="gif", size="130x128"),
    dict(mask="mask.png", markup="overlay.png"), dict(input_fidelity="high"),
    dict(model="gpt-image-2", markup="overlay.png"), dict(model="gpt-image-2-2026-04-21", quality="max"),
    dict(model="gpt-image-2.5-flare-2026-09-08", complexity="low"),
])
def test_invalid_parameters_are_rejected_before_execution(values):
    with pytest.raises(ValueError):
        options(**values)


def test_static_svg_supports_local_vector_references():
    svg = b"""<?xml version="1.0" encoding="UTF-8"?>
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 50 50">
          <defs><linearGradient id="c"><stop offset="0" stop-color="red"/></linearGradient></defs>
          <style>.line { stroke: url('#c'); }</style>
          <path id="p" class="line" d="M0 0L12 20" fill="url(#c)"/>
          <use href="#p"/>
        </svg>"""
    assert image_validation_error(svg, "svg") is None


@pytest.mark.parametrize("data", [
    b"<svg>", b"<html/>", b'\xff', b'<!DOCTYPE svg><svg/>', "<svg/>".encode("utf-16-le"),
    b'<?xml version="1.0" encoding="iso-8859-1"?><svg/>',
    b'<?xml-stylesheet href="test.css"?><svg/>', b'<svg onload="load()"/>',
    b'<svg><script/></svg>', b'<svg><foreignObject/></svg>',
    b'<svg><image href="data:image/png;base64,abc"/></svg>',
    b'<svg xmlns:xlink="http://www.w3.org/1999/xlink"><use xlink:href="remote.svg#b"/></svg>',
    b'<svg><path fill="url(https://example.invalid/gradient)"/></svg>',
    b'<svg><style>@import "remote.css";</style></svg>',
])
def test_malformed_or_active_svg_is_rejected(data):
    assert image_validation_error(data, "svg")


def test_gif_block_validation():
    # Two one-pixel frames and a comment extension whose payload includes a trailer byte.
    header = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
    frame = b",\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00"
    gif = header + b"!\xfe\x01;\x00" + frame * 2 + b";"
    assert image_validation_error(gif, "gif") is None
    for bad in (gif[:10], gif[:-1], gif[:-4] + b";", gif + b"junk", header + b";"):
        assert image_validation_error(bad, "gif")
