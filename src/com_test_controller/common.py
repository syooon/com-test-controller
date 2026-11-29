import json
import logging
from pathlib import Path


LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def require_str(value, name, *, allow_empty=True, allow_newline=True):
    if not isinstance(value, str):
        raise ValueError(f"{name}は文字列にしてください")
    if not allow_empty and value == "":
        raise ValueError(f"{name}は空でない文字列にしてください")
    if not allow_newline and ("\n" in value or "\r" in value):
        raise ValueError(f"{name}に改行を含めることはできません")
    return value


def require_bool(value, name):
    if not isinstance(value, bool):
        raise ValueError(f"{name}はboolにしてください")
    return value


def require_int(value, name, *, min_value=None, max_value=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}は整数にしてください")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name}は{min_value}以上にしてください")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name}は{max_value}以下にしてください")
    return value


def require_number(value, name, *, allow_zero=True, allow_negative=None, min_value=None, max_value=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}は数値にしてください")
    value = float(value)
    if allow_negative is not None:
        raise ValueError("allow_negativeはこの実装では使用できません")
    if not allow_zero and value == 0:
        raise ValueError(f"{name}は0以外にしてください")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name}は{min_value}以上にしてください")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name}は{max_value}以下にしてください")
    return value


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


def merge_json_config(defaults, config_path, default_config_file, script_dir, *, explicit=False):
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


def clear_logger_handlers(logger):
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def make_console_handler(stream, fmt="[%(asctime)s.%(msecs)03d] %(levelname)s %(message)s"):
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATE_FORMAT))
    return handler


def make_file_handler(path, fmt="[%(asctime)s.%(msecs)03d] %(message)s"):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(Path(path), encoding="utf-8")
    handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATE_FORMAT))
    return handler


class _JsonLogFormatter(logging.Formatter):
    def format(self, record):
        timestamp = self.formatTime(record, LOG_DATE_FORMAT)
        milliseconds = f"{record.msecs:03.0f}"
        item = {
            "timestamp": f"{timestamp}.{milliseconds}",
            "level": record.levelname,
            "message": record.getMessage(),
        }
        if record.exc_info:
            item["exception"] = self.formatException(record.exc_info)
        return json.dumps(item, ensure_ascii=False)


def make_json_file_handler(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    class JsonArrayHandler(logging.FileHandler):
        def __init__(self, filename):
            super().__init__(filename, encoding="utf-8")
            self.setFormatter(_JsonLogFormatter())
            self._first = True
            stream = self.stream
            if stream is None:
                raise RuntimeError("ログファイルを開けませんでした")
            stream.seek(0)
            stream.truncate(0)
            stream.write("[")
            stream.flush()

        def emit(self, record):
            try:
                text = self.format(record)
                lock = self.lock
                if lock is not None:
                    lock.acquire()
                try:
                    stream = self.stream
                    if stream is None:
                        raise RuntimeError("ログファイルが閉じられています")
                    if not self._first:
                        stream.write(",")
                    stream.write("\n")
                    stream.write(text)
                    stream.flush()
                    self._first = False
                finally:
                    if lock is not None:
                        lock.release()
            except Exception:
                self.handleError(record)

        def close(self):
            if not getattr(self, "_closed", False):
                try:
                    lock = self.lock
                    if lock is not None:
                        lock.acquire()
                    try:
                        stream = self.stream
                        if stream is not None:
                            stream.write("\n]")
                            stream.flush()
                    finally:
                        if lock is not None:
                            lock.release()
                finally:
                    super().close()

    return JsonArrayHandler(path)
