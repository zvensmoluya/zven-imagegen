"""Offline CLI surface and prompt construction for the image skill."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


MODEL_ALIASES = {
    "sunburst": "gpt-image-2.6-sunburst",
    "flare": "gpt-image-2.6-flare",
}
DEFAULT_MODEL = MODEL_ALIASES["sunburst"]
DEFAULT_OUTPUT_PATH = "output/imagegen/output.png"
SVG_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
PROMPT_FIELDS = {
    "use_case": "Use case",
    "scene": "Scene",
    "subject": "Subject",
    "style": "Style",
    "composition": "Composition",
    "lighting": "Lighting",
    "palette": "Palette",
    "materials": "Materials",
    "text": "Exact text",
    "constraints": "Preserve",
    "negative": "Avoid",
}


def api_error_hint(exc: BaseException) -> str:
    """Explain common provider failures without echoing signed URLs or secrets."""
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        return type(exc).__name__
    detail = f"HTTP {status}"
    param = getattr(exc, "param", None)
    if param == "svg.model":
        return f"{detail}. Check --svg-model / IMAGEGEN_SVG_MODEL for this project."
    if param in ("model", "quality", "complexity", "size", "background", "output_format",
                 "markup", "mask", "stream", "frame_count", "frame_duration_ms"):
        return f"{detail}. Check --{param.replace('_', '-')} and model support."
    hint = {
        400: "Check the requested model and parameter combination.",
        401: "Check the image API credentials.",
        403: "Check project permissions for the requested feature.",
        404: "Check the endpoint and model ID with models --remote.",
        429: "Check quota and rate limits before retrying.",
    }.get(status)
    return f"{detail}. {hint}" if hint else detail


def select_model(args: argparse.Namespace, config: dict[str, str]) -> tuple[str, str]:
    """Keep suggestions from an agent below the user's persistent preference."""
    choices = (
        ("explicit", getattr(args, "model", None)),
        ("environment", os.getenv("IMAGEGEN_MODEL")),
        ("project", config.get("IMAGEGEN_MODEL")),
        ("suggested", getattr(args, "prefer_model", None)),
        ("default", DEFAULT_MODEL),
    )
    for source, value in choices:
        if value is not None:
            name = value.strip()
            if not name or any(not c.isprintable() for c in name):
                raise ValueError("Expected a non-empty model ID.")
            return MODEL_ALIASES.get(name.lower(), name), source
    raise AssertionError("Missing default model")


def read_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file and args.prompt:
        raise ValueError("Choose --prompt or --prompt-file.")
    text = Path(args.prompt_file).read_text(encoding="utf-8-sig") if args.prompt_file else args.prompt
    if not text or not text.strip():
        raise ValueError("Provide a non-empty --prompt or --prompt-file.")
    prompt = text.strip()
    if args.augment is False:
        return prompt
    fields = []
    for key, label in PROMPT_FIELDS.items():
        value = getattr(args, key, None)
        if value:
            fields.append(f"{label}: {value}")
    if not fields and not args.augment:
        return prompt
    return "\n".join([f"Request: {prompt}", *fields])


def add_common_args(parser: argparse.ArgumentParser, *, batch: bool = False) -> None:
    model = parser.add_argument_group("model and rendering")
    model.add_argument("--model", help="Explicit ID or alias (sunburst, flare). Overrides IMAGEGEN_MODEL.")
    model.add_argument("--prefer-model", help="Agent suggestion, used only if no model is configured.")
    model.add_argument("--n", type=int, default=1, help="Variants of one prompt (1-10).")
    model.add_argument("--size", default="auto", help="auto or WIDTHxHEIGHT")
    model.add_argument("--quality", default="medium", help="auto, low, medium, high, xhigh or max")
    model.add_argument("--complexity", choices=("low", "medium", "high"), help="Planning effort on 2.6.")
    model.add_argument("--background", help="auto, transparent or opaque")
    model.add_argument("--moderation")
    model.add_argument("--output-format", default="png", help="png, jpeg, jpg, webp, svg or gif")
    model.add_argument("--svg-model", help="Separate SVG author model if required by your endpoint.")
    model.add_argument("--svg-effort", choices=SVG_EFFORTS)
    model.add_argument("--output-compression", type=int, help="JPEG or WebP only (0-100).")
    model.add_argument("--frame-count", type=int, help="GIF only, 2-16.")
    model.add_argument("--frame-duration-ms", type=int, help="GIF only, 20-2000.")

    prompt = parser.add_argument_group("prompt and optional creative brief")
    if not batch:
        parser.add_argument("--save-state", action="store_true",
                            help="Save edit state beside the output if returned. Disables streaming.")
        source = prompt.add_mutually_exclusive_group()
        source.add_argument("--prompt")
        source.add_argument("--prompt-file")
    prompt.add_argument("--augment", action=argparse.BooleanOptionalAction,
                        help="Structure the brief, or use --no-augment to send only the prompt.")
    for field in PROMPT_FIELDS:
        prompt.add_argument("--" + field.replace("_", "-"))

    output = parser.add_argument_group("streaming and files")
    output.add_argument("--stream", action=argparse.BooleanOptionalAction,
                        help="On by default for raster stills. Use --no-stream to disable.")
    output.add_argument("--partial-images", type=int, help="0-3 previews, default 1 when streaming.")
    output.add_argument("--preview-dir", help="Save valid intermediate previews in this directory.")
    output.add_argument("--no-retry", action="store_true",
                        help="Avoid a second billable request if the stream is unusable.")
    target = output.add_mutually_exclusive_group()
    target.add_argument("--out", default=DEFAULT_OUTPUT_PATH)
    target.add_argument("--out-dir")
    output.add_argument("--downscale-max-dim", type=int, help="Also save a smaller raster copy.")
    output.add_argument("--downscale-suffix", default="-web")
    output.add_argument("--force", action="store_true", help="Allow replacement of existing outputs.")
    output.add_argument("--dry-run", action="store_true", help="Show the plan without calling the API.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Use a dedicated OpenAI-compatible image endpoint.",
                                     allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    models = sub.add_parser("models", allow_abbrev=False, help="Show the effective default and aliases offline.")
    models.add_argument("--remote", action="store_true", help="Also query the configured /models endpoint.")
    generate = sub.add_parser("generate", allow_abbrev=False, help="Generate an image or variants.")
    add_common_args(generate)
    edit = sub.add_parser("edit", allow_abbrev=False, help="Edit an image or compose from references.")
    add_common_args(edit)
    edit.add_argument("--image", action="append", required=True, help="Repeat for multiple inputs.")
    guide = edit.add_mutually_exclusive_group()
    guide.add_argument("--mask")
    guide.add_argument("--markup", help="Transparent PNG annotation overlay for the first input.")
    edit.add_argument("--input-fidelity")
    edit.add_argument("--continue-edit", action="store_true",
                      help="Load saved edit state for the first input. Disables streaming.")
    batch = sub.add_parser("generate-batch", allow_abbrev=False, help="Generate one job per JSONL line.")
    add_common_args(batch, batch=True)
    batch.add_argument("--input", required=True)
    batch.add_argument("--jobs", "--concurrency", type=int, default=1, help="Parallel jobs (1-8).")
    batch.add_argument("--resume", action="store_true", help="Skip complete, validated output sets.")
    batch.add_argument("--fail-fast", action="store_true", help="Stop scheduling jobs on failure.")
    return parser
