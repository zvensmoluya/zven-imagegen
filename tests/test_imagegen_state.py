import json
import os

import pytest

from imagegen_state import load_state, save_state, state_path


ENDPOINT = "https://private.example/v1"
TOKEN = "test-opaque-state=="


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "船.01.png"
    path.write_bytes(b"test-original-image")
    return path


def test_state_bound_to_exact_image_and_endpoint(image, capsys):
    save_state(image, ENDPOINT + "/", TOKEN, force=False)
    path = state_path(image)
    assert path.name == "船.01.png.state.json"
    assert "private.example" not in path.read_text(encoding="utf-8")
    assert load_state(image, ENDPOINT) == TOKEN
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError, match="endpoint") as err:
        load_state(image, "https://other.example/v1")
    assert TOKEN not in str(err.value) and ENDPOINT not in str(err.value)
    image.write_bytes(b"test-modified-image")
    with pytest.raises(ValueError, match="image bytes"):
        load_state(image, ENDPOINT)
    assert capsys.readouterr() == ("", "")


def test_save_preserves_existing_state_without_force(image):
    save_state(image, ENDPOINT, TOKEN, force=False)
    with pytest.raises(ValueError, match="overwrite"):
        save_state(image, ENDPOINT, "replacement", force=False)
    assert load_state(image, ENDPOINT) == TOKEN
    save_state(image, ENDPOINT, "replacement", force=True)
    assert load_state(image, ENDPOINT) == "replacement"
    assert image.read_bytes() == b"test-original-image"
    assert set(image.parent.iterdir()) == {image, state_path(image)}


@pytest.mark.parametrize("state", [None, "", "   ", 123])
def test_invalid_state_never_replaces_existing_file(image, state):
    save_state(image, ENDPOINT, TOKEN, force=False)
    with pytest.raises(ValueError):
        save_state(image, ENDPOINT, state, force=True)
    assert load_state(image, ENDPOINT) == TOKEN
    path = state_path(image)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["encrypted_edit_state"] = state
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        load_state(image, ENDPOINT)


def test_missing_or_unreadable_state_and_missing_image(image):
    path = state_path(image)
    with pytest.raises(ValueError):
        load_state(image, ENDPOINT)
    for content in (b"not json", b"\xff", b"[]", b'{"version":2}'):
        path.write_bytes(content)
        with pytest.raises(ValueError):
            load_state(image, ENDPOINT)
    with pytest.raises(ValueError, match="endpoint"):
        save_state(image, "", TOKEN, force=True)
    image.unlink()
    with pytest.raises(ValueError, match="image"):
        save_state(image, ENDPOINT, TOKEN, force=True)
    assert path.read_bytes() == b'{"version":2}'
