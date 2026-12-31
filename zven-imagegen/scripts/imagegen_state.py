"""Keep opaque edit state beside its original image, scoped to that endpoint."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def state_path(image: Path) -> Path:
    return image.with_name(image.name + ".state.json")


def _fingerprints(image: Path, base_url: str) -> dict[str, str]:
    endpoint = (base_url or "").strip().rstrip("/")
    if not endpoint:
        raise ValueError("Edit state requires an explicit image endpoint.")
    try:
        if not image.is_file() or not image.stat().st_size:
            raise ValueError("Edit state requires the original, nonempty image.")
        digest = hashlib.sha256()
        with image.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
    except OSError:
        raise ValueError("Cannot read the original image for edit state.") from None
    return {
        "endpoint_sha256": hashlib.sha256(endpoint.encode("utf-8")).hexdigest(),
        "image_sha256": digest.hexdigest(),
    }


def _check_state(state: object) -> str:
    if not isinstance(state, str) or not state.strip():
        raise ValueError("Missing or empty encrypted edit state.")
    return state


def load_state(image: Path, base_url: str) -> str:
    path = state_path(image)
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected an edit state file at {path}.")
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError(f"Cannot read edit state at {path}.") from None
    if not isinstance(record, dict) or record.get("version") != 1:
        raise ValueError("Unrecognized edit state file.")
    expected = _fingerprints(image, base_url)
    if record.get("endpoint_sha256") != expected["endpoint_sha256"]:
        raise ValueError("Edit state belongs to another endpoint.")
    if record.get("image_sha256") != expected["image_sha256"]:
        raise ValueError("Edit state does not match the current image bytes.")
    return _check_state(record.get("encrypted_edit_state"))


def save_state(image: Path, base_url: str, state: str, force: bool) -> None:
    path = state_path(image)
    record = {
        "version": 1,
        "encrypted_edit_state": _check_state(state),
        **_fingerprints(image, base_url),
    }
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Edit state must be a regular file at {path}.")
        # Create privately (0600 on POSIX) and publish only after a complete write.
        target = NamedTemporaryFile(dir=path.parent, delete=False)
        temp = Path(target.name)
        try:
            with target:
                target.write(json.dumps(record).encode("utf-8"))
            if force:
                temp.replace(path)
            elif os.name == "nt":
                temp.rename(path)  # Windows rename never overwrites a destination.
            else:
                path.hardlink_to(temp)
        finally:
            temp.unlink(missing_ok=True)
    except FileExistsError:
        raise ValueError(f"Refusing to overwrite {path}. Choose another output or use --force.") from None
    except OSError:
        raise ValueError(f"Could not save edit state at {path}.") from None
