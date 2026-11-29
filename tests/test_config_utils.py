import json
from pathlib import Path

import pytest

from com_test_controller.config_utils import (
    merge_json_config,
    read_json_object,
    resolve_log_paths,
    resolve_path,
)


def test_resolve_path_handles_relative_absolute_and_empty_paths(tmp_path):
    base_dir = tmp_path / "base dir"
    base_dir.mkdir()
    absolute_path = base_dir / "settings.json"

    assert resolve_path("settings.json", base_dir) == absolute_path.resolve()
    assert resolve_path(absolute_path, tmp_path) == absolute_path.resolve()
    assert resolve_path("", base_dir) == base_dir.resolve()


def test_resolve_log_paths_resolves_file_under_log_directory(tmp_path):
    log_dir, log_file = resolve_log_paths("logs", "controller log.json", tmp_path)

    assert log_dir == (tmp_path / "logs").resolve()
    assert log_file == (tmp_path / "logs/controller log.json").resolve()


def test_read_json_object_resolves_explicit_relative_path_from_cwd(
    tmp_path, monkeypatch
):
    working_dir = tmp_path / "working directory"
    working_dir.mkdir()
    config_path = working_dir / "config.json"
    config_path.write_text('{"value": 1}', encoding="utf-8")
    monkeypatch.chdir(working_dir)

    raw, target, anchor_dir = read_json_object("config.json", explicit=True)

    assert raw == {"value": 1}
    assert target == config_path.resolve()
    assert anchor_dir == working_dir.resolve()


def test_read_json_object_resolves_default_relative_path_from_script_dir(
    tmp_path, monkeypatch
):
    script_dir = tmp_path / "application"
    script_dir.mkdir()
    config_path = script_dir / "default.json"
    config_path.write_text('{"value": 2}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    raw, target, anchor_dir = read_json_object(
        None,
        "default.json",
        script_dir,
    )

    assert raw == {"value": 2}
    assert target == config_path.resolve()
    assert anchor_dir == script_dir.resolve()


def test_read_json_object_reports_missing_explicit_file(tmp_path):
    config_path = tmp_path / "missing config.json"

    with pytest.raises(OSError, match="設定ファイルが見つかりません") as exc_info:
        read_json_object(config_path, explicit=True)

    assert str(config_path.resolve()) in str(exc_info.value)


def test_read_json_object_includes_path_in_json_decode_error(tmp_path):
    config_path = tmp_path / "invalid.json"
    config_path.write_text("", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError) as exc_info:
        read_json_object(config_path, explicit=True)

    assert str(config_path.resolve()) in str(exc_info.value)


def test_read_json_object_requires_object_root_and_identifies_file(tmp_path):
    config_path = tmp_path / "array.json"
    config_path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="ルートはJSONオブジェクト") as exc_info:
        read_json_object(config_path, explicit=True)

    assert str(config_path.resolve()) in str(exc_info.value)


def test_read_json_object_propagates_permission_error_with_path(
    tmp_path, monkeypatch
):
    config_path = tmp_path / "restricted.json"
    config_path.write_text("{}", encoding="utf-8")
    original_open = Path.open

    def deny_read(path, *args, **kwargs):
        if path == config_path.resolve():
            raise PermissionError(f"permission denied: {path}")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_read)

    with pytest.raises(PermissionError) as exc_info:
        read_json_object(config_path, explicit=True)

    assert str(config_path.resolve()) in str(exc_info.value)


def test_merge_json_config_applies_defaults_and_rejects_unknown_keys(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text('{"enabled": true}', encoding="utf-8")

    merged, anchor_dir = merge_json_config(
        {"enabled": False, "name": "default"},
        config_path,
        explicit=True,
    )

    assert merged == {"enabled": True, "name": "default"}
    assert anchor_dir == tmp_path.resolve()

    config_path.write_text('{"unexpected": true}', encoding="utf-8")
    with pytest.raises(ValueError, match="未対応の設定キー"):
        merge_json_config({"enabled": False}, config_path, explicit=True)
