import json
from pathlib import Path


def resolve_path(path, base_dir):
    target = Path(path)
    if not target.is_absolute():
        target = Path(base_dir) / target
    return target.resolve()


def read_json_object(config_path, default_config_file=None, script_dir=None, *, explicit=False):
    if config_path is not None:
        target = Path(config_path)
        relative_base = Path.cwd()
    elif default_config_file is not None:
        target = Path(default_config_file)
        relative_base = Path(script_dir) if script_dir is not None else Path.cwd()
    else:
        raise OSError("設定ファイルまたは既定設定ファイルが指定されていません")
    if not target.is_absolute():
        target = relative_base / target
    target = target.resolve()

    if not target.exists():
        if explicit:
            raise OSError(f"設定ファイルが見つかりません: {target}")
        raise OSError(f"既定設定ファイルが見つかりません: {target}")

    with target.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise ValueError("設定ファイルのルートはJSONオブジェクトにしてください")
    return raw, target, target.parent


def merge_json_config(
    defaults,
    config_path,
    default_config_file=None,
    script_dir=None,
    *,
    explicit=False,
):
    raw, target, anchor_dir = read_json_object(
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
