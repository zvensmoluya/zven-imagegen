#!/usr/bin/env python3
"""Streamed image-generation helper for Codex projects.

The helper keeps image endpoint settings separate from normal Codex/OpenAI
credentials and emits progress as streaming image events arrive.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import sys
import time
import urllib.request
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Iterable, NamedTuple

from imagegen_batch import run_batch
from imagegen_cli import MODEL_ALIASES, SVG_EFFORTS, api_error_hint, build_parser, read_prompt, select_model
from imagegen_formats import (
    image_validation_error,
    normalize_output_format,
    output_extension,
    validate_format_args,
)
from imagegen_state import load_state, save_state, state_path
from invoke_imagegen import find_project_env_file as find_env_file, normalize_base_url, parse_dotenv


DEFAULT_OUTPUT_FORMAT = "png"
IMAGE_FIELDS = ("b64_json", "partial_image_b64", "image_b64")
OUTPUT_INDEX_FIELDS = ("image_index", "output_index", "index")
DATA_URI_RE = re.compile(r"^data:[^,]+;base64,", re.IGNORECASE)
BASE64_SPACE_RE = re.compile(r"\s+")
HTTP_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


class StreamOutcome(NamedTuple):
    images: list[str]
    completed: bool
    saw_events: bool
    error: Exception | None
    used_direct_response: bool


def die(message: str, code: int = 1) -> None:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(code)


def warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


def import_openai():
    try:
        from openai import OpenAI
    except ImportError as exc:
        die("Missing dependency: install with `pip install openai`.")
        raise exc
    return OpenAI


def resolve_imagegen_config() -> tuple[str, str | None, Path | None]:
    env_file = find_env_file(Path.cwd())
    file_values = parse_dotenv(env_file)

    api_key = os.getenv("IMAGEGEN_OPENAI_API_KEY") or file_values.get(
        "IMAGEGEN_OPENAI_API_KEY"
    )
    base_url = os.getenv("IMAGEGEN_OPENAI_BASE_URL") or file_values.get(
        "IMAGEGEN_OPENAI_BASE_URL"
    )

    if not api_key or not normalize_base_url(base_url):
        die("Set both IMAGEGEN_OPENAI_API_KEY and IMAGEGEN_OPENAI_BASE_URL.")

    return api_key, normalize_base_url(base_url), env_file


def slugify(value: str, fallback: str = "image") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", value.strip().lower()).strip("-")
    return (slug or fallback)[:80]


def with_format_suffix(path: Path, output_format: str) -> Path:
    return path.with_suffix(output_extension(output_format))


def build_output_paths(
    *,
    out: str,
    out_dir: str | None,
    output_format: str,
    n: int,
    prompt: str,
    index: int | None = None,
) -> list[Path]:
    if out_dir:
        base = Path(out_dir)
        prefix = f"{index:03d}-" if index is not None else ""
        stem = prefix + slugify(prompt)
        paths = [base / f"{stem}{output_extension(output_format)}"]
    else:
        paths = [with_format_suffix(Path(out), output_format)]

    if n == 1:
        return paths

    base_path = paths[0]
    suffix = base_path.suffix
    return [
        base_path.with_name(f"{base_path.stem}-{i + 1:02d}{suffix}") for i in range(n)
    ]


def align_output_paths(paths: list[Path], count: int) -> list[Path]:
    if count == len(paths):
        return paths
    if len(paths) != 1 or count < 1:
        die(f"Expected {len(paths)} image(s), got {count}.")

    base_path = paths[0]
    return [
        base_path.with_name(f"{base_path.stem}-{i + 1:02d}{base_path.suffix}")
        for i in range(count)
    ]


def check_outputs(paths: list[Path], force: bool) -> None:
    for path in paths:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Output must be a regular file: {path}")
        if path.exists() and not force:
            raise ValueError(f"Refusing to overwrite {path}. Choose another name or use --force.")
        if any(p.exists() and not p.is_dir() for p in path.parents):
            raise ValueError(f"Output parent is not a directory: {path}")


def validate_file(path: Path, fmt: str) -> bool:
    return image_validation_error(path.read_bytes(), fmt) is None


def normalize_image_payload(value: str) -> str:
    payload = DATA_URI_RE.sub("", value.strip(), count=1)
    return BASE64_SPACE_RE.sub("", payload)


def decode_image(b64_json: str, output_format: str) -> bytes:
    if HTTP_URL_RE.match(b64_json.strip()):
        with urllib.request.urlopen(b64_json.strip(), timeout=120) as response:
            data = response.read()
        error = image_validation_error(data, output_format)
        if error:
            die(f"Downloaded {output_format} image is invalid: {error}.")
        return data

    try:
        data = base64.b64decode(normalize_image_payload(b64_json), validate=True)
    except (ValueError, binascii.Error) as exc:
        die(f"Invalid base64 image data: {exc}")

    error = image_validation_error(data, output_format)
    if error:
        die(f"Invalid {output_format} image data: {error}.")
    return data


def images_are_valid(images: Iterable[str], output_format: str) -> bool:
    seen = False
    for image in images:
        seen = True
        if HTTP_URL_RE.match(image.strip()):
            continue  # Download only once, when writing the result.
        try:
            data = base64.b64decode(normalize_image_payload(image), validate=True)
        except (ValueError, binascii.Error):
            return False
        if image_validation_error(data, output_format):
            return False
    return seen


def save_file(path: Path, data: bytes, force: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not force:
        with path.open("xb") as target:
            target.write(data)
    else:
        target = NamedTemporaryFile(dir=path.parent, delete=False)
        temp = Path(target.name)
        try:
            with target:
                target.write(data)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    print(f"Wrote {path}", file=sys.stderr)


def write_images(
    images: Iterable[str],
    paths: list[Path],
    *,
    force: bool,
    output_format: str = DEFAULT_OUTPUT_FORMAT,
    downscale: int | None = None,
    copies: list[Path] | None = None,
) -> None:
    encoded_images = list(images)
    paths = align_output_paths(paths, len(encoded_images))
    check_outputs(paths + (copies or []), force)
    # Decode the complete set first so one bad candidate cannot corrupt a good file.
    decoded = [decode_image(image, output_format) for image in encoded_images]
    if downscale and copies:
        from PIL import Image

        for data in decoded[:]:
            with Image.open(BytesIO(data)) as source:
                source.thumbnail((downscale, downscale), Image.Resampling.LANCZOS)
                buf = BytesIO()
                source.save(buf, format=output_format.upper())
                decoded.append(buf.getvalue())
    for path, data in zip(paths + (copies or []), decoded, strict=True):
        save_file(path, data, force)


def event_type(event: Any) -> str:
    if isinstance(event, dict):
        value = event.get("type", "")
    elif hasattr(event, "type"):
        value = event.type
    else:
        value = ""
    if value is None:
        return ""
    return str(value)


def event_to_plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [event_to_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: event_to_plain(item) for key, item in value.items()}
    if hasattr(value, "to_dict"):
        try:
            return event_to_plain(value.to_dict(exclude_unset=False))
        except TypeError:
            return event_to_plain(value.to_dict())
    if hasattr(value, "model_dump"):
        try:
            return event_to_plain(value.model_dump(exclude_unset=False))
        except TypeError:
            return event_to_plain(value.model_dump())
    return value


def event_value(event: Any, name: str, default: Any = None) -> Any:
    plain = event_to_plain(event)
    if isinstance(plain, dict) and name in plain:
        return plain.get(name, default)
    if isinstance(event, dict):
        return event.get(name, default)
    return getattr(event, name, default)


def collect_b64_images(value: Any) -> list[str]:
    value = event_to_plain(value)

    if value is None:
        return []
    if isinstance(value, str):
        if DATA_URI_RE.match(value.strip()) or HTTP_URL_RE.match(value.strip()):
            return [value]
        return []
    if isinstance(value, list):
        images: list[str] = []
        for item in value:
            images.extend(collect_b64_images(item))
        return images
    if isinstance(value, dict):
        images = []
        for field in IMAGE_FIELDS:
            if isinstance(value.get(field), str):
                images.append(value[field])
        url = value.get("url")
        if isinstance(url, str) and (
            DATA_URI_RE.match(url.strip()) or HTTP_URL_RE.match(url.strip())
        ):
            images.append(url)
        if "data" in value:
            images.extend(collect_b64_images(value["data"]))
        return images

    images = []
    for field in IMAGE_FIELDS:
        item = getattr(value, field, None)
        if isinstance(item, str):
            images.append(item)
    data = getattr(value, "data", None)
    if data is not None:
        images.extend(collect_b64_images(data))
    return images


def event_output_index(event: Any) -> int | None:
    for field in OUTPUT_INDEX_FIELDS:
        value = event_value(event, field)
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    return None


def response_content_type(response: Any) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    try:
        value = headers.get("content-type", "")
    except Exception:
        return ""
    return str(value or "")


def close_stream(stream: Any) -> None:
    closer = getattr(stream, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


def direct_response_images(stream: Any, *, label: str, output_format: str) -> list[str] | None:
    response = getattr(stream, "response", None)
    content_type = response_content_type(response).split(";", 1)[0].lower()
    if not response or not content_type or "text/event-stream" in content_type:
        return None

    print(
        f"{label} provider returned {content_type}; reading the final response body directly.",
        file=sys.stderr,
        flush=True,
    )
    body = response.read()
    if not body.strip():
        return []
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        warn(f"{label} provider returned a non-SSE response that was not valid JSON.")
        return []
    if isinstance(payload, dict) and payload.get("error"):
        raise ValueError("Provider returned an error response. No automatic retry.")
    return response_images(payload, output_format)


Preview = Callable[[int, int, str], None]


def consume_stream_outcome(
    stream: Iterable[Any], *, label: str, preview: Preview | None = None
) -> StreamOutcome:
    images: list[str] = []
    partial_images: list[str] = []
    partial_images_by_output: dict[int, str] = {}
    sequence = 0
    saw_events = False
    completed = False
    error: Exception | None = None
    try:
        for event in stream:
            saw_events = True
            kind = event_type(event)
            if kind == "error" or kind.endswith((".error", ".failed")) or event_value(event, "error"):
                die("Provider reported an image error. No automatic retry.")
            event_images = collect_b64_images(event)
            is_partial = kind.endswith(".partial_image") or (
                bool(event_images) and not kind.endswith(".completed")
            )
            if is_partial:
                partial_index = event_value(event, "partial_image_index", "?")
                output_index = event_output_index(event)
                if preview:
                    for offset, partial in enumerate(event_images):
                        preview((output_index or 0) + offset, sequence, partial)
                    sequence += 1
                if output_index is None:
                    partial_images = event_images[-1:] or partial_images
                else:
                    for offset, partial in enumerate(event_images):
                        partial_images_by_output[output_index + offset] = partial
                print(f"{label} partial image {partial_index} received", file=sys.stderr, flush=True)
            elif kind.endswith(".completed"):
                completed = True
                images.extend(event_images)
                usage = event_value(event, "usage")
                usage_text = ""
                if usage is not None:
                    total_tokens = event_value(usage, "total_tokens")
                    if total_tokens is not None:
                        usage_text = f", total_tokens={total_tokens}"
                print(f"{label} completed{usage_text}", file=sys.stderr, flush=True)
            elif kind:
                print(f"{label} event {kind}", file=sys.stderr, flush=True)
    except Exception as exc:
        if getattr(exc, "status_code", None) or type(exc).__name__ == "APIError":
            raise
        error = exc
        warn(f"{label} stream interrupted ({type(exc).__name__}).")
    if not images:
        if partial_images_by_output:
            images = [
                partial_images_by_output[index]
                for index in sorted(partial_images_by_output)
            ]
        elif partial_images:
            images = [partial_images[-1]]
        if images:
            if error is None:
                warn(
                    "Stream ended without a completed event; using the latest partial "
                    "image as a candidate output."
                )
            else:
                warn(
                    "Stream was interrupted before a completed event; using the latest "
                    "partial image as a candidate output."
                )
    if not saw_events and not images and error is None:
        warn(f"{label} stream returned no events.")
    return StreamOutcome(
        images=images,
        completed=completed,
        saw_events=saw_events,
        error=error,
        used_direct_response=False,
    )


def consume_stream(stream: Iterable[Any], *, label: str) -> list[str]:
    return consume_stream_outcome(stream, label=label).images


def read_stream_outcome(
    stream: Any, *, label: str, output_format: str, preview: Preview | None = None
) -> StreamOutcome:
    try:
        images = direct_response_images(stream, label=label, output_format=output_format)
        if images is not None:
            return StreamOutcome(
                images=images,
                completed=bool(images),
                saw_events=False,
                error=None,
                used_direct_response=True,
            )
        return consume_stream_outcome(stream, label=label, preview=preview)
    finally:
        close_stream(stream)


def item_image_candidates(item: Any) -> list[str]:
    value = event_to_plain(item)
    if not isinstance(value, dict):
        return collect_b64_images(value)

    candidates: list[str] = []
    for field in IMAGE_FIELDS:
        image = value.get(field)
        if isinstance(image, str):
            candidates.append(image)
    url = value.get("url")
    if isinstance(url, str) and (
        DATA_URI_RE.match(url.strip()) or HTTP_URL_RE.match(url.strip())
    ):
        candidates.append(url)
    return candidates


def choose_image_candidate(item: Any, output_format: str) -> str | None:
    for candidate in item_image_candidates(item):
        if images_are_valid([candidate], output_format):
            return candidate
    return None


def response_images(result: Any, output_format: str) -> list[str]:
    value = event_to_plain(result)
    if isinstance(value, dict) and isinstance(value.get("data"), list):
        images: list[str] = []
        for item in value["data"]:
            image = choose_image_candidate(item, output_format)
            if image:
                images.append(image)
        if images:
            return images

    images = []
    for candidate in collect_b64_images(value):
        if images_are_valid([candidate], output_format):
            images.append(candidate)
    return images


class Plan(NamedTuple):
    args: argparse.Namespace
    payload: dict[str, Any]
    outputs: list[Path]
    output_format: str
    model_source: str
    env_file: Path | None


def validate_overlay(image: str, markup: str) -> None:
    from PIL import Image, ImageOps

    with Image.open(image) as source, Image.open(markup) as overlay:
        if overlay.format != "PNG":
            raise ValueError("--markup requires a transparent PNG.")
        if ImageOps.exif_transpose(source).size != ImageOps.exif_transpose(overlay).size:
            raise ValueError("--markup must match the first image after orientation.")
        if overlay.convert("RGBA").getchannel("A").getextrema()[0] != 0:
            raise ValueError("--markup must have transparent pixels.")


def prepare(args: argparse.Namespace) -> Plan:
    args = argparse.Namespace(**vars(args))
    env_file = find_env_file(Path.cwd())
    config = parse_dotenv(env_file)
    args.model, source = select_model(args, config)
    prompt = read_prompt(args)
    for key, low, high in (("n", 1, 10), ("partial_images", 0, 3), ("output_compression", 0, 100)):
        value = getattr(args, key)
        if value is not None and not low <= value <= high:
            raise ValueError(f"--{key.replace('_', '-')} must be between {low} and {high}.")
    args.output_format = normalize_output_format(args.output_format)
    args.save_state = getattr(args, "save_state", False)
    args.continue_edit = getattr(args, "continue_edit", False)
    if args.save_state or args.continue_edit:
        if (args.n != 1 or args.stream or args.partial_images is not None
                or args.output_format not in ("png", "jpeg", "jpg", "webp")
                or getattr(args, "markup", None) or getattr(args, "mask", None)
                or len(getattr(args, "image", [])) > 2):
            raise ValueError("Edit state requires one raster output, at most two inputs, "
                             "and no streaming, previews, markup or mask.")
        args.stream = False
    if args.complexity not in (None, "low", "medium", "high"):
        raise ValueError("Invalid --complexity.")
    validate_format_args(args)
    if args.output_format == "svg":
        args.svg_model = args.svg_model or os.getenv("IMAGEGEN_SVG_MODEL") or config.get("IMAGEGEN_SVG_MODEL")
        if args.svg_effort and (not args.svg_model or args.svg_effort not in SVG_EFFORTS):
            raise ValueError("Provide the SVG author model and a supported --svg-effort.")
    elif args.svg_model or args.svg_effort:
        raise ValueError("--svg-model and --svg-effort require SVG output.")
    if args.preview_dir and (not args.stream or not args.partial_images):
        raise ValueError("--preview-dir requires streaming and at least one partial image.")
    if args.preview_dir and any(p.exists() and not p.is_dir() for p in
                                [Path(args.preview_dir), *Path(args.preview_dir).parents]):
        raise ValueError("Invalid --preview-dir.")
    outputs = build_output_paths(out=args.out, out_dir=args.out_dir, output_format=args.output_format,
                                 n=args.n, prompt=args.prompt or prompt,
                                 index=getattr(args, "batch_index", None))
    if args.save_state:
        check_outputs([state_path(outputs[0])], args.force)
    if args.downscale_max_dim is not None:
        if args.downscale_max_dim < 1 or args.output_format not in ("png", "jpeg", "webp"):
            raise ValueError("--downscale-max-dim needs a positive size and a raster still.")
        if not re.fullmatch(r"[-_.a-zA-Z0-9]+", args.downscale_suffix):
            raise ValueError("Use a nonempty filename suffix such as -web.")
        outputs += [p.with_name(p.stem + args.downscale_suffix + p.suffix) for p in outputs]
    if args.preview_dir:
        preview = Path(args.preview_dir).resolve()
        if any(p.resolve() in (preview, *preview.parents) for p in outputs):
            raise ValueError("Preview directory conflicts with an output file.")
    if args.command == "edit":
        if not 1 <= len(args.image) <= 16:
            raise ValueError("Provide 1-16 input images.")
        for item in [*args.image, args.mask, args.markup]:
            if not item:
                continue
            path = Path(item)
            if not path.is_file():
                raise ValueError(f"Missing input image: {path}")
            if not 0 < path.stat().st_size <= 50 * 1024 * 1024:
                raise ValueError("Input images must be nonempty and at most 50 MiB.")
            if args.output_format == "svg":
                with path.open("rb") as file:
                    header = file.read(12)
                if not (header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8"))
                        or (header.startswith(b"RIFF") and header[8:] == b"WEBP")):
                    raise ValueError("SVG edits require PNG, JPEG or WebP inputs.")
            if any(dest.resolve() == path.resolve() for dest in outputs):
                raise ValueError("Use a distinct output path to preserve the input.")
        if args.markup and not args.dry_run:
            validate_overlay(args.image[0], args.markup)
    keys = ("model", "n", "size", "quality", "background", "output_format", "output_compression",
            "moderation", "complexity", "frame_count", "frame_duration_ms", "input_fidelity")
    payload = {k: getattr(args, k) for k in keys if getattr(args, k, None) is not None}
    payload["prompt"] = prompt
    if args.svg_model:
        payload["svg"] = {"model": args.svg_model}
        if args.svg_effort:
            payload["svg"]["reasoning"] = {"effort": args.svg_effort}
    return Plan(args, payload, outputs, args.output_format, source, env_file)


def preview_writer(plan: Plan) -> Preview:
    """Previews are optional, and a failed local write must not cause a paid retry."""
    def save(output: int, sequence: int, image: str) -> None:
        if not 0 <= output < plan.args.n or HTTP_URL_RE.match(image.strip()):
            return
        dest = plan.outputs[output]
        try:
            data = base64.b64decode(normalize_image_payload(image), validate=True)
            fmt = next((f for f in ("png", "jpeg", "webp") if not image_validation_error(data, f)), None)
            if fmt:
                name = f"{dest.stem}-partial-{sequence + 1:02d}{output_extension(fmt)}"
                path = Path(plan.args.preview_dir) / name
                if all(path.resolve() != final.resolve() for final in plan.outputs):
                    save_file(path, data, False)
        except (OSError, ValueError) as exc:
            warn(f"Skipped optional preview ({type(exc).__name__}).")
    return save


def create_client(api_key: str, base_url: str | None):
    # Automatic SDK-level retries could multiply a billable image request.
    return import_openai()(api_key=api_key, base_url=base_url, max_retries=0)


def show_models(args: argparse.Namespace) -> None:
    model, source = select_model(args, parse_dotenv(find_env_file(Path.cwd())))
    info = {"default_model": model, "model_source": source, "aliases": MODEL_ALIASES}
    if args.remote:
        key, url, _ = resolve_imagegen_config()
        with create_client(key, url) as client:
            info["remote_models"] = sorted({m.id for m in client.models.list().data if m.id})
    print(json.dumps(info, ensure_ascii=False, indent=2))


def send_request(client: Any, plan: Plan, stack: ExitStack, stream: bool) -> Any:
    """Send standard fields through the SDK, including new fields on older SDKs."""
    args = plan.args
    payload = plan.payload.copy()
    if stream:
        payload.update(stream=True, partial_images=args.partial_images)
    if args.command == "edit":
        def opened(path: str):
            return stack.enter_context(Path(path).open("rb"))

        inputs = [opened(p) for p in args.image]
        if args.markup:
            # 2.40 does not extract markup as a file. Use the public multipart API.
            from openai import Stream

            field = "image" if len(inputs) == 1 else "image[]"
            files = [(field, (Path(f.name).name, f)) for f in inputs]
            files.append(("markup", (Path(args.markup).name, opened(args.markup), "image/png")))
            return client.post(
                "/images/edits", body=payload, files=files, cast_to=dict[str, Any],
                options={"headers": {"Content-Type": "multipart/form-data"}},
                stream=stream, stream_cls=Stream[dict[str, Any]],
            )
        payload["image"] = inputs[0] if len(inputs) == 1 else inputs
        if args.mask:
            payload["mask"] = opened(args.mask)
    extra = {key: payload.pop(key) for key in ("complexity", "frame_count", "frame_duration_ms",
                                             "encrypted_edit_state", "svg")
             if key in payload}
    if extra:
        payload["extra_body"] = extra
    method = client.images.edit if args.command == "edit" else client.images.generate
    return method(**payload)


def request_images(client: Any, plan: Plan, label: str) -> tuple[list[str], str | None]:
    args = plan.args
    if args.stream:
        with ExitStack() as stack:
            stream = send_request(client, plan, stack, True)
            outcome = read_stream_outcome(stream, label=label, output_format=plan.output_format,
                                          preview=preview_writer(plan) if args.preview_dir else None)
        if (outcome.error is None and len(outcome.images) == args.n
                and images_are_valid(outcome.images, plan.output_format)):
            return outcome.images, None
        if args.no_retry:
            raise ValueError("Stream interrupted, incomplete or invalid. --no-retry prevented another request.")
        warn(f"{label} unusable stream. Retrying once without streaming (may incur another charge).")
    # Reopen every file at offset zero, including any mask or markup, on fallback.
    with ExitStack() as stack:
        result = send_request(client, plan, stack, False)
        state = None
        if args.save_state:
            items = event_value(result, "data") or []
            if len(items) == 1:
                state = event_value(items[0], "encrypted_edit_state")
        return response_images(result, plan.output_format), state


def execute(plan: Plan) -> None:
    args = plan.args
    check_outputs(plan.outputs, args.force)
    if args.continue_edit:
        if not state_path(Path(args.image[0])).is_file():
            raise ValueError("No edit state found for the first image.")
    if args.dry_run:
        summary = {
            "env_file": str(plan.env_file) if plan.env_file else None,
            "outputs": [str(path) for path in plan.outputs],
            "model_source": plan.model_source,
            "stream": args.stream,
            **plan.payload,
        }
        if args.save_state or args.continue_edit:
            summary.update(save_state=args.save_state, continue_edit=args.continue_edit)
        if args.stream:
            summary.update(partial_images=args.partial_images, retry_without_stream=not args.no_retry)
        for key in ("image", "mask", "markup", "preview_dir", "downscale_max_dim"):
            if getattr(args, key, None) is not None:
                summary[key] = getattr(args, key)
        print(json.dumps(summary, ensure_ascii=False, indent=None if hasattr(args, "batch_index") else 2))
        return

    key, url, _ = resolve_imagegen_config()
    if args.continue_edit:
        state = load_state(Path(args.image[0]), url or "")
        plan = plan._replace(payload=dict(plan.payload, encrypted_edit_state=state))
    label = f"[job {args.batch_index}]" if hasattr(args, "batch_index") else f"[{args.command}]"
    mode = "stream" if args.stream else "non-stream"
    print(f"{label} model={args.model} ({plan.model_source}, {mode})", file=sys.stderr, flush=True)
    start = time.monotonic()
    with ExitStack() as stack:
        client = create_client(key, url)
        if callable(getattr(client, "close", None)):
            stack.callback(client.close)
        images, state = request_images(client, plan, label)
    if len(images) != args.n:
        raise ValueError(f"Expected {args.n} valid images, received {len(images)}.")
    write_images(images, plan.outputs[:args.n], force=args.force, output_format=plan.output_format,
                 downscale=args.downscale_max_dim, copies=plan.outputs[args.n:])
    if args.save_state:
        if isinstance(state, str) and state:
            save_state(plan.outputs[0], url or "", state, args.force)
        else:
            warn("No edit state returned. Image saved, start a new edit from it.")
    print(f"{label} finished in {time.monotonic() - start:.1f}s.", file=sys.stderr)


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "models":
            show_models(args)
        elif args.command == "generate-batch":
            run_batch(args, prepare=prepare, execute=execute, validate_file=validate_file)
        else:
            execute(prepare(args))
    except (ValueError, OSError) as exc:
        die(str(exc))
    except Exception as exc:
        die(api_error_hint(exc))
    return 0


if __name__ == "__main__":
    # Windows may pick a legacy code page when stdout is a pipe or file.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
