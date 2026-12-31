from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from imagegen_batch import run_batch
from imagegen_cli import build_parser
from imagegen_stream import prepare


@pytest.fixture(autouse=True)
def isolated_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("IMAGEGEN_MODEL", raising=False)


def batch(tmp_path, rows, **options):
    source = tmp_path / "input.jsonl"
    source.write_text(
        "\n\n".join(json.dumps(row, ensure_ascii=False) for row in rows),
        encoding="utf-8-sig",
    )
    args = build_parser().parse_args([
        "generate-batch", "--input", str(source), "--out-dir", str(tmp_path), "--model", "cli-model",
    ])
    vars(args).update(options)
    return args


def run(args, execute):
    run_batch(
        args, prepare=prepare, execute=execute,
        validate_file=lambda path, fmt: path.read_bytes() == fmt.encode(),
    )


def test_batch_inheritance_numbering_and_dry_run_order(tmp_path):
    rows = [
        {"prompt": "Blue boat!", "model": "flare", "complexity": "low"},
        {"prompt": "小舟", "out_dir": str(tmp_path / "custom"), "output_format": "webp"},
        {"prompt": "Orange", "out": "fruit", "augment": True, "scene": "market"},
    ]
    args = batch(tmp_path, rows, jobs=8, dry_run=True, preview_dir="preview")
    seen = []

    def execute(plan):
        assert threading.current_thread() is threading.main_thread()
        seen.append(plan)

    run(args, execute)
    assert [p.outputs[0] for p in seen] == [
        tmp_path / "001-blue-boat.png", tmp_path / "custom/002-image.webp", Path("fruit.png"),
    ]
    assert [p.args.model for p in seen] == ["gpt-image-2.6-flare", "cli-model", "cli-model"]
    assert seen[0].args.complexity == "low"
    assert seen[2].args.scene == "market" and seen[2].args.augment is True
    assert Path(seen[2].args.preview_dir) == Path("preview/003")
    assert args.model == "cli-model" and args.out_dir == str(tmp_path)
    assert list(tmp_path.iterdir()) == [Path(args.input)]


