from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import invoke_imagegen as wrapper


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in ("IMAGEGEN_OPENAI_API_KEY", "IMAGEGEN_OPENAI_BASE_URL", "IMAGEGEN_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").write_text('{"OPENAI_API_KEY": "test-codex"}', encoding="utf-8")
    (tmp_path / "config.toml").write_text('base_url = "https://codex.example/"', encoding="utf-8")
    config = tmp_path / ".agentonlyenv"
    config.touch()
    child = tmp_path / "project"
    child.mkdir()
    monkeypatch.chdir(child)
    return config


def test_credentials_use_environment_then_project_then_paired_codex(project, monkeypatch):
    assert wrapper.resolve_credentials() == ("test-codex", "https://codex.example/v1")
    project.write_text(
        "IMAGEGEN_OPENAI_API_KEY=test-project\nIMAGEGEN_OPENAI_BASE_URL=https://img.example/v1/",
        encoding="utf-8-sig",
    )
    assert wrapper.resolve_credentials() == ("test-project", "https://img.example/v1")
    monkeypatch.setenv("IMAGEGEN_OPENAI_API_KEY", "test-env")
    assert wrapper.resolve_credentials() == ("test-env", "https://img.example/v1")


@pytest.mark.parametrize(
    "line", ["IMAGEGEN_OPENAI_API_KEY=test-private", "IMAGEGEN_OPENAI_BASE_URL=https://private.example"]
)
def test_partial_configuration_never_borrows_codex_values(project, line, monkeypatch, capsys):
    project.write_text(line, encoding="utf-8")
    monkeypatch.setattr(wrapper, "codex_home", lambda: pytest.fail("unexpected Codex lookup"))
    with pytest.raises(SystemExit):
        wrapper.main(["generate", "--prompt", "test"])
    error = capsys.readouterr().err
    assert "Set both" in error and "private" not in error


@pytest.mark.parametrize(
    "args",
    [
        ["--help"], ["edit", "-h"], ["models"], ["models", "--remote", "--help"],
        ["generate", "--dry-run", "--downscale-max-dim=256"],
        ["edit", "--markup", "annotation.png", "--dry-run"],
        ["generate-batch", "--input", "jobs.jsonl", "--dry-run"],
    ],
)
def test_offline_invocation_skips_credentials_and_venv(args, monkeypatch):
    def fail():
        pytest.fail("offline command should not inspect credentials or prepare dependencies")

    monkeypatch.setattr(wrapper, "resolve_credentials", fail)
    monkeypatch.setattr(wrapper, "managed_python", fail)
    run = Mock(return_value=0)
    monkeypatch.setattr(wrapper, "run_helper", run)
    assert wrapper.main(args) == 0
    run.assert_called_once_with(Path(sys.executable), wrapper.script_dir() / "imagegen_stream.py", args)


@pytest.mark.parametrize(
    "args, pillow",
    [
        (["models", "--remote"], False),
        (["generate", "--prompt", "test"], False),
        (["edit", "--markup=annotations.png"], True),
        (["generate", "--downscale-max-dim", "256"], True),
    ],
)
def test_managed_dependencies_and_child_only_credentials(project, args, pillow, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-parent")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://parent.example")
    monkeypatch.setattr(wrapper, "managed_python", lambda: Path("managed-python"))
    ensure = Mock()
    monkeypatch.setattr(wrapper, "ensure_dependency", ensure)
    invoke = Mock(return_value=subprocess.CompletedProcess([], 12))
    monkeypatch.setattr(wrapper.subprocess, "run", invoke)
    assert wrapper.main(args) == 12
    packages = [call.args[1:] for call in ensure.call_args_list]
    assert packages == [("openai", "2.40.0")] + ([("Pillow", "10.4.0")] if pillow else [])
    child = invoke.call_args.kwargs["env"]
    assert child["IMAGEGEN_OPENAI_API_KEY"] == child["OPENAI_API_KEY"] == "test-codex"
    assert child["IMAGEGEN_OPENAI_BASE_URL"] == child["OPENAI_BASE_URL"] == "https://codex.example/v1"
    assert os.environ["OPENAI_API_KEY"] == "test-parent"
    assert os.environ["OPENAI_BASE_URL"] == "https://parent.example"


@pytest.mark.parametrize(
    "installed, install",
    [
        (None, True), ("2.9.0", True), ("2.40.0rc1", True), ("2.40.0", False),
        ("2.40.0.post1", False), ("2.100.0", False),
    ],
)
def test_managed_package_install_only_if_needed(installed, install, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, int(installed is None), installed)
        return subprocess.CompletedProcess(command, 0, "2.40.0\n")

    monkeypatch.setattr(wrapper.subprocess, "run", run)
    wrapper.ensure_dependency(Path("managed-python"), "openai", wrapper.OPENAI_MIN)
    assert len(calls) == (3 if install else 1)
    assert calls[0][:3] == ["managed-python", "-I", "-c"]
    if install:
        assert "pip" in calls[1] and "openai>=2.40.0" in calls[1]
        assert calls[2] == calls[0]


def test_install_failure_stops_before_image_request(monkeypatch, capsys):
    monkeypatch.setattr(wrapper, "resolve_credentials", lambda: ("test-private", "https://img.example"))
    monkeypatch.setattr(wrapper, "managed_python", lambda: Path("managed-python"))
    monkeypatch.setattr(wrapper, "run_helper", lambda *args: pytest.fail("unexpected helper call"))
    monkeypatch.setattr(wrapper.subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 1)))
    with pytest.raises(SystemExit):
        wrapper.main(["generate", "--prompt", "test"])
    error = capsys.readouterr().err
    assert "Could not install openai>=2.40.0" in error and "private" not in error


def test_actual_wrapper_dry_run_outside_skill_directory(project):
    result = subprocess.run(
        [sys.executable, "-S", wrapper.__file__, "generate", "--prompt", "test", "--dry-run"],
        text=True, capture_output=True, check=True,
    )
    assert json.loads(result.stdout)["prompt"] == "test"
    assert "test-codex" not in result.stdout + result.stderr
    assert not Path("output").exists()
