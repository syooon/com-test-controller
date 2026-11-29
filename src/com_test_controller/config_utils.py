import json
from collections.abc import Mapping
from pathlib import Path


def resolve_path(path: str | Path, base_dir: str | Path) -> Path:
    """Resolve a path against a base directory without requiring it to exist."""
    target = Path(path)
    if not target.is_absolute():
        target = Path(base_dir) / target
    return target.resolve()


def resolve_log_paths(
    log_dir: str | Path,
    log_file: str | Path,
    base_dir: str | Path,
) -> tuple[Path, Path]:
    """Resolve the log directory against base_dir and the log file against log_dir."""
    resolved_log_dir = resolve_path(log_dir, base_dir)
    resolved_log_file = resolve_path(log_file, resolved_log_dir)
    return resolved_log_dir, resolved_log_file


def read_json_object(
    config_path: str | Path | None,
    default_config_file: str | Path | None = None,
    script_dir: str | Path | None = None,
    *,
    explicit: bool = False,
) -> tuple[dict[str, object], Path, Path]:
    if config_path is not None:
        target = resolve_path(config_path, Path.cwd())
    elif default_config_file is not None:
        relative_base = script_dir if script_dir is not None else Path.cwd()
        target = resolve_path(default_config_file, relative_base)
    else:
        raise OSError("設定ファイルまたは既定設定ファイルが指定されていません")

    if not target.exists():
        if explicit:
            raise OSError(f"設定ファイルが見つかりません: {target}")
        raise OSError(f"既定設定ファイルが見つかりません: {target}")

    try:
        with target.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except json.JSONDecodeError as exc:
        raise json.JSONDecodeError(
            f"{target}: {exc.msg}",
            exc.doc,
            exc.pos,
        ) from exc
    if not isinstance(raw, dict):
        raise ValueError(
            f"{target}: 設定ファイルのルートはJSONオブジェクトにしてください"
        )
    return raw, target, target.parent


def merge_json_config(
    defaults: Mapping[str, object],
    config_path: str | Path | None,
    default_config_file: str | Path | None = None,
    script_dir: str | Path | None = None,
    *,
    explicit: bool = False,
) -> tuple[dict[str, object], Path]:
    raw, _, anchor_dir = read_json_object(
        config_path,
        default_config_file,
        script_dir,
        explicit=explicit,
    )
    unknown_keys = set(raw) - set(defaults)
    if unknown_keys:
        raise ValueError(f"未対応の設定キーがあります: {sorted(unknown_keys)}")
    merged = dict(defaults)
    merged.update(raw)
    return merged, anchor_dir