def test_batch_cli_alias_and_user_preferences(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGEGEN_MODEL", "project-default")
    rows = [
        {"prompt": "A fox", "text": "hello", "model": "flare"},
        {"prompt": "A whale", "augment": False},
    ]
    source = batch(tmp_path, rows).input
    args = build_parser().parse_args([
        "generate-batch", "--input", source, "--out-dir", str(tmp_path), "--dry-run",
        "--concurrency", "4", "--style", "watercolor", "--prefer-model", "sunburst",
    ])
    results = []
    run(args, lambda p: results.append(((p.args.model, p.model_source), p.payload["prompt"])))
    assert args.jobs == 4
    assert results[0][0][0] == "gpt-image-2.6-flare"
    assert "watercolor" in results[0][1] and "hello" in results[0][1]
    assert results[1] == (("project-default", "environment"), "A whale")


def test_batch_wrapper_dry_run_from_another_project(tmp_path):
    wrapper = Path(__file__).resolve().parents[1] / "zven-imagegen/scripts/invoke_imagegen.py"
    rows = [
        {"prompt": "山水", "n": 2, "stream": False},
        {"prompt": "A tiger", "model": "flare", "output_format": "jpg"},
    ]
    source = batch(tmp_path, rows).input
    result = subprocess.run(
        [sys.executable, "-S", str(wrapper), "generate-batch", "--input", source,
         "--jobs", "3", "--model", "sunburst", "--dry-run"],
        check=True, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"},
    )
    first, second = [json.loads(line) for line in result.stdout.splitlines()]
    assert first["model"] == "gpt-image-2.6-sunburst" and not first["stream"]
    assert [Path(p).as_posix() for p in first["outputs"]] == [
        "output/imagegen/001-image-01.png", "output/imagegen/001-image-02.png",
    ]
    assert second["model"] == "gpt-image-2.6-flare" and second["stream"]
    assert Path(second["outputs"][0]).as_posix() == "output/imagegen/002-a-tiger.jpg"
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("content", [b"", b"  \n", b'{"prompt":"ok"}\n{', b"\xff"])
def test_unreadable_or_empty_batch_rejected(tmp_path, content):
    args = batch(tmp_path, [])
    Path(args.input).write_bytes(content)
    with pytest.raises(SystemExit):
        run(args, lambda plan: pytest.fail("sent request"))


@pytest.mark.parametrize("row", [
    {}, ["bad"], {"prompt": ""}, {"prompt": 123}, {"prompt": "x", "n": 0},
    {"prompt": "x", "n": True}, {"prompt": "x", "stream": "false"},
    {"prompt": "x", "force": True}, {"prompt": "x", "api_key": "private-value"},
    {"prompt": "x", "out": "a", "out_dir": "b"}, {"prompt": "x", "augment": 0},
])
def test_reject_invalid_late_job_before_first_request(tmp_path, capsys, row):
    args = batch(tmp_path, [{"prompt": "ok"}, row], jobs=2)
    calls = []
    with pytest.raises(SystemExit):
        run(args, calls.append)
    error = capsys.readouterr().err
    assert not calls and "line 3" in error.lower() and "private-value" not in error


@pytest.mark.parametrize("options", [
    {"jobs": 0}, {"jobs": 9}, {"resume": True, "force": True}, {"out": "ambiguous.png"},
])
def test_invalid_batch_options(tmp_path, options):
    args = batch(tmp_path, [{"prompt": "example"}], **options)
    with pytest.raises(SystemExit):
        run(args, lambda plan: pytest.fail("sent request"))


def test_conflicting_paths_remain_errors_even_when_forced(tmp_path):
    first = {"prompt": "first", "out": str(tmp_path / "test"), "n": 2}
    for name in ("test-02.png", "test-02.png/nested", "other/../test-01.png"):
        second = {"prompt": "second", "out": str(tmp_path / name)}
        args = batch(tmp_path, [first, second], force=True, jobs=2)
        with pytest.raises(SystemExit):
            run(args, lambda plan: pytest.fail("sent request"))


def test_reserved_downscale_and_preview_paths(tmp_path):
    first = {"prompt": "first", "out": "cover.png"}
    for extra, path in [
        ({"downscale_max_dim": 128}, "cover-web.png"),
        ({"preview_dir": "preview.png"}, "preview.png"),
    ]:
        args = batch(tmp_path, [first, {"prompt": "second", "out": path}], **extra)
        with pytest.raises(SystemExit):
            run(args, lambda plan: pytest.fail("sent request"))


def test_resume_checks_all_outputs_before_any_work(tmp_path):
    args = batch(tmp_path, [{"prompt": "a"}, {"prompt": "b", "n": 2}], resume=True)
    (tmp_path / "002-b-01.png").write_bytes(b"png")
    seen = []
    with pytest.raises(SystemExit):
        run(args, seen.append)
    second = tmp_path / "002-b-02.png"
    second.write_bytes(b"broken")
    with pytest.raises(SystemExit):
        run(args, seen.append)
    second.write_bytes(b"png")
    run(args, seen.append)
    assert [plan.args.prompt for plan in seen] == ["a"]
    args.resume = False
    with pytest.raises(SystemExit):
        run(args, seen.append)
    args.force = True
    run(args, seen.append)
    assert [plan.args.prompt for plan in seen] == ["a", "a", "b"]


def test_parallel_batch_keeps_at_most_requested_jobs_in_flight(tmp_path):
    args = batch(tmp_path, [{"prompt": str(i)} for i in range(6)], jobs=2)
    pair = threading.Barrier(2, timeout=5)
    seen = []

    def execute(plan):
        seen.append((plan.args.prompt, threading.get_ident()))
        pair.wait()

    run(args, execute)
    assert sorted(prompt for prompt, _ in seen) == list("012345")
    assert len({thread for _, thread in seen}) == 2


@pytest.mark.parametrize("jobs, fail_fast, expected", [(1, False, 4), (1, True, 1), (2, True, 2)])
def test_execution_failure_is_reported_without_provider_details(
    tmp_path, capsys, jobs, fail_fast, expected
):
    args = batch(tmp_path, [{"prompt": str(i)} for i in range(4)], jobs=jobs, fail_fast=fail_fast)
    seen = []

    def execute(plan):
        seen.append(plan.args.prompt)
        if plan.args.prompt == "0":
            raise RuntimeError("private-value")
        if plan.args.prompt == "1":
            raise SystemExit("private-value")

    with pytest.raises(SystemExit) as error:
        run(args, execute)
    assert error.value.code == 1
    assert len(seen) == expected
    logs = capsys.readouterr().err
    assert "private-value" not in logs and "[job 1/4] failed" in logs
