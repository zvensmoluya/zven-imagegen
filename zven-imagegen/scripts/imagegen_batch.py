"""Validate an entire JSONL batch before starting any image requests."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Iterator, NoReturn

from imagegen_cli import DEFAULT_OUTPUT_PATH, PROMPT_FIELDS, api_error_hint

_FIELDS = {
    **dict.fromkeys([
        "prompt", "model", "size", "quality", "background", "output_format", "moderation",
        "out", "out_dir", "complexity", "svg_model", "svg_effort", *PROMPT_FIELDS,
    ], str),
    **dict.fromkeys([
        "n", "output_compression", "partial_images", "frame_count", "frame_duration_ms",
    ], int),
    "stream": bool,
    "augment": bool,
}


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(1)


def _read_jobs(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    try:
        with path.open(encoding="utf-8-sig") as source:
            for line_no, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    job = json.loads(line)
                except ValueError:
                    _fail(f"Invalid JSON at batch line {line_no}.")
                if not isinstance(job, dict) or "prompt" not in job:
                    _fail(f"Batch line {line_no} must be an object with a prompt.")
                for key, value in job.items():
                    expected = _FIELDS.get(key)
                    if expected is None:
                        _fail(f"Unsupported field at batch line {line_no}.")
                    if type(value) is not expected or (
                        expected is str and (not value.strip() or "\0" in value)
                    ):
                        _fail(f"Invalid {key} at batch line {line_no}.")
                    if expected is str:
                        value.encode("utf-8")  # Reject unpaired surrogates before any work.
                if "out" in job and "out_dir" in job:
                    _fail(f"Choose out or out_dir at batch line {line_no}, not both.")
                yield line_no, job
    except (OSError, UnicodeError) as exc:
        _fail(f"Cannot read batch input as UTF-8 ({type(exc).__name__}).")


def _merge(args: argparse.Namespace, job: dict[str, Any], index: int) -> argparse.Namespace:
    merged = argparse.Namespace(**{**vars(args), **job})
    merged.command = "generate"
    merged.batch_index = index
    merged.prompt_file = None
    if "out" in job:
        merged.out_dir = None
    elif not merged.out_dir:
        merged.out_dir = str(Path(DEFAULT_OUTPUT_PATH).parent)
    if getattr(merged, "preview_dir", None):
        merged.preview_dir = str(Path(merged.preview_dir) / f"{index:03d}")
    return merged


def _check_outputs(
    plan: Any,
    args: argparse.Namespace,
    files: set[Path],
    directories: set[Path],
    validate_file: Callable[[Path, str], bool],
) -> bool:
    """Reserve every output, including skipped jobs. Return True if resumable."""
    if getattr(args, "preview_dir", None):
        preview = Path(args.preview_dir).resolve()
        if preview in files or files.intersection(preview.parents):
            raise ValueError("Preview directory conflicts with a batch output.")
        directories.add(preview)
        directories.update(preview.parents)
    existing = []
    for path in plan.outputs:
        target = path.resolve()
        if target in files or target in directories or files.intersection(target.parents):
            raise ValueError("Duplicate or conflicting batch output paths.")
        files.add(target)
        directories.update(target.parents)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Output must be a regular file.")
        if path.exists():
            existing.append(path)
        elif any(p.exists() and not p.is_dir() for p in path.parents):
            raise ValueError("An output parent is not a directory.")

    if not existing or args.force:
        return False
    if not args.resume:
        raise ValueError("Output exists. Use --resume to skip complete jobs or --force to replace.")
    if len(existing) != len(plan.outputs):
        raise ValueError("Cannot resume a partially written job. Move its outputs first.")
    if not all(validate_file(path, plan.output_format) for path in existing):
        raise ValueError("Cannot resume a job with invalid images. Move its outputs first.")
    return True


def run_batch(
    args: argparse.Namespace,
    *,
    prepare: Callable[[argparse.Namespace], Any],
    execute: Callable[[Any], None],
    validate_file: Callable[[Path, str], bool],
) -> None:
    if not 1 <= args.jobs <= 8:
        _fail("--jobs must be between 1 and 8.")
    if args.resume and args.force:
        _fail("--resume and --force are mutually exclusive.")
    if args.out and args.out != DEFAULT_OUTPUT_PATH:
        _fail("Use --out-dir or a per-job out path for generate-batch.")

    source = Path(args.input)
    files = {source.resolve()}
    directories: set[Path] = set()
    pending = []
    total = 0
    for total, (line_no, job) in enumerate(_read_jobs(source), 1):
        try:
            merged = _merge(args, job, total)
            plan = prepare(merged)
            if _check_outputs(plan, merged, files, directories, validate_file):
                print(f"[job {total}] skipped complete outputs", file=sys.stderr)
            else:
                pending.append((total, plan))
        except ValueError as exc:
            _fail(f"Batch line {line_no}: {exc}")
        except (OSError, RuntimeError, SystemExit) as exc:
            _fail(f"Cannot prepare batch line {line_no} ({type(exc).__name__}).")
    if not total:
        _fail("Batch input is empty.")

    def run_one(index: int, plan: Any) -> bool:
        label = f"[job {index}/{total}]"
        mode = "dry-run" if args.dry_run else "starting"
        print(f"{label} {mode}", file=sys.stderr, flush=True)
        try:
            execute(plan)
        except (Exception, SystemExit) as exc:
            # Provider error strings can include credentials or signed URLs.
            detail = api_error_hint(exc)
            print(f"{label} failed ({detail})", file=sys.stderr, flush=True)
            return False
        return True

    failures = 0
    if args.dry_run or args.jobs == 1:
        for index, plan in pending:
            if not run_one(index, plan):
                failures += 1
                if args.fail_fast:
                    break
    else:
        # Keep only active requests in flight so fail-fast stops further submissions.
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            queue = iter(pending)
            active = set()
            while True:
                while len(active) < args.jobs and not (failures and args.fail_fast):
                    item = next(queue, None)
                    if item is None:
                        break
                    active.add(pool.submit(run_one, *item))
                if not active:
                    break
                done, active = wait(active, return_when=FIRST_COMPLETED)
                failures += sum(not future.result() for future in done)
    if failures:
        _fail(f"{failures} batch job(s) failed.")
