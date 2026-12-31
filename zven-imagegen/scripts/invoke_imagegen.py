#!/usr/bin/env python3
"""Cross-platform wrapper for the bundled image generation helper."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import venv
from pathlib import Path


ENV_FILES = (".agentonlyenv", ".imagegen.env", ".env.imagegen")
OPENAI_MIN = "2.40.0"
PILLOW_MIN = "10.4.0"


def die(message: str, code: int = 1) -> None:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(code)


def script_dir() -> Path:
    return Path(__file__).resolve().parent


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def normalize_base_url(value: str | None) -> str | None:
    trimmed = (value or "").strip().rstrip("/")
    if not trimmed:
        return None
    if trimmed.endswith("/v1"):
        return trimmed
    return f"{trimmed}/v1"


def find_project_env_file(start: Path) -> Path | None:
    directory = start.resolve()
    while True:
        for name in ENV_FILES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
        if directory.parent == directory:
            return None
        directory = directory.parent


def parse_dotenv(path: Path | None) -> dict[str, str]:
    if path is None or not path.exists():
        return {}

    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not match:
            continue
        value = match.group(2).strip()
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        values[match.group(1)] = value
    return values


def config_base_url(home: Path) -> str | None:
    config_path = home / "config.toml"
    if not config_path.exists():
        return None
    match = re.search(
        r'(?m)^\s*base_url\s*=\s*"([^"]+)"',
        config_path.read_text(encoding="utf-8"),
    )
    if not match:
        return None
    return match.group(1)


def auth_api_key(home: Path) -> str | None:
    auth_path = home / "auth.json"
    if not auth_path.exists():
        return None
    try:
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    value = auth.get("OPENAI_API_KEY") if isinstance(auth, dict) else None
    return value if isinstance(value, str) and value else None


def resolve_credentials() -> tuple[str, str]:
    project_env = parse_dotenv(find_project_env_file(Path.cwd()))
    api_key = os.getenv("IMAGEGEN_OPENAI_API_KEY") or project_env.get("IMAGEGEN_OPENAI_API_KEY")
    base_url = os.getenv("IMAGEGEN_OPENAI_BASE_URL") or project_env.get("IMAGEGEN_OPENAI_BASE_URL")
    # Never send a Codex key to a separately configured image endpoint or vice versa.
    if not api_key and not base_url:
        home = codex_home()
        api_key = auth_api_key(home)
        base_url = config_base_url(home)
    base_url = normalize_base_url(base_url)
    if not api_key or not api_key.strip() or not base_url:
        die(
            "Set both IMAGEGEN_OPENAI_API_KEY and IMAGEGEN_OPENAI_BASE_URL. "
            "Codex credentials are only used as a pair when neither is configured."
        )
    return api_key.strip(), base_url


def has_flag(args: list[str], name: str) -> bool:
    return any(arg == name or arg.startswith(f"{name}=") for arg in args)


def managed_python() -> Path:
    skill_dir = script_dir().parent
    venv_dir = skill_dir / ".venv"
    python = (
        venv_dir / "Scripts" / "python.exe"
        if os.name == "nt"
        else venv_dir / "bin" / "python"
    )
    if python.exists():
        return python

    bootstrap = Path(os.environ.get("IMAGEGEN_PYTHON") or sys.executable)
    print("Creating zven-imagegen managed Python environment...", file=sys.stderr)
    if os.environ.get("IMAGEGEN_PYTHON"):
        subprocess.run([str(bootstrap), "-m", "venv", str(venv_dir)], check=True)
    else:
        venv.EnvBuilder(with_pip=True).create(venv_dir)
    if not python.exists():
        subprocess.run([str(bootstrap), "-m", "venv", str(venv_dir)], check=True)
    if not python.exists():
        die(f"Managed Python environment was created, but no Python executable was found in {venv_dir}.")
    return python


def meets_minimum(installed: str, minimum: str) -> bool:
    """Compare normalized SDK/Pillow releases without requiring packaging on the host."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(.*)", installed)
    if not match:
        return False
    release = tuple(map(int, match.groups()[:3]))
    required = tuple(map(int, minimum.split(".")))
    suffix = match.group(4)
    return release > required or (
        release == required and (not suffix or suffix.startswith((".post", "+")))
    )


def dependency_ready(python: Path, package: str, minimum: str) -> bool:
    # Check metadata in the managed interpreter, never the invoking project's Python.
    probe = "from importlib.metadata import version; import sys; print(version(sys.argv[1]))"
    result = subprocess.run(
        [str(python), "-I", "-c", probe, package],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    return result.returncode == 0 and meets_minimum(result.stdout.strip(), minimum)


def ensure_dependency(python: Path, package: str, minimum: str) -> None:
    if dependency_ready(python, package, minimum):
        return
    requirement = f"{package}>={minimum}"
    print(f"Installing zven-imagegen dependency {requirement}...", file=sys.stderr)
    result = subprocess.run(
        [str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check", requirement],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode or not dependency_ready(python, package, minimum):
        die(f"Could not install {requirement} in the skill's .venv. Check pip and network access.")


def run_helper(python: Path, helper: Path, args: list[str], env: dict[str, str] | None = None) -> int:
    child_env = os.environ.copy()
    if env:
        child_env.update(env)
    return subprocess.run([str(python), str(helper), *args], env=child_env, check=False).returncode


def main(argv: list[str]) -> int:
    helper = script_dir() / "imagegen_stream.py"
    if not helper.exists():
        die("No image generation helper found next to this wrapper.")

    if (
        not argv
        or "-h" in argv
        or "--help" in argv
        or "--dry-run" in argv
        or (argv[0] == "models" and "--remote" not in argv)
    ):
        return run_helper(Path(sys.executable), helper, argv)

    try:
        api_key, base_url = resolve_credentials()
    except (OSError, UnicodeError):
        die("Cannot read the image configuration. Check file permissions and UTF-8 encoding.")
    try:
        python = managed_python()
        ensure_dependency(python, "openai", OPENAI_MIN)
        if has_flag(argv, "--markup") or has_flag(argv, "--downscale-max-dim"):
            ensure_dependency(python, "Pillow", PILLOW_MIN)
    except (OSError, subprocess.CalledProcessError):
        die("Could not prepare the skill's .venv. Check write access and IMAGEGEN_PYTHON.")
    return run_helper(
        python,
        helper,
        argv,
        {
            "OPENAI_API_KEY": api_key,
            "OPENAI_BASE_URL": base_url,
            "IMAGEGEN_OPENAI_API_KEY": api_key,
            "IMAGEGEN_OPENAI_BASE_URL": base_url,
        },
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
