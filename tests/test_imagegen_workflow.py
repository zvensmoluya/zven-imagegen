"""Exercise the real planner and request loop without making a network call."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import imagegen_stream as h
from imagegen_cli import MODEL_ALIASES, api_error_hint, build_parser
from test_imagegen_stream import FakeResponse, FakeStream, tiny_png


PNG = base64.b64encode(tiny_png()).decode("ascii")
RESULT = {"data": [{"b64_json": PNG}]}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("IMAGEGEN_MODEL", "IMAGEGEN_SVG_MODEL"):
        monkeypatch.delenv(key, raising=False)
    Path(".agentonlyenv").write_text("IMAGEGEN_OPENAI_API_KEY=offline-key\n"
                                     "IMAGEGEN_OPENAI_BASE_URL=https://offline.invalid\n")
    monkeypatch.setattr(h, "create_client", lambda *_: pytest.fail("unexpected API call"))


def plan(*options, command="generate"):
    return h.prepare(build_parser().parse_args([command, "--prompt", "折纸", *options]))


def fake_client(monkeypatch, method):
    client = SimpleNamespace(images=SimpleNamespace(generate=method, edit=method))
    monkeypatch.setattr(h, "create_client", lambda *_: client)


def test_precedence_including_agent_suggestion(monkeypatch):
    assert plan().args.model == MODEL_ALIASES["sunburst"]
    assert plan("--prefer-model", "Flare").args.model == MODEL_ALIASES["flare"]
    Path(".agentonlyenv").write_text("IMAGEGEN_MODEL=provider/private-model\n")
    project = plan("--prefer-model", "sunburst")
    assert project.model_source == "project"
    assert project.payload["model"] == "provider/private-model"
    monkeypatch.setenv("IMAGEGEN_MODEL", "flare")
    assert plan().model_source == "environment"
    assert plan("--model", "sunburst").args.model == MODEL_ALIASES["sunburst"]
    assert plan("--model", "custom-x").args.model == "custom-x"


def test_brief_offline_in_windows_pipe():
    Path("jobs.jsonl").write_text('{"prompt":"海报"}\n', encoding="utf-8-sig")
    result = subprocess.run(
        [sys.executable, str(Path(h.__file__).with_name("invoke_imagegen.py")),
         "generate-batch", "--input", "jobs.jsonl", "--text", "春日航线", "--dry-run"],
        env=dict(os.environ, PYTHONIOENCODING="cp1252"), capture_output=True, check=True,
    )
    assert "春日航线" in json.loads(result.stdout)["prompt"]
    assert b"dry-run" in result.stderr
    assert b"offline-key" not in result.stdout + result.stderr
    assert plan("--no-augment", "--text", "skip").payload["prompt"] == "折纸"


@pytest.mark.parametrize("command", ["generate", "edit"])
def test_existing_files_prevent_billable_calls(command):
    Path("here.png").write_bytes(tiny_png())
    Path("already-web.png").write_bytes(b"keep me")
    extra = ["--image", "here.png"] if command == "edit" else []
    with pytest.raises(ValueError, match="overwrite"):
        h.execute(plan(*extra, "--out", "already.png", "--downscale-max-dim", "512", command=command))
    assert not Path("already.png").exists()
    assert Path("already-web.png").read_bytes() == b"keep me"
    with pytest.raises(ValueError, match="distinct"):
        plan("--image", "here.png", "--out", "here.png", "--force", command="edit")


@pytest.mark.parametrize("response_type", ["partial", "json", "invalid", "interrupted"])
def test_edit_transport_reopens_uploads_and_limits_retries(monkeypatch, response_type):
    calls = []
    Path("source.png").write_bytes(tiny_png())
    Path("mask.png").write_bytes(tiny_png())

    def method(**request):
        calls.append(request)
        assert request["image"].read() == request["mask"].read() == tiny_png()
        assert request["extra_body"] == {"complexity": "low"}
        if "stream" not in request:
            assert "partial_images" not in request
            return RESULT
        if response_type == "json":
            return FakeStream([], FakeResponse(json.dumps(RESULT).encode(), "application/json"))
        if response_type == "invalid":
            return FakeStream([{"type": "image_edit.completed", "b64_json": "broken"}])
        events = [{"type": "image_edit.partial_image", "b64_json": PNG}]
        if response_type == "interrupted":
            events.append(ConnectionError("simulated interruption"))
        return FakeStream(events)

    fake_client(monkeypatch, method)
    h.execute(plan("--image", "source.png", "--mask", "mask.png", "--complexity", "low",
                   "--out", "new.png", "--preview-dir", "previews", command="edit"))
    assert Path("new.png").read_bytes() == tiny_png()
    assert len(calls) == (2 if response_type in ("invalid", "interrupted") else 1)
    assert all(req["image"].closed and req["mask"].closed for req in calls)
    if response_type == "partial":
        assert Path("previews/new-partial-01.png").read_bytes() == tiny_png()


def test_no_retry_is_honored(monkeypatch):
    calls = []
    fake_client(monkeypatch, lambda **kw: calls.append(kw) or FakeStream([]))
    with pytest.raises(ValueError, match="no-retry"):
        h.execute(plan("--no-retry", "--out", "demo.png"))
    assert len(calls) == 1 and not Path("demo.png").exists()


def test_svg_generation_with_separate_author(monkeypatch):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="2"/></svg>'

    def method(**params):
        assert params["extra_body"]["svg"] == {"model": "author", "reasoning": {"effort": "low"}}
        assert "stream" not in params and "partial_images" not in params
        return {"data": [{"b64_json": base64.b64encode(svg).decode()}]}

    fake_client(monkeypatch, method)
    monkeypatch.setenv("IMAGEGEN_SVG_MODEL", "author")
    h.execute(plan("--output-format", "svg", "--svg-effort", "low", "--out", "mark.png"))
    assert Path("mark.svg").read_bytes() == svg
    assert "svg" not in plan().payload
    assert "svg" not in plan("--output-format", "gif", "--frame-count", "4").payload


def test_state_is_explicit_bound_and_omitted_from_logs(monkeypatch, capsys):
    calls = []

    def method(**params):
        calls.append(params)
        return {"data": [{"b64_json": PNG, "encrypted_edit_state": "never-print-this"}]}

    fake_client(monkeypatch, method)
    h.execute(plan("--save-state", "--out", "first.png"))
    args = ["--continue-edit", "--image", "first.png", "--out", "next.png"]
    h.execute(plan(*args, "--dry-run", command="edit"))
    h.execute(plan(*args, command="edit"))
    assert len(calls) == 2 and all("stream" not in c for c in calls)
    assert calls[-1]["extra_body"] == {"encrypted_edit_state": "never-print-this"}
    assert not Path("next.png.state.json").exists()
    captured = capsys.readouterr()
    assert "never-print-this" not in captured.out + captured.err
    with pytest.raises(ValueError):
        plan("--save-state", "--partial-images", "1")


def test_no_provider_details_in_hints():
    error = RuntimeError("secret")
    error.status_code = 400
    error.param = "svg.model"
    assert "--svg-model" in api_error_hint(error)
    assert "secret" not in api_error_hint(error)


def test_error_event_never_sends_a_second_request(monkeypatch, capsys):
    calls = []
    stream = FakeStream([{"type": "error", "error": {"message": "sensitive"}}])
    fake_client(monkeypatch, lambda **kw: calls.append(kw) or stream)
    with pytest.raises(SystemExit):
        h.execute(plan())
    assert len(calls) == 1 and stream.closed
    assert "sensitive" not in capsys.readouterr().err


@pytest.mark.parametrize("streaming", [True, False])
def test_real_sdk_parses_markup_and_downscales_offline(monkeypatch, streaming):
    """Exercise SDK multipart serialization and Stream[dict[str, Any]] decoding."""
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    image = pytest.importorskip("PIL.Image")
    image.new("RGB", (12, 12), "green").save("input.png")
    overlay = image.new("RGBA", (12, 12))
    overlay.putpixel((6, 6), (255, 0, 0, 255))
    overlay.save("annotated.png")
    encoded = base64.b64encode(Path("input.png").read_bytes()).decode()
    bodies = []

    def respond(request):
        bodies.append(request.read())
        if not streaming:
            return httpx.Response(200, json={"data": [{"b64_json": encoded}]})
        event = json.dumps({"type": "image_edit.completed", "b64_json": encoded})
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"},
            content=f"event: image_edit.completed\ndata: {event}\n\ndata: [DONE]\n\n".encode(),
        )

    client = openai.OpenAI(
        api_key="test-key", base_url="https://invalid.example/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(respond)), max_retries=0,
    )
    monkeypatch.setattr(h, "create_client", lambda *_: client)
    h.execute(plan("--image", "input.png", "--markup", "annotated.png",
                   "--stream" if streaming else "--no-stream", "--no-retry",
                   "--complexity", "low", "--out", "result.png",
                   "--downscale-max-dim", "6", command="edit"))
    assert len(bodies) == 1
    assert b'name="markup"' in bodies[0] and b'name="complexity"' in bodies[0]
    assert Path("result.png").read_bytes() == Path("input.png").read_bytes()
    with image.open("result-web.png") as thumb:
        assert thumb.size == (6, 6)
