import argparse
import codecs
import json
import logging
import queue
import re
import select
import shlex
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from com_test_controller.config_utils import (
    read_json_object,
    resolve_log_paths as _resolve_log_paths,
    resolve_path as _resolve_path,
)
from com_test_controller.fdx import (
    FdxClient,
    build_datagram,
    build_fdx_command,
    max_fdx_data_size,
    resolve_fdx_address_family,
)
from com_test_controller.fdx_description import load_fdx_description
from com_test_controller.serial.line_endings import (
    DEFAULT_LINE_ENDING,
    require_line_ending,
)
from com_test_controller.logging_utils import (
    clear_logger_handlers,
    make_console_handler,
    make_file_handler,
    make_json_file_handler,
)
from com_test_controller.time_utils import milliseconds_to_seconds
from com_test_controller.validation import (
    require_bool,
    require_int,
    require_number,
    require_str,
)

# ============================================================
# デフォルト設定
# ============================================================

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_FILE = SCRIPT_DIR.parents[1] / "configs" / "config.json"

DEFAULT_CONTROL_CONFIG = {
    "base_dir": None,
    "sender_host": "127.0.0.1",
    "sender_port": 5000,
    "control_host": "127.0.0.1",
    "control_port": 5001,
    "startup_timeout_ms": 10000,
    "shutdown_timeout_ms": 5000,
    "connect_timeout_ms": 3000,
    "default_send_timeout_ms": 30000,
    "log_dir": "logs",
    "log_file": "controller_log.json",
}

DEFAULT_SENDER_CONFIG = {
    "base_dir": None,
    "serial_port": "/tmp/ttyV0",
    "baudrate": 115200,
    "serial_timeout_ms": 1000,
    "write_timeout_ms": 10000,
    "line_ending": DEFAULT_LINE_ENDING,
    "tcp_host": "127.0.0.1",
    "tcp_port": 5000,
    "tcp_backlog": 5,
    "tcp_accept_timeout_ms": 1000,
    "log_dir": "logs",
    "log_file": "sender.log",
    "chunk_size": 4096,
}

REQUIRED_RECEIVER_BASE_CONFIG_KEYS = frozenset(
    {
        "base_dir",
        "log_dir",
        "log_file",
    }
)

REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS = frozenset(
    {
        "port",
        "baudrate",
        "timeout_ms",
        "control_host",
        "control_port",
        "notify_timeout_ms",
    }
)
OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS = frozenset({"line_ending"})
REQUIRED_FDX_CONFIG_KEYS = frozenset({"fdx_host", "fdx_port"})
FDX_ENDPOINT_OPTIONS = frozenset(
    {
        "fdx_transport",
        "fdx_byte_order",
        "fdx_address_family",
        "fdx_description",
    }
)
SENDER_TRANSPORT_CONFIG_KEYS = frozenset(
    {"transport", "fdx_host", "fdx_port"}
) | FDX_ENDPOINT_OPTIONS
RECEIVER_CONFIG_OPTIONAL_KEYS = (
    frozenset({"transport"}) | REQUIRED_FDX_CONFIG_KEYS | FDX_ENDPOINT_OPTIONS
)


def _validate_fdx_options(cfg, normalized, location, anchor_dir):
    fdx_transport = require_str(
        cfg.get("fdx_transport", "udp"),
        f"{location}.fdx_transport",
        allow_empty=False,
    )
    if fdx_transport not in {"udp", "tcp"}:
        raise ValueError(f"{location}.fdx_transportはudpまたはtcpにしてください")
    byte_order = require_str(
        cfg.get("fdx_byte_order", "little"),
        f"{location}.fdx_byte_order",
        allow_empty=False,
    )
    if byte_order not in {"little", "big"}:
        raise ValueError(f"{location}.fdx_byte_orderはlittleまたはbigにしてください")
    address_family = require_str(
        cfg.get("fdx_address_family", "auto"),
        f"{location}.fdx_address_family",
        allow_empty=False,
    )
    if address_family not in {"auto", "ipv4", "ipv6"}:
        raise ValueError(
            f"{location}.fdx_address_familyはauto、ipv4、ipv6のいずれかにしてください"
        )
    normalized["fdx_transport"] = fdx_transport
    normalized["fdx_byte_order"] = byte_order
    normalized["fdx_address_family"] = address_family
    if "fdx_description" in cfg:
        description_file = require_str(
            cfg["fdx_description"],
            f"{location}.fdx_description",
            allow_empty=False,
        )
        description_path = _resolve_path(description_file, anchor_dir)
        if not description_path.is_file():
            raise FileNotFoundError(
                f"{location}.fdx_descriptionが見つかりません: {description_path}"
            )
        load_fdx_description(description_path)
        normalized["fdx_description"] = str(description_path)


def _fdx_address_family(endpoint_config):
    return resolve_fdx_address_family(
        endpoint_config["fdx_host"],
        endpoint_config.get("fdx_address_family", "auto"),
    )


def _fdx_description(endpoint_config, location):
    path = endpoint_config.get("fdx_description")
    if path is None:
        raise ValueError(f"{location}にはfdx_descriptionの設定が必要です")
    return load_fdx_description(path)


def _fdx_max_data_size(endpoint_config):
    return max_fdx_data_size(
        endpoint_config.get("fdx_transport", "udp"),
        _fdx_address_family(endpoint_config),
    )


# Logger
logger = logging.getLogger("control")


# ============================================================
# ユーティリティ・バリデーションヘルパー
# ============================================================


def format_time(epoch=None):
    """ISO 8601形式(ミリ秒・タイムゾーン付き)の文字列を返す"""

    if epoch is None:
        moment = datetime.now()
    else:
        moment = datetime.fromtimestamp(epoch)

    return moment.astimezone().isoformat(timespec="milliseconds")


def _monotonic_ms() -> float:
    return time.monotonic_ns() / 1_000_000


def is_match(received, expected, match_type):
    """受信データと期待値を比較する"""

    if match_type == "exact":
        return received == expected

    if match_type == "contains":
        return expected in received

    if match_type == "regex":
        return re.search(expected, received) is not None

    raise ValueError(f"未対応のmatch指定です: {match_type}")


# ============================================================
# 設定読み込み
# ============================================================


@dataclass(frozen=True)
class ControlConfig:
    base_dir: Path
    sender_module: str
    receiver_module: str
    log_dir: Path
    log_file: Path
    control_host: str
    control_port: int
    startup_timeout_ms: float
    shutdown_timeout_ms: float
    connect_timeout_ms: float
    default_send_timeout_ms: float
    senders: dict = field(default_factory=dict)
    receivers: dict = field(default_factory=dict)


def _normalize_child_base_dir(child_cfg, anchor_dir):
    """一時設定ファイル経由でも相対パスが狂わないようbase_dirを絶対パス化する"""

    normalized = dict(child_cfg)
    raw_base_dir = normalized.get("base_dir")

    if raw_base_dir is None or raw_base_dir == "":
        normalized["base_dir"] = str(anchor_dir)
    else:
        require_str(raw_base_dir, "child.base_dir", allow_empty=False)
        normalized["base_dir"] = str(_resolve_path(raw_base_dir, anchor_dir))

    return normalized


def _resolve_child_log_paths(normalized, name, role):
    base_dir = Path(
        require_str(
            normalized["base_dir"],
            f"{role}.{name}.base_dir",
            allow_empty=False,
        )
    )
    log_dir_raw = require_str(
        normalized["log_dir"], f"{role}.{name}.log_dir", allow_empty=False
    )
    log_file_raw = require_str(
        normalized["log_file"], f"{role}.{name}.log_file", allow_empty=False
    )
    log_dir, log_file = _resolve_log_paths(log_dir_raw, log_file_raw, base_dir)
    normalized["log_dir"] = str(log_dir)
    normalized["log_file"] = str(log_file)


def _named_config_items(section, section_name):
    if isinstance(section, list):
        if not section:
            raise ValueError(f"{section_name}は1件以上を含むJSON配列にしてください")

        items = []
        seen_names = set()
        for index, cfg in enumerate(section, start=1):
            if not isinstance(cfg, dict):
                raise ValueError(
                    f"{section_name}[{index}]はJSONオブジェクトにしてください"
                )
            if "name" not in cfg:
                raise ValueError(f"{section_name}[{index}].nameは必須です")

            name = require_str(
                cfg["name"],
                f"{section_name}[{index}].name",
                allow_empty=False,
            )
            if name in seen_names:
                raise ValueError(f"{section_name}内でnameが重複しています: {name}")
            seen_names.add(name)

            config = dict(cfg)
            del config["name"]
            items.append((name, config))
        return items

    if isinstance(section, dict) and section:
        return list(section.items())

    raise ValueError(
        f"{section_name}は1件以上を含むJSON配列またはJSONオブジェクトにしてください"
    )


def _parse_senders_section(raw, anchor_dir, default_host, default_port):
    """senders(複数) または sender(単数) を dict[name, dict] へ正規化する"""

    if "senders" in raw and "sender" in raw:
        raise ValueError("config.sendersとconfig.senderは同時に指定できません")

    if "senders" in raw:
        items = _named_config_items(raw["senders"], "config.senders")
    elif "sender" in raw:
        section = raw["sender"]
        if not isinstance(section, dict):
            raise ValueError("config.senderはJSONオブジェクトにしてください")
        items = [("default", section)]
    else:
        items = [("default", {})]

    senders = {}
    used_endpoints = set()

    for name, cfg in items:
        require_str(name, "sender名", allow_empty=False)
        if not isinstance(cfg, dict):
            raise ValueError(f"config.senders.{name}はJSONオブジェクトにしてください")

        allowed_keys = set(DEFAULT_SENDER_CONFIG) | SENDER_TRANSPORT_CONFIG_KEYS
        unknown_keys = set(cfg) - allowed_keys
        if unknown_keys:
            raise ValueError(
                f"config.senders.{name}に未対応のキーがあります: {sorted(unknown_keys)}"
            )

        normalized = dict(DEFAULT_SENDER_CONFIG)
        normalized.update(cfg)
        transport = require_str(
            cfg.get("transport", "serial"),
            f"senders.{name}.transport",
            allow_empty=False,
        )
        if transport not in {"serial", "fdx"}:
            raise ValueError(
                f"senders.{name}.transportはserialまたはfdxにしてください"
            )
        normalized["transport"] = transport
        normalized = _normalize_child_base_dir(normalized, anchor_dir)
        if transport == "serial":
            unsupported_fdx_options = set(cfg) & FDX_ENDPOINT_OPTIONS
            if unsupported_fdx_options:
                raise ValueError(
                    f"senders.{name}のFDX設定はtransport=fdxの場合のみ指定できます: "
                    f"{sorted(unsupported_fdx_options)}"
                )
            host = normalized["tcp_host"] = cfg.get("tcp_host", default_host)
            port = normalized["tcp_port"] = cfg.get("tcp_port", default_port)

            require_str(host, f"senders.{name}.tcp_host", allow_empty=False)
            require_int(port, f"senders.{name}.tcp_port", min_value=1, max_value=65535)
            require_str(normalized["serial_port"], f"senders.{name}.serial_port", allow_empty=False)
            require_int(normalized["baudrate"], f"senders.{name}.baudrate", min_value=1)
            require_number(normalized["serial_timeout_ms"], f"senders.{name}.serial_timeout_ms", allow_zero=True)
            require_number(normalized["write_timeout_ms"], f"senders.{name}.write_timeout_ms", allow_zero=True)
            normalized["line_ending"] = require_line_ending(
                normalized["line_ending"],
                f"senders.{name}.line_ending",
            )
            require_int(normalized["tcp_backlog"], f"senders.{name}.tcp_backlog", min_value=1)
            require_number(normalized["tcp_accept_timeout_ms"], f"senders.{name}.tcp_accept_timeout_ms", allow_zero=False)
            require_int(normalized["chunk_size"], f"senders.{name}.chunk_size", min_value=1)
            endpoint = (host, port)
            if endpoint in used_endpoints:
                raise ValueError(
                    f"senders.{name}の待受アドレスが重複しています: {host}:{port}"
                )
            used_endpoints.add(endpoint)
        else:
            missing_fdx_keys = REQUIRED_FDX_CONFIG_KEYS - set(cfg)
            if missing_fdx_keys:
                raise ValueError(
                    f"config.senders.{name}にFDX必須キーが不足しています: "
                    f"{sorted(missing_fdx_keys)}"
                )
            normalized["fdx_host"] = require_str(
                cfg["fdx_host"],
                f"senders.{name}.fdx_host",
                allow_empty=False,
            )
            normalized["fdx_port"] = require_int(
                cfg["fdx_port"],
                f"senders.{name}.fdx_port",
                min_value=1,
                max_value=65535,
            )
            _validate_fdx_options(cfg, normalized, f"senders.{name}", anchor_dir)
        _resolve_child_log_paths(normalized, name, "senders")

        senders[name] = normalized

    return senders


def _parse_receivers_section(raw, anchor_dir):
    """receivers(複数) または receiver(単数) を dict[name, dict] へ正規化する"""

    if "receivers" in raw and "receiver" in raw:
        raise ValueError("config.receiversとconfig.receiverは同時に指定できません")

    if "receivers" in raw:
        items = _named_config_items(raw["receivers"], "config.receivers")
    elif "receiver" in raw:
        section = raw["receiver"]
        if not isinstance(section, dict):
            raise ValueError("config.receiverはJSONオブジェクトにしてください")
        items = [("default", section)]
    else:
        items = [("default", {})]

    receivers = {}

    for name, cfg in items:
        require_str(name, "receiver名", allow_empty=False)
        if not isinstance(cfg, dict):
            raise ValueError(f"config.receivers.{name}はJSONオブジェクトにしてください")

        transport = require_str(
            cfg.get("transport", "serial"),
            f"receivers.{name}.transport",
            allow_empty=False,
        )
        if transport not in {"serial", "fdx"}:
            raise ValueError(
                f"receivers.{name}.transportはserialまたはfdxにしてください"
            )

        required_keys = set(REQUIRED_RECEIVER_BASE_CONFIG_KEYS)
        if transport == "serial":
            required_keys.update(REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS)
        else:
            required_keys.update(REQUIRED_FDX_CONFIG_KEYS)

        allowed_keys = (
            set(REQUIRED_RECEIVER_BASE_CONFIG_KEYS)
            | set(REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS)
            | set(RECEIVER_CONFIG_OPTIONAL_KEYS)
        )
        if transport == "serial":
            allowed_keys.update(OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS)
        missing_keys = required_keys - set(cfg)
        unknown_keys = set(cfg) - allowed_keys
        if missing_keys:
            raise ValueError(
                f"config.receivers.{name}に必須のキーが不足しています: "
                f"{sorted(missing_keys)}"
            )
        if unknown_keys:
            raise ValueError(
                f"config.receivers.{name}に未対応のキーがあります: {sorted(unknown_keys)}"
            )

        normalized = dict(cfg)
        normalized["transport"] = transport
        receiver_base_dir = require_str(
            cfg["base_dir"],
            f"receivers.{name}.base_dir",
            allow_empty=False,
        )
        normalized["base_dir"] = str(_resolve_path(receiver_base_dir, anchor_dir))
        normalized["name"] = name

        if transport == "serial":
            unsupported_fdx_options = set(cfg) & FDX_ENDPOINT_OPTIONS
            if unsupported_fdx_options:
                raise ValueError(
                    f"receivers.{name}のFDX設定はtransport=fdxの場合のみ指定できます: "
                    f"{sorted(unsupported_fdx_options)}"
                )
            normalized["line_ending"] = require_line_ending(
                cfg.get("line_ending", DEFAULT_LINE_ENDING),
                f"receivers.{name}.line_ending",
            )
            require_str(normalized["port"], f"receivers.{name}.port", allow_empty=False)
            require_int(normalized["baudrate"], f"receivers.{name}.baudrate", min_value=1)
            require_number(normalized["timeout_ms"], f"receivers.{name}.timeout_ms", allow_zero=True)
            require_str(normalized["control_host"], f"receivers.{name}.control_host", allow_empty=False)
            require_int(normalized["control_port"], f"receivers.{name}.control_port", min_value=1, max_value=65535)
            require_number(normalized["notify_timeout_ms"], f"receivers.{name}.notify_timeout_ms", allow_zero=False)
        else:
            normalized["fdx_host"] = require_str(
                cfg["fdx_host"],
                f"receivers.{name}.fdx_host",
                allow_empty=False,
            )
            normalized["fdx_port"] = require_int(
                cfg["fdx_port"],
                f"receivers.{name}.fdx_port",
                min_value=1,
                max_value=65535,
            )
            _validate_fdx_options(cfg, normalized, f"receivers.{name}", anchor_dir)
        _resolve_child_log_paths(normalized, name, "receivers")

        receivers[name] = normalized

    return receivers


def load_config(config_path=None, *, explicit=False):
    """統合JSON設定ファイル(control / senders / receivers)を読み込む"""

    merged_control = dict(DEFAULT_CONTROL_CONFIG)
    raw, _, anchor_dir = read_json_object(
        config_path,
        DEFAULT_CONFIG_FILE,
        SCRIPT_DIR,
        explicit=explicit,
    )

    if raw:
        allowed_sections = {"control", "sender", "senders", "receiver", "receivers"}
        unknown_sections = set(raw.keys()) - allowed_sections
        if unknown_sections:
            raise ValueError(
                f"未対応の設定セクションが含まれています: {sorted(unknown_sections)}"
            )

        if "control" in raw:
            if not isinstance(raw["control"], dict):
                raise ValueError("config.controlはJSONオブジェクトにしてください")
            unknown_keys = set(raw["control"].keys()) - set(
                DEFAULT_CONTROL_CONFIG.keys()
            )
            if unknown_keys:
                raise ValueError(
                    f"config.controlに未対応のキーがあります: {sorted(unknown_keys)}"
                )
            merged_control.update(raw["control"])

    raw_base_dir = merged_control["base_dir"]
    if raw_base_dir is None or raw_base_dir == "":
        base_dir = anchor_dir
    else:
        require_str(raw_base_dir, "control.base_dir", allow_empty=False)
        base_dir = _resolve_path(raw_base_dir, anchor_dir)

    log_dir_raw = require_str(
        merged_control["log_dir"], "control.log_dir", allow_empty=False
    )
    log_dir = _resolve_path(log_dir_raw, base_dir)

    log_file_raw = require_str(
        merged_control["log_file"], "control.log_file", allow_empty=False
    )
    log_file = _resolve_path(log_file_raw, log_dir)

    default_sender_host = require_str(
        merged_control["sender_host"], "control.sender_host", allow_empty=False
    )
    default_sender_port = require_int(
        merged_control["sender_port"],
        "control.sender_port",
        min_value=1,
        max_value=65535,
    )
    control_host = require_str(
        merged_control["control_host"], "control.control_host", allow_empty=False
    )
    control_port = require_int(
        merged_control["control_port"],
        "control.control_port",
        min_value=1,
        max_value=65535,
    )

    senders = _parse_senders_section(
        raw, anchor_dir, default_sender_host, default_sender_port
    )
    receivers = _parse_receivers_section(raw, anchor_dir)

    return ControlConfig(
        base_dir=base_dir,
        sender_module="com_test_controller.serial.sender",
        receiver_module="com_test_controller.serial.receiver",
        log_dir=log_dir,
        log_file=log_file,
        control_host=control_host,
        control_port=control_port,
        startup_timeout_ms=require_number(
            merged_control["startup_timeout_ms"],
            "control.startup_timeout_ms",
            allow_zero=False,
        ),
        shutdown_timeout_ms=require_number(
            merged_control["shutdown_timeout_ms"],
            "control.shutdown_timeout_ms",
            allow_zero=False,
        ),
        connect_timeout_ms=require_number(
            merged_control["connect_timeout_ms"],
            "control.connect_timeout_ms",
            allow_zero=False,
        ),
        default_send_timeout_ms=require_number(
            merged_control["default_send_timeout_ms"],
            "control.default_send_timeout_ms",
            allow_zero=False,
        ),
        senders=senders,
        receivers=receivers,
    )


# ============================================================
# ログ
# ============================================================


def setup_logger(config):
    config.log_dir.mkdir(parents=True, exist_ok=True)
    config.log_file.parent.mkdir(parents=True, exist_ok=True)

    clear_logger_handlers(logger)
    logger.setLevel(logging.INFO)
    fmt = "[%(asctime)s.%(msecs)03d] %(levelname)s %(message)s"
    logger.addHandler(make_json_file_handler(config.log_file))
    logger.addHandler(make_console_handler(sys.stdout, fmt))

    return logger


def prepare_run_logs(config, scenario_path, run_started_at):
    """実行ごとのログフォルダーを作成して各設定へ反映する"""

    stamp = datetime.fromtimestamp(run_started_at).strftime("%Y%m%d%H%M%S")
    run_log_dir = config.log_dir / f"{scenario_path.stem}_{stamp}"
    run_log_dir.mkdir(parents=True, exist_ok=True)

    control_log_file = run_log_dir / config.log_file.name

    senders = {}
    for name, sender_config in config.senders.items():
        sender_run_config = dict(sender_config)
        sender_run_config["log_dir"] = str(run_log_dir)
        sender_run_config["log_file"] = str(
            run_log_dir / Path(sender_config["log_file"]).name
        )
        senders[name] = sender_run_config

    receivers = {}
    for name, receiver_config in config.receivers.items():
        receiver_run_config = dict(receiver_config)
        receiver_run_config["log_dir"] = str(run_log_dir)
        receiver_run_config["log_file"] = str(
            run_log_dir / Path(receiver_config["log_file"]).name
        )
        receivers[name] = receiver_run_config

    run_config = replace(
        config,
        log_dir=run_log_dir,
        log_file=control_log_file,
        senders=senders,
        receivers=receivers,
    )

    return run_config, run_log_dir


# ============================================================
# シナリオ読み込み・事前検証
# ============================================================


def load_scenario(path):
    """JSONシナリオを読み込む"""

    with path.open(
        "r",
        encoding="utf-8",
    ) as file:
        scenario = json.load(file)

    if not isinstance(scenario, dict):
        raise ValueError("シナリオのルートはJSONオブジェクトにしてください")

    if not isinstance(scenario.get("steps"), list):
        raise ValueError("scenario.stepsは配列で指定してください")

    return scenario


def _resolve_target_name(step, key, available_names, step_index, *, allow_all=False):
    """ステップで指定された sender / receiver 名を検証・解決する"""

    specified = step.get(key)

    if specified is None:
        if len(available_names) == 1:
            return next(iter(available_names))
        if allow_all:
            return None
        raise ValueError(
            f"step {step_index}: 複数の{key}が存在するため '{key}' の指定が必須です "
            f"(候補: {sorted(available_names)})"
        )

    require_str(specified, f"step {step_index}: {key}", allow_empty=False)

    if specified not in available_names:
        raise ValueError(
            f"step {step_index}: 未定義の{key} '{specified}' です "
            f"(候補: {sorted(available_names)})"
        )

    return specified


def _validate_target_transport(step, key, configs, step_index, expected_transport):
    name = _resolve_target_name(step, key, set(configs), step_index)
    transport = configs[name].get("transport", "serial")
    if transport != expected_transport:
        raise ValueError(
            f"step {step_index}: {key} '{name}' は{expected_transport} transportが必要です"
        )
    return name


def _resolve_scenario_file(file_name, config, step_index, base_dir=None):
    file_name = require_str(
        file_name,
        f"step {step_index}: send_file.file",
        allow_newline=False,
        allow_empty=False,
    )
    path = Path(file_name).expanduser()
    if not path.is_absolute():
        path_base_dir = config.base_dir if base_dir is None else base_dir
        path = Path(path_base_dir) / path
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(
            f"step {step_index}: send_fileのファイルがありません: {path}"
        )
    return path


def _reject_legacy_time_keys(values, key_map, location):
    for old_key, new_key in key_map.items():
        if old_key in values:
            raise ValueError(
                f"{location}.{old_key}はミリ秒指定の{new_key}に変更してください"
            )


def validate_scenario(
    scenario, config, default_send_timeout_ms=None, scenario_dir=None
):
    """シナリオ全体を実行前に検証する(Fail-Fast)"""

    settings = scenario.get("settings", {})

    if not isinstance(settings, dict):
        raise ValueError("scenario.settingsはJSONオブジェクトにしてください")

    _reject_legacy_time_keys(
        settings,
        {
            "default_timeout": "default_timeout_ms",
            "send_timeout": "send_timeout_ms",
        },
        "settings",
    )
    if default_send_timeout_ms is None:
        default_send_timeout_ms = config.default_send_timeout_ms

    require_bool(
        settings.get("stop_on_error", True),
        "settings.stop_on_error",
    )
    require_number(
        settings.get("default_timeout_ms", 10000),
        "settings.default_timeout_ms",
        allow_zero=True,
    )
    require_number(
        settings.get("send_timeout_ms", default_send_timeout_ms),
        "settings.send_timeout_ms",
        allow_zero=False,
    )

    receiver_names = set(config.receivers.keys())

    for index, step in enumerate(scenario["steps"], start=1):
        if not isinstance(step, dict):
            raise ValueError(
                f"step {index}: 各steps要素はJSONオブジェクトにしてください"
            )

        step_type = step.get("type")

        if step_type == "comment":
            if "text" in step:
                require_str(step["text"], f"step {index}: comment.text")

        elif step_type == "send_text":
            _validate_target_transport(
                step, "sender", config.senders, index, "serial"
            )
            _reject_legacy_time_keys(
                step,
                {"timeout": "timeout_ms", "interval": "interval_ms"},
                f"step {index}: send_text",
            )

            if "text" not in step:
                raise ValueError(f"step {index}: send_text.textは必須です")

            require_str(
                step["text"],
                f"step {index}: send_text.text",
                allow_newline=False,
            )
            require_int(
                step.get("repeat", 1),
                f"step {index}: send_text.repeat",
                min_value=1,
            )
            require_number(
                step.get("interval_ms", 0),
                f"step {index}: send_text.interval_ms",
                allow_zero=True,
            )

            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: send_text.timeout_ms",
                    allow_zero=False,
                )

        elif step_type == "send_file":
            _validate_target_transport(
                step, "sender", config.senders, index, "serial"
            )
            _reject_legacy_time_keys(
                step,
                {"timeout": "timeout_ms"},
                f"step {index}: send_file",
            )
            if "file" not in step:
                raise ValueError(f"step {index}: send_file.fileは必須です")

            _resolve_scenario_file(
                step["file"], config, index, base_dir=scenario_dir
            )

            if "encoding" in step:
                encoding = require_str(
                    step["encoding"],
                    f"step {index}: send_file.encoding",
                    allow_newline=False,
                    allow_empty=False,
                )
                try:
                    codecs.lookup(encoding)
                except LookupError as exc:
                    raise ValueError(
                        f"step {index}: 未対応の文字コードです: {encoding}"
                    ) from exc

            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: send_file.timeout_ms",
                    allow_zero=False,
                )

        elif step_type in ("start_measurement", "stop_measurement"):
            _validate_target_transport(step, "sender", config.senders, index, "fdx")

        elif step_type == "send_fdx":
            sender_name = _validate_target_transport(
                step, "sender", config.senders, index, "fdx"
            )
            require_int(
                step.get("group_id"),
                f"step {index}: send_fdx.group_id",
                min_value=0,
                max_value=65535,
            )
            data_hex = require_str(
                step.get("data_hex"),
                f"step {index}: send_fdx.data_hex",
                allow_empty=False,
                allow_newline=False,
            )
            try:
                data = bytes.fromhex(data_hex)
            except ValueError as exc:
                raise ValueError(
                    f"step {index}: send_fdx.data_hexは16進数で指定してください"
                ) from exc
            if not data:
                raise ValueError(f"step {index}: send_fdx.data_hexは空にできません")
            maximum_data_size = _fdx_max_data_size(config.senders[sender_name])
            if len(data) > maximum_data_size:
                raise ValueError(f"step {index}: send_fdx.data_hexが長すぎます")

        elif step_type == "send_fdx_fields":
            sender_name = _validate_target_transport(
                step, "sender", config.senders, index, "fdx"
            )
            group_id = require_int(
                step.get("group_id"),
                f"step {index}: send_fdx_fields.group_id",
                min_value=0,
                max_value=65535,
            )
            endpoint_config = config.senders[sender_name]
            description = _fdx_description(
                endpoint_config,
                f"step {index}: send_fdx_fields",
            )
            values = description.normalize_values(
                group_id,
                step.get("values"),
                require_all=True,
            )
            data = description.encode_group(
                group_id,
                values,
                endpoint_config.get("fdx_byte_order", "little"),
            )
            if len(data) > _fdx_max_data_size(endpoint_config):
                raise ValueError(f"step {index}: send_fdx_fieldsのデータが長すぎます")
            command = build_fdx_command(
                "data_exchange",
                byte_order=endpoint_config.get("fdx_byte_order", "little"),
                group_id=group_id,
                data=data,
            )
            try:
                build_datagram(
                    [command],
                    transport=endpoint_config.get("fdx_transport", "udp"),
                    byte_order=endpoint_config.get("fdx_byte_order", "little"),
                    address_family=_fdx_address_family(endpoint_config),
                )
            except ValueError as exc:
                raise ValueError(f"step {index}: {exc}") from exc

        elif step_type == "send_fdx_commands":
            sender_name = _validate_target_transport(
                step, "sender", config.senders, index, "fdx"
            )
            commands = step.get("commands")
            if not isinstance(commands, list) or not commands:
                raise ValueError(
                    f"step {index}: send_fdx_commands.commandsは1件以上必要です"
                )

            endpoint_config = config.senders[sender_name]
            encoded_commands = []
            allowed_command_fields = {
                "data_exchange": {"group_id", "data_hex"},
                "data_request": {"group_id"},
                "start_measurement": set(),
                "stop_measurement": set(),
                "key": {"key_code"},
                "free_running_request": {
                    "group_id",
                    "flags",
                    "cycle_time_ns",
                    "first_duration_ns",
                },
                "free_running_cancel": {"group_id"},
                "status_request": set(),
                "increment_time": {"timestep_ns"},
            }
            for command_index, command in enumerate(commands, start=1):
                command_path = (
                    f"step {index}: send_fdx_commands.commands[{command_index}]"
                )
                if not isinstance(command, dict):
                    raise ValueError(f"{command_path}はJSONオブジェクトにしてください")
                command_type = require_str(
                    command.get("type"),
                    f"{command_path}.type",
                    allow_empty=False,
                )
                if command_type not in allowed_command_fields:
                    raise ValueError(
                        f"{command_path}.typeは未対応です: {command_type}"
                    )

                fields = dict(command)
                del fields["type"]
                expected_fields = allowed_command_fields[command_type]
                unknown_fields = set(fields) - expected_fields
                if unknown_fields:
                    raise ValueError(
                        f"{command_path}に未対応のキーがあります: "
                        f"{sorted(unknown_fields)}"
                    )
                if command_type == "data_exchange":
                    data_hex = require_str(
                        fields.pop("data_hex", None),
                        f"{command_path}.data_hex",
                        allow_empty=False,
                        allow_newline=False,
                    )
                    try:
                        fields["data"] = bytes.fromhex(data_hex)
                    except ValueError as exc:
                        raise ValueError(
                            f"{command_path}.data_hexは16進数で指定してください"
                        ) from exc
                    if not fields["data"]:
                        raise ValueError(f"{command_path}.data_hexは空にできません")

                try:
                    encoded_commands.append(
                        build_fdx_command(
                            command_type,
                            byte_order=endpoint_config.get(
                                "fdx_byte_order", "little"
                            ),
                            **fields,
                        )
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{command_path}: {exc}") from exc

            try:
                build_datagram(
                    encoded_commands,
                    transport=endpoint_config.get("fdx_transport", "udp"),
                    byte_order=endpoint_config.get("fdx_byte_order", "little"),
                    address_family=_fdx_address_family(endpoint_config),
                )
            except ValueError as exc:
                raise ValueError(f"step {index}: {exc}") from exc

        elif step_type == "call_fdx_function":
            sender_name = _validate_target_transport(
                step, "sender", config.senders, index, "fdx"
            )
            function_id = require_int(
                step.get("function_id"),
                f"step {index}: call_fdx_function.function_id",
                min_value=0,
                max_value=65535,
            )
            request_id = require_int(
                step.get("request_id"),
                f"step {index}: call_fdx_function.request_id",
                min_value=0,
                max_value=65535,
            )
            data_hex = require_str(
                step.get("data_hex", ""),
                f"step {index}: call_fdx_function.data_hex",
                allow_newline=False,
            )
            try:
                data = bytes.fromhex(data_hex)
            except ValueError as exc:
                raise ValueError(
                    f"step {index}: call_fdx_function.data_hexは16進数で指定してください"
                ) from exc
            one_way = require_bool(
                step.get("one_way", False),
                f"step {index}: call_fdx_function.one_way",
            )
            expected_data = None
            if "expected_data_hex" in step:
                if one_way:
                    raise ValueError(
                        f"step {index}: one_way=trueではexpected_data_hexを指定できません"
                    )
                expected_data_hex = require_str(
                    step["expected_data_hex"],
                    f"step {index}: call_fdx_function.expected_data_hex",
                    allow_newline=False,
                )
                try:
                    expected_data = bytes.fromhex(expected_data_hex)
                except ValueError as exc:
                    raise ValueError(
                        f"step {index}: call_fdx_function.expected_data_hexは"
                        "16進数で指定してください"
                    ) from exc

            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: call_fdx_function.timeout_ms",
                    allow_zero=False,
                )
            elif not one_way:
                require_number(
                    settings.get("default_timeout_ms", 10000),
                    f"step {index}: call_fdx_function.timeout_ms",
                    allow_zero=False,
                )

            endpoint_config = config.senders[sender_name]
            try:
                command = build_fdx_command(
                    "function_call",
                    byte_order=endpoint_config.get("fdx_byte_order", "little"),
                    function_id=function_id,
                    request_id=request_id,
                    data=data,
                )
                build_datagram(
                    [command],
                    transport=endpoint_config.get("fdx_transport", "udp"),
                    byte_order=endpoint_config.get("fdx_byte_order", "little"),
                    address_family=_fdx_address_family(endpoint_config),
                )
            except ValueError as exc:
                raise ValueError(f"step {index}: {exc}") from exc

        elif step_type == "wait":
            _reject_legacy_time_keys(
                step,
                {"seconds": "milliseconds"},
                f"step {index}: wait",
            )
            if "milliseconds" not in step:
                raise ValueError(f"step {index}: wait.millisecondsは必須です")

            require_number(
                step["milliseconds"],
                f"step {index}: wait.milliseconds",
                allow_zero=True,
            )

        elif step_type == "wait_for":
            _validate_target_transport(
                step, "receiver", config.receivers, index, "serial"
            )
            _reject_legacy_time_keys(
                step,
                {"timeout": "timeout_ms"},
                f"step {index}: wait_for",
            )

            if "text" not in step:
                raise ValueError(f"step {index}: wait_for.textは必須です")

            expected = require_str(step["text"], f"step {index}: wait_for.text")
            match_type = step.get("match", "exact")

            if match_type not in ("exact", "contains", "regex"):
                raise ValueError(f"step {index}: 未対応のmatch指定です: {match_type}")

            if match_type == "regex":
                re.compile(expected)

            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: wait_for.timeout_ms",
                    allow_zero=True,
                )

            on_timeout = step.get("on_timeout", "stop")

            if on_timeout not in ("stop", "continue"):
                raise ValueError(
                    f"step {index}: wait_for.on_timeoutはstopまたはcontinueです"
                )

        elif step_type == "wait_for_all":
            _reject_legacy_time_keys(
                step,
                {"timeout": "timeout_ms"},
                f"step {index}: wait_for_all",
            )
            checks = step.get("checks")
            if not isinstance(checks, list) or len(checks) < 2:
                raise ValueError(
                    f"step {index}: wait_for_all.checksは2件以上必要です"
                )

            checked_receivers = set()
            for check_index, check in enumerate(checks, start=1):
                if not isinstance(check, dict):
                    raise ValueError(
                        f"step {index}: wait_for_all.checks[{check_index}]"
                        "はJSONオブジェクトにしてください"
                    )

                receiver_name = _validate_target_transport(
                    check,
                    "receiver",
                    config.receivers,
                    index,
                    "serial",
                )
                if receiver_name in checked_receivers:
                    raise ValueError(
                        f"step {index}: wait_for_all.checksにreceiver "
                        f"'{receiver_name}'が重複しています"
                    )
                checked_receivers.add(receiver_name)

                check_path = f"step {index}: wait_for_all.checks[{check_index}]"
                if "text" not in check:
                    raise ValueError(f"{check_path}.textは必須です")
                expected = require_str(check["text"], f"{check_path}.text")
                match_type = check.get("match", "exact")
                if match_type not in ("exact", "contains", "regex"):
                    raise ValueError(
                        f"{check_path}.matchはexact、contains、regexの"
                        "いずれかにしてください"
                    )
                if match_type == "regex":
                    re.compile(expected)

            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: wait_for_all.timeout_ms",
                    allow_zero=True,
                )

            on_timeout = step.get("on_timeout", "stop")
            if on_timeout not in ("stop", "continue"):
                raise ValueError(
                    f"step {index}: wait_for_all.on_timeoutはstopまたはcontinueです"
                )

        elif step_type == "wait_for_fdx":
            receiver_name = _validate_target_transport(
                step, "receiver", config.receivers, index, "fdx"
            )
            require_int(
                step.get("group_id"),
                f"step {index}: wait_for_fdx.group_id",
                min_value=0,
                max_value=65535,
            )
            data_hex = require_str(
                step.get("data_hex"),
                f"step {index}: wait_for_fdx.data_hex",
                allow_empty=False,
                allow_newline=False,
            )
            try:
                data = bytes.fromhex(data_hex)
                if not data:
                    raise ValueError("empty")
            except ValueError as exc:
                raise ValueError(
                    f"step {index}: wait_for_fdx.data_hexは空でない16進数で指定してください"
                ) from exc
            maximum_data_size = _fdx_max_data_size(config.receivers[receiver_name])
            if len(data) > maximum_data_size:
                raise ValueError(f"step {index}: wait_for_fdx.data_hexが長すぎます")
            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: wait_for_fdx.timeout_ms",
                    allow_zero=False,
                )
            on_timeout = step.get("on_timeout", "stop")
            if on_timeout not in ("stop", "continue"):
                raise ValueError(
                    f"step {index}: wait_for_fdx.on_timeoutはstopまたはcontinueです"
                )

        elif step_type == "wait_for_fdx_fields":
            receiver_name = _validate_target_transport(
                step, "receiver", config.receivers, index, "fdx"
            )
            group_id = require_int(
                step.get("group_id"),
                f"step {index}: wait_for_fdx_fields.group_id",
                min_value=0,
                max_value=65535,
            )
            endpoint_config = config.receivers[receiver_name]
            description = _fdx_description(
                endpoint_config,
                f"step {index}: wait_for_fdx_fields",
            )
            expected = description.normalize_values(
                group_id,
                step.get("expected"),
            )
            if len(expected) != len(step["expected"]):
                raise ValueError(
                    f"step {index}: wait_for_fdx_fields.expectedは空にできません"
                )
            group = description.get_group(group_id)
            if group.size > _fdx_max_data_size(endpoint_config):
                raise ValueError(
                    f"step {index}: wait_for_fdx_fieldsのデータグループが大きすぎます"
                )
            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: wait_for_fdx_fields.timeout_ms",
                    allow_zero=False,
                )
            else:
                require_number(
                    settings.get("default_timeout_ms", 10000),
                    f"step {index}: wait_for_fdx_fields.timeout_ms",
                    allow_zero=False,
                )
            on_timeout = step.get("on_timeout", "stop")
            if on_timeout not in ("stop", "continue"):
                raise ValueError(
                    f"step {index}: wait_for_fdx_fields.on_timeoutはstopまたはcontinueです"
                )

        elif step_type == "wait_for_fdx_stream":
            sender_name = _validate_target_transport(
                step, "sender", config.senders, index, "fdx"
            )
            require_int(
                step.get("group_id"),
                f"step {index}: wait_for_fdx_stream.group_id",
                min_value=0,
                max_value=65535,
            )
            data_hex = require_str(
                step.get("data_hex"),
                f"step {index}: wait_for_fdx_stream.data_hex",
                allow_empty=False,
                allow_newline=False,
            )
            try:
                data = bytes.fromhex(data_hex)
            except ValueError as exc:
                raise ValueError(
                    f"step {index}: wait_for_fdx_stream.data_hexは"
                    "16進数で指定してください"
                ) from exc
            if not data:
                raise ValueError(
                    f"step {index}: wait_for_fdx_stream.data_hexは空にできません"
                )
            maximum_data_size = _fdx_max_data_size(config.senders[sender_name])
            if len(data) > maximum_data_size:
                raise ValueError(
                    f"step {index}: wait_for_fdx_stream.data_hexが長すぎます"
                )
            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: wait_for_fdx_stream.timeout_ms",
                    allow_zero=False,
                )
            if step.get("on_timeout", "stop") not in {"stop", "continue"}:
                raise ValueError(
                    f"step {index}: wait_for_fdx_stream.on_timeoutは"
                    "stopまたはcontinueです"
                )

        elif step_type == "request_fdx_status":
            _validate_target_transport(step, "sender", config.senders, index, "fdx")
            if "timeout_ms" in step:
                require_number(
                    step["timeout_ms"],
                    f"step {index}: request_fdx_status.timeout_ms",
                    allow_zero=False,
                )

        elif step_type == "clear_rx":
            _resolve_target_name(
                step, "receiver", receiver_names, index, allow_all=True
            )

        else:
            raise ValueError(f"step {index}: 未対応のステップです: {step_type}")


# ============================================================
# sender.pyへのTCP通信(接続を再利用する)
# ============================================================


class SenderClient:
    """
    sender.pyへの常時接続クライアント。

    - 1本のTCP接続を使い回す(コマンドごとに接続し直さない)
    - コマンドを1行送り、応答を1行受け取るまで待つ
      (sender.pyはシリアル送信とflushが終わってから応答するため、
       応答の受信 = 送信完了となる)
    - 接続が切れていた場合や想定外データ受信時は、送信前に検出して再接続する
    """

    def __init__(
        self,
        host,
        port,
        name="default",
        connect_timeout_ms: float = 3000,
    ):
        self.host = host
        self.port = port
        self.name = name
        self.connect_timeout_ms = connect_timeout_ms
        self._sock: socket.socket | None = None
        self._buffer = b""
        self._lock = threading.Lock()

    # ---------------- 接続管理 ----------------

    def connect(self, timeout_ms: float | None = None) -> None:
        with self._lock:
            self._connect_locked(
                self.connect_timeout_ms if timeout_ms is None else timeout_ms
            )

    def close(self):
        with self._lock:
            self._close_locked()

    def _connect_locked(self, timeout_ms: float) -> None:
        self._close_locked()

        sock = socket.create_connection(
            (self.host, self.port),
            timeout=milliseconds_to_seconds(timeout_ms),
        )
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

        self._sock = sock
        self._buffer = b""

        logger.info(
            "sender.py[%s] connected: %s:%d",
            self.name,
            self.host,
            self.port,
        )

    def _close_locked(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

            self._sock = None
            self._buffer = b""

    def _is_alive_locked(self):
        """接続が生きているか確認する(送信前チェック)"""

        if self._sock is None:
            return False

        try:
            readable, _, _ = select.select([self._sock], [], [], 0)

            if not readable:
                return True

            # 読み取り可能 = 相手が切断した(EOF)か、想定外のデータがある
            data = self._sock.recv(4096)

            if not data:
                return False

            logger.warning(
                "sender.py[%s]から想定外のデータを受信したため再接続します: %r",
                self.name,
                data,
            )

            return False

        except (OSError, ValueError):
            return False

    def _require_socket_locked(self) -> socket.socket:
        sock = self._sock
        if sock is None:
            raise ConnectionError(f"sender.py[{self.name}]との接続がありません")
        return sock

    # ---------------- 送受信 ----------------

    def _read_line_locked(self, timeout_ms: float) -> str:
        deadline_ms = _monotonic_ms() + timeout_ms
        sock = self._require_socket_locked()

        while True:
            index = self._buffer.find(b"\n")

            if index >= 0:
                line = self._buffer[:index]
                self._buffer = self._buffer[index + 1 :]

                return line.decode("utf-8", errors="replace").rstrip("\r")

            remaining_ms = deadline_ms - _monotonic_ms()

            if remaining_ms <= 0:
                raise TimeoutError(
                    f"sender.py[{self.name}]からの応答待ちがタイムアウトしました"
                )

            sock.settimeout(milliseconds_to_seconds(remaining_ms))

            try:
                chunk = sock.recv(4096)

            except socket.timeout:
                raise TimeoutError(
                    f"sender.py[{self.name}]からの応答待ちがタイムアウトしました"
                ) from None

            if not chunk:
                raise ConnectionError(f"sender.py[{self.name}]が接続を閉じました")

            self._buffer += chunk

    def request(self, command: str, timeout_ms: float) -> str:
        """
        コマンドを1行送信し、応答1行を受け取って返す。

        送信前に切断・同期ズレを検出できた場合は再接続する。
        応答待ち中のエラー/タイムアウトは、コマンドが実行済みか不明なため
        再送せず、接続を破棄して例外を送出する(次回の要求で再接続)。
        """

        data = (command + "\n").encode("utf-8")

        with self._lock:
            if not self._is_alive_locked():
                if self._sock is not None:
                    logger.warning("sender.py[%s]との接続を再確立します", self.name)

                self._connect_locked(self.connect_timeout_ms)

            try:
                try:
                    sock = self._require_socket_locked()
                    sock.settimeout(milliseconds_to_seconds(timeout_ms))
                    sock.sendall(data)

                except ConnectionError:
                    # 送信に失敗した場合のみ、1回だけ再接続して再送する
                    logger.warning(
                        "sender.py[%s]への送信に失敗しました。再接続して再送します",
                        self.name,
                    )

                    self._connect_locked(self.connect_timeout_ms)
                    sock = self._require_socket_locked()
                    sock.settimeout(milliseconds_to_seconds(timeout_ms))
                    sock.sendall(data)

                return self._read_line_locked(timeout_ms)

            except BaseException:
                # 状態が不明なので接続を破棄する(KeyboardInterrupt含む)
                self._close_locked()
                raise


# ============================================================
# receiver.pyからのTCP通知
# ============================================================


class ReceiverHandler(socketserver.StreamRequestHandler):
    def handle(self):
        """
        receiver.pyから届くJSONを1行ずつ処理する。

        受信形式:
            {"name": "receiver1", "hex": "313233"}
        """

        for raw_line in self.rfile:
            if not raw_line:
                continue

            try:
                message = json.loads(raw_line.decode("utf-8"))

                if not isinstance(message, dict):
                    raise ValueError("JSONルートがオブジェクトではありません")

                receiver_name = message.get("name", "default")
                if not isinstance(receiver_name, str) or not receiver_name:
                    raise ValueError("nameフィールドが空でない文字列ではありません")

                if not isinstance(self.server, ReceiverTCPServer):
                    raise TypeError("ReceiverHandler requires ReceiverTCPServer")

                target_queue = self.server.received_queues.get(receiver_name)
                if target_queue is None:
                    raise ValueError(f"未登録のreceiver名です: {receiver_name}")

                hex_data = message.get("hex")

                if not isinstance(hex_data, str):
                    raise ValueError("hexフィールドが文字列ではありません")

                data = bytes.fromhex(hex_data)

                # receiver.pyからのデータを文字列化
                text = data.decode(
                    "utf-8",
                    errors="replace",
                ).rstrip("\r\n")

                # 受信時刻とセットで該当receiverのキューへ格納
                target_queue.put((time.time(), text))

                logger.info(
                    "RECEIVED [%s]: %r",
                    receiver_name,
                    text,
                )

            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                logger.exception("receiver.pyからの通知を解析できません")


class ReceiverTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, received_queues):
        self.received_queues = received_queues
        super().__init__(server_address, RequestHandlerClass)


# ============================================================
# 子プロセス管理
# ============================================================


def start_process(module_name, name, cwd, extra_args=None):
    """sender.py / receiver.pyをモジュールとして別プロセスで起動する"""

    args = [
        sys.executable,
        "-m",
        module_name,
    ]

    if extra_args:
        args.extend(extra_args)

    logger.info(
        "%s starting: %s",
        name,
        " ".join(args),
    )

    return subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=None,  # controller.pyのコンソールへ出力
    )


def stop_process(process, name, shutdown_timeout_ms):
    """子プロセスを安全に終了する"""

    if process is None:
        return

    if process.poll() is not None:
        logger.info("%s already stopped", name)
        return

    logger.info("%s stopping", name)

    process.terminate()

    try:
        process.wait(timeout=milliseconds_to_seconds(shutdown_timeout_ms))

    except subprocess.TimeoutExpired:
        logger.warning(
            "%s did not stop. Killing process.",
            name,
        )

        process.kill()
        process.wait()

    logger.info("%s stopped", name)


def write_temp_config(data, prefix):
    """子プロセス用のJSON設定を一時ファイルへ書き出す"""

    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=prefix,
        suffix=".json",
        delete=False,
    ) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        return Path(tmp.name)


# ============================================================
# シナリオ実行ランナー
# ============================================================


class ControlRunner:
    """シナリオ実行と複数プロセス・通信・結果の状態を管理するクラス"""

    def __init__(self, config=None, sender_clients=None):
        self.config = config or load_config()
        if sender_clients is None:
            sender_clients = {
                name: SenderClient(
                    scfg["tcp_host"],
                    scfg["tcp_port"],
                    name=name,
                    connect_timeout_ms=self.config.connect_timeout_ms,
                )
                for name, scfg in self.config.senders.items()
                if scfg.get("transport", "serial") == "serial"
            }
        self.sender_clients = sender_clients
        self.received_queues = {name: queue.Queue() for name in self.config.receivers}
        self.stop_event = threading.Event()
        self.sender_processes = {}
        self.receiver_processes = {}
        self.fdx_clients = {}
        self.fdx_data_loggers = {}
        self.scenario_dir = Path(self.config.base_dir)

    # ---------------- 通信・起動待機 ----------------

    def _default_sender_name(self):
        return next(iter(self.sender_clients))

    def _default_receiver_name(self):
        return next(
            name
            for name, config in self.config.receivers.items()
            if config.get("transport", "serial") == "serial"
        )

    def _fdx_client(self, endpoint_type, name):
        key = (endpoint_type, name)
        if key not in self.fdx_clients:
            config = getattr(self.config, f"{endpoint_type}s")[name]
            self.fdx_clients[key] = FdxClient(
                config["fdx_host"],
                config["fdx_port"],
                transport=config.get("fdx_transport", "udp"),
                byte_order=config.get("fdx_byte_order", "little"),
                address_family=config.get("fdx_address_family", "auto"),
            )
        return self.fdx_clients[key]

    def setup_fdx_data_loggers(self):
        for endpoint_type, endpoints in (
            ("sender", self.config.senders),
            ("receiver", self.config.receivers),
        ):
            for name, config in endpoints.items():
                if config.get("transport", "serial") != "fdx":
                    continue
                data_logger = logging.getLogger(f"fdx.data.{endpoint_type}.{name}")
                clear_logger_handlers(data_logger)
                data_logger.setLevel(logging.INFO)
                data_logger.propagate = False
                data_logger.addHandler(
                    make_file_handler(
                        config["log_file"],
                        "[%(asctime)s.%(msecs)03d] %(message)s",
                    )
                )
                self.fdx_data_loggers[(endpoint_type, name)] = data_logger

    def close_fdx_resources(self):
        for client in self.fdx_clients.values():
            client.close()
        self.fdx_clients.clear()
        for data_logger in self.fdx_data_loggers.values():
            clear_logger_handlers(data_logger)
            data_logger.propagate = True
        self.fdx_data_loggers.clear()

    def send_command(self, text, sender_name=None, timeout_ms=None):
        """
        指定したsender.pyへテキスト送信コマンドを送り、送信完了まで待つ。

        sender.pyのプロトコル:
            send <text>\\n  ->  OK: <n> bytes sent\\n  /  ERROR: <message>\\n
        """

        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("sender_nameを指定してください")
            sender_name = self._default_sender_name()

        client = self.sender_clients[sender_name]

        if timeout_ms is None:
            timeout_ms = self.config.default_send_timeout_ms

        require_str(text, "send.text", allow_newline=False)

        command = f"send {shlex.quote(text)}"
        started_ms = _monotonic_ms()

        try:
            response = client.request(command, timeout_ms)

        except OSError:
            logger.exception("sender.py[%s]への送信指示に失敗しました", sender_name)
            raise

        elapsed_ms = _monotonic_ms() - started_ms

        if not response.startswith("OK"):
            logger.error(
                "SEND [%s] failed: %r -> %s",
                sender_name,
                text,
                response,
            )

            raise RuntimeError(
                f"sender.py[{sender_name}]が送信に失敗しました: {response}"
            )

        logger.info(
            "SEND [%s] completed: %r (%s, %.3f ms)",
            sender_name,
            text,
            response,
            elapsed_ms,
        )

        return response

    def send_fdx_data(self, sender_name, group_id, data):
        client = self._fdx_client("sender", sender_name)
        packet_bytes = client.send_data_exchange(group_id, data)
        self.fdx_data_loggers[("sender", sender_name)].info("%s", data.hex())
        logger.info(
            "FDX SEND [%s] group_id=%d data=%s datagram_bytes=%d",
            sender_name,
            group_id,
            data.hex(),
            packet_bytes,
        )
        return packet_bytes

    def send_file_command(
        self,
        filename,
        sender_name=None,
        timeout_ms=None,
        encoding=None,
    ):
        """指定senderへテキストファイル送信コマンドを送り、完了まで待つ"""

        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("sender_nameを指定してください")
            sender_name = self._default_sender_name()

        client = self.sender_clients[sender_name]

        if timeout_ms is None:
            timeout_ms = self.config.default_send_timeout_ms

        filename = require_str(
            str(filename),
            "send_file.file",
            allow_newline=False,
            allow_empty=False,
        )
        command = f"sendfile {shlex.quote(filename)}"
        if encoding is not None:
            encoding = require_str(
                encoding,
                "send_file.encoding",
                allow_newline=False,
                allow_empty=False,
            )
            command += f" --encoding {shlex.quote(encoding)}"

        started_ms = _monotonic_ms()
        try:
            response = client.request(command, timeout_ms)
        except OSError:
            logger.exception("sender.py[%s]へのファイル送信指示に失敗しました", sender_name)
            raise

        elapsed_ms = _monotonic_ms() - started_ms
        if not response.startswith("OK"):
            logger.error(
                "SEND_FILE [%s] failed: %r -> %s",
                sender_name,
                filename,
                response,
            )
            raise RuntimeError(
                f"sender.py[{sender_name}]がファイル送信に失敗しました: {response}"
            )

        logger.info(
            "SEND_FILE [%s] completed: %r (%s, %.3f ms)",
            sender_name,
            filename,
            response,
            elapsed_ms,
        )
        return response

    def wait_sender_ready(self, sender_name, timeout_ms=None):
        """指定sender.pyのTCPサーバーが起動するまで待機し、常時接続を確立する"""

        if timeout_ms is None:
            timeout_ms = self.config.startup_timeout_ms

        client = self.sender_clients[sender_name]
        process = self.sender_processes.get(sender_name)
        deadline_ms = _monotonic_ms() + timeout_ms

        while _monotonic_ms() < deadline_ms:
            if self.stop_event.is_set():
                raise InterruptedError("起動処理が中断されました")

            if process is not None and process.poll() is not None:
                raise RuntimeError(f"sender.py[{sender_name}]が起動途中で終了しました")

            try:
                client.connect(timeout_ms=500)

                response = client.request("ping", timeout_ms=2000)

                if response.startswith("OK"):
                    logger.info("sender.py[%s] ready", sender_name)
                    return

                logger.warning(
                    "sender.py[%s]のpingに想定外の応答: %s",
                    sender_name,
                    response,
                )

            except OSError:
                pass

            client.close()
            time.sleep(milliseconds_to_seconds(200))

        raise TimeoutError(f"sender.py[{sender_name}]の起動待ちがタイムアウトしました")

    def stop_children(self):
        """すべてのsender / receiver子プロセスを終了する"""

        self.stop_event.set()

        # sender.pyへの接続を先に閉じる(sender.py側が切断を正常に検知できる)
        for client in self.sender_clients.values():
            client.close()

        # receiver群を先に終了
        for name, proc in list(self.receiver_processes.items()):
            stop_process(
                proc,
                f"receiver.py[{name}]",
                self.config.shutdown_timeout_ms,
            )
        self.receiver_processes.clear()

        for name, proc in list(self.sender_processes.items()):
            stop_process(
                proc,
                f"sender.py[{name}]",
                self.config.shutdown_timeout_ms,
            )
        self.sender_processes.clear()

    # ---------------- 受信キュー・結果管理 ----------------

    def clear_received_queue(self, receiver_name=None):
        """指定receiver(未指定時はすべて)の受信済みデータを破棄する"""

        targets = (
            [receiver_name]
            if receiver_name is not None
            else list(self.received_queues.keys())
        )

        total_count = 0

        for name in targets:
            target_queue = self.received_queues[name]
            count = 0

            while True:
                try:
                    target_queue.get_nowait()
                    count += 1
                except queue.Empty:
                    break

            total_count += count
            logger.info(
                "RX queue [%s] cleared: %d item(s)",
                name,
                count,
            )

        return total_count

    # ---------------- ステップ実行 ----------------

    def execute_comment(self, step):
        text = step.get("text", "")
        logger.info("[COMMENT] %s", text)

    def execute_send_text(self, step, default_send_timeout_ms):
        """send_textステップでテキストを送信する"""

        sender_name = step.get("sender")
        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("複数のsenderが存在するため 'sender' の指定が必須です")
            sender_name = self._default_sender_name()

        text = step["text"]
        repeat = step.get("repeat", 1)
        interval_ms = step.get("interval_ms", 0)
        timeout_ms = step.get("timeout_ms", default_send_timeout_ms)

        for index in range(repeat):
            if self.stop_event.is_set():
                raise InterruptedError("シナリオが中断されました")

            # sender.pyの応答(送信完了)を待ってから次へ進む
            self.send_command(
                text,
                sender_name=sender_name,
                timeout_ms=timeout_ms,
            )

            if index < repeat - 1 and interval_ms > 0:
                if self.stop_event.wait(milliseconds_to_seconds(interval_ms)):
                    raise InterruptedError("シナリオが中断されました")

    def execute_send_fdx(self, step):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        data = bytes.fromhex(step["data_hex"])
        self.send_fdx_data(sender_name, step["group_id"], data)

    def execute_send_fdx_fields(self, step):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        endpoint_config = self.config.senders[sender_name]
        description = _fdx_description(endpoint_config, "send_fdx_fields")
        data = description.encode_group(
            step["group_id"],
            step["values"],
            endpoint_config.get("fdx_byte_order", "little"),
        )
        self._fdx_client("sender", sender_name).send_data_exchange(
            step["group_id"],
            data,
        )
        self.fdx_data_loggers[("sender", sender_name)].info("%s", data.hex())
        logger.info(
            "FDX SEND FIELDS [%s] group_id=%d values=%s data=%s",
            sender_name,
            step["group_id"],
            step["values"],
            data.hex(),
        )

    def execute_send_fdx_commands(self, step):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        client = self._fdx_client("sender", sender_name)
        endpoint_config = self.config.senders[sender_name]
        encoded_commands = []
        command_summaries = []
        for command in step["commands"]:
            command_type = command["type"]
            fields = {
                key: value
                for key, value in command.items()
                if key not in {"type", "data_hex"}
            }
            if "data_hex" in command:
                fields["data"] = bytes.fromhex(command["data_hex"])
            encoded_commands.append(
                build_fdx_command(
                    command_type,
                    byte_order=endpoint_config.get("fdx_byte_order", "little"),
                    **fields,
                )
            )
            command_summaries.append(command_type)
            if command_type == "data_exchange":
                self.fdx_data_loggers[("sender", sender_name)].info(
                    "%s", fields["data"].hex()
                )

        packet_bytes = client.send_commands(encoded_commands)
        logger.info(
            "FDX SEND [%s] commands=%s datagram_bytes=%d",
            sender_name,
            command_summaries,
            packet_bytes,
        )

    def execute_call_fdx_function(self, step, default_timeout_ms):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        data = bytes.fromhex(step.get("data_hex", ""))
        one_way = step.get("one_way", False)
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        response = self._fdx_client("sender", sender_name).call_function(
            step["function_id"],
            step["request_id"],
            data,
            timeout_ms,
            one_way=one_way,
        )
        self.fdx_data_loggers[("sender", sender_name)].info(
            "function_id=%d request_id=%d request=%s response=%s",
            step["function_id"],
            step["request_id"],
            data.hex(),
            "one-way" if response is None else response.hex(),
        )
        if response is not None and "expected_data_hex" in step:
            expected = bytes.fromhex(step["expected_data_hex"])
            if response != expected:
                raise RuntimeError(
                    f"FDX FunctionCall response mismatch for function "
                    f"{step['function_id']} request {step['request_id']}: "
                    f"expected={expected.hex()} actual={response.hex()}"
                )
        logger.info(
            "FDX FUNCTION_CALL [%s] function_id=%d request_id=%d response=%s",
            sender_name,
            step["function_id"],
            step["request_id"],
            "one-way" if response is None else response.hex(),
        )
        return response

    def execute_fdx_measurement(self, step, action):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )

        client = self._fdx_client("sender", sender_name)
        if action == "start":
            packet_bytes = client.start_measurement()
        elif action == "stop":
            packet_bytes = client.stop_measurement()
        else:
            raise ValueError(f"未対応のFDX計測操作です: {action}")
        logger.info(
            "FDX %s_MEASUREMENT [%s] datagram_bytes=%d",
            action.upper(),
            sender_name,
            packet_bytes,
        )

    def execute_request_fdx_status(self, step, default_timeout_ms):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        status = self._fdx_client("sender", sender_name).request_status(timeout_ms)
        logger.info(
            "FDX STATUS [%s] state=%s timestamp_ns=%d",
            sender_name,
            status.state_name,
            status.timestamp_ns,
        )
        return status

    def execute_send_file(self, step, default_send_timeout_ms, index):
        """send_fileステップでテキストファイルを送信する"""

        sender_name = step.get("sender")
        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("複数のsenderが存在するため 'sender' の指定が必須です")
            sender_name = self._default_sender_name()

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        path = _resolve_scenario_file(
            step["file"], self.config, index, base_dir=self.scenario_dir
        )
        self.send_file_command(
            path,
            sender_name=sender_name,
            timeout_ms=step.get("timeout_ms", default_send_timeout_ms),
            encoding=step.get("encoding"),
        )

    def execute_wait(self, step):
        """waitコマンド"""

        wait_ms = step["milliseconds"]
        logger.info("[WAIT] %.3f ms", wait_ms)

        if self.stop_event.wait(milliseconds_to_seconds(wait_ms)):
            raise InterruptedError("シナリオが中断されました")

    def execute_wait_for(self, step, default_timeout_ms, index=None):
        """特定の受信データが来るまで待機する"""

        receiver_name = step.get("receiver")
        if receiver_name is None:
            if len(self.received_queues) != 1:
                raise ValueError(
                    "複数のreceiverが存在するため 'receiver' の指定が必須です"
                )
            receiver_name = self._default_receiver_name()

        target_queue = self.received_queues[receiver_name]

        expected = step["text"]
        match_type = step.get("match", "exact")
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        on_timeout = step.get("on_timeout", "stop")

        logger.info(
            "[WAIT_FOR] receiver=%s expected=%r match=%s timeout=%.3f ms",
            receiver_name,
            expected,
            match_type,
            timeout_ms,
        )

        started_ms = _monotonic_ms()
        deadline_ms = started_ms + timeout_ms

        matched_item = None
        checked_count = 0
        mismatches = []

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()

            try:
                if remaining_ms <= 0:
                    # timeout=0 の場合でもキューに溜まっている受信済みデータは確認する
                    item = target_queue.get_nowait()
                else:
                    item = target_queue.get(
                        timeout=milliseconds_to_seconds(min(remaining_ms, 200))
                    )

            except queue.Empty:
                if remaining_ms <= 0:
                    break
                continue

            received_at, received = item
            checked_count += 1

            logger.info(
                "[WAIT_FOR] [%s] checking received=%r",
                receiver_name,
                received,
            )

            if is_match(received, expected, match_type):
                matched_item = item
                break

            mismatches.append((received_at, received))

        elapsed_ms = _monotonic_ms() - started_ms
        if matched_item is not None:
            logger.info(
                "[WAIT_FOR] [%s] matched: %r checked=%d elapsed=%.3f ms",
                receiver_name,
                matched_item[1],
                checked_count,
                elapsed_ms,
            )
            return True

        if self.stop_event.is_set():
            logger.warning(
                "[WAIT_FOR] [%s] interrupted checked=%d elapsed=%.3f ms",
                receiver_name,
                checked_count,
                elapsed_ms,
            )
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR] [%s] timeout: expected=%r checked=%d mismatch=%d elapsed=%.3f ms",
            receiver_name,
            expected,
            checked_count,
            len(mismatches),
            elapsed_ms,
        )
        for mismatch_index, (received_at, received) in enumerate(mismatches, start=1):
            logger.warning(
                "[WAIT_FOR] [%s] mismatch[%d]: received_at=%s text=%r",
                receiver_name,
                mismatch_index,
                format_time(received_at),
                received,
            )

        if on_timeout == "continue":
            return False

        raise TimeoutError(
            f"受信待ちがタイムアウトしました [{receiver_name}]: {expected!r}"
        )

    def execute_wait_for_all(self, step, default_timeout_ms):
        checks = {check["receiver"]: check for check in step["checks"]}
        pending = dict(checks)
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        deadline_ms = _monotonic_ms() + timeout_ms
        on_timeout = step.get("on_timeout", "stop")
        drain_initial_queues = timeout_ms == 0

        logger.info(
            "[WAIT_FOR_ALL] receivers=%s timeout=%.3f ms",
            sorted(pending),
            timeout_ms,
        )

        while pending and not self.stop_event.is_set():
            made_progress = False

            for receiver_name in list(pending):
                target_queue = self.received_queues[receiver_name]
                check = pending[receiver_name]

                while True:
                    if not drain_initial_queues and _monotonic_ms() >= deadline_ms:
                        break
                    try:
                        received_at, received = target_queue.get_nowait()
                    except queue.Empty:
                        break

                    made_progress = True
                    if is_match(
                        received,
                        check["text"],
                        check.get("match", "exact"),
                    ):
                        logger.info(
                            "[WAIT_FOR_ALL] [%s] matched: %r",
                            receiver_name,
                            received,
                        )
                        del pending[receiver_name]
                        break

                    logger.info(
                        "[WAIT_FOR_ALL] [%s] mismatch: received_at=%s text=%r",
                        receiver_name,
                        format_time(received_at),
                        received,
                    )

            if not pending:
                return True

            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break
            if not made_progress:
                self.stop_event.wait(
                    milliseconds_to_seconds(min(remaining_ms, 50))
                )
            drain_initial_queues = False

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_ALL] timeout: pending receivers=%s",
            sorted(pending),
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"複数receiverの受信待ちがタイムアウトしました: {sorted(pending)}"
        )

    def execute_wait_for_fdx(self, step, default_timeout_ms):
        receiver_name = step.get("receiver")
        if receiver_name is None:
            receiver_name = next(
                name
                for name, config in self.config.receivers.items()
                if config.get("transport") == "fdx"
            )

        group_id = step["group_id"]
        expected = bytes.fromhex(step["data_hex"])
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        on_timeout = step.get("on_timeout", "stop")
        deadline_ms = _monotonic_ms() + timeout_ms
        client = self._fdx_client("receiver", receiver_name)
        data_logger = self.fdx_data_loggers[("receiver", receiver_name)]

        logger.info(
            "[WAIT_FOR_FDX] receiver=%s group_id=%d expected=%s timeout=%.3f ms",
            receiver_name,
            group_id,
            expected.hex(),
            timeout_ms,
        )

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break

            try:
                data = client.request_data(group_id, min(remaining_ms, 500))
            except TimeoutError:
                continue

            data_logger.info("%s", data.hex())
            if data == expected:
                logger.info(
                    "[WAIT_FOR_FDX] [%s] matched group_id=%d data=%s",
                    receiver_name,
                    group_id,
                    data.hex(),
                )
                return True

            logger.info(
                "[WAIT_FOR_FDX] [%s] received group_id=%d data=%s",
                receiver_name,
                group_id,
                data.hex(),
            )
            remaining_ms = max(0, deadline_ms - _monotonic_ms())
            if self.stop_event.wait(
                milliseconds_to_seconds(min(50, remaining_ms))
            ):
                raise InterruptedError("シナリオが中断されました")

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_FDX] timeout: receiver=%s group_id=%d expected=%s",
            receiver_name,
            group_id,
            expected.hex(),
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"FDX受信待ちがタイムアウトしました [{receiver_name}] "
            f"group_id={group_id} data={expected.hex()}"
        )

    def execute_wait_for_fdx_fields(self, step, default_timeout_ms):
        receiver_name = step.get("receiver")
        if receiver_name is None:
            receiver_name = next(
                name
                for name, config in self.config.receivers.items()
                if config.get("transport") == "fdx"
            )
        endpoint_config = self.config.receivers[receiver_name]
        description = _fdx_description(endpoint_config, "wait_for_fdx_fields")
        group_id = step["group_id"]
        expected = description.normalize_values(group_id, step["expected"])
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        on_timeout = step.get("on_timeout", "stop")
        deadline_ms = _monotonic_ms() + timeout_ms
        client = self._fdx_client("receiver", receiver_name)
        data_logger = self.fdx_data_loggers[("receiver", receiver_name)]

        logger.info(
            "[WAIT_FOR_FDX_FIELDS] receiver=%s group_id=%d expected=%s timeout=%.3f ms",
            receiver_name,
            group_id,
            expected,
            timeout_ms,
        )

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break

            try:
                data = client.request_data(group_id, min(remaining_ms, 500))
            except TimeoutError:
                continue

            actual = description.decode_group(
                group_id,
                data,
                endpoint_config.get("fdx_byte_order", "little"),
            )
            data_logger.info("%s fields=%s", data.hex(), actual)
            logger.info(
                "[WAIT_FOR_FDX_FIELDS] [%s] received group_id=%d values=%s",
                receiver_name,
                group_id,
                actual,
            )
            if all(actual[field_id] == value for field_id, value in expected.items()):
                logger.info(
                    "[WAIT_FOR_FDX_FIELDS] [%s] matched group_id=%d",
                    receiver_name,
                    group_id,
                )
                return True

            remaining_ms = max(0, deadline_ms - _monotonic_ms())
            if self.stop_event.wait(
                milliseconds_to_seconds(min(50, remaining_ms))
            ):
                raise InterruptedError("シナリオが中断されました")

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_FDX_FIELDS] timeout: receiver=%s group_id=%d expected=%s",
            receiver_name,
            group_id,
            expected,
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"FDXフィールド待ちがタイムアウトしました [{receiver_name}] "
            f"group_id={group_id} expected={expected}"
        )

    def execute_wait_for_fdx_stream(self, step, default_timeout_ms):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        group_id = step["group_id"]
        expected = bytes.fromhex(step["data_hex"])
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        deadline_ms = _monotonic_ms() + timeout_ms
        on_timeout = step.get("on_timeout", "stop")
        client = self._fdx_client("sender", sender_name)
        data_logger = self.fdx_data_loggers[("sender", sender_name)]

        logger.info(
            "[WAIT_FOR_FDX_STREAM] sender=%s group_id=%d expected=%s timeout=%.3f ms",
            sender_name,
            group_id,
            expected.hex(),
            timeout_ms,
        )

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break
            try:
                exchanges = client.receive_data(min(remaining_ms, 200))
            except TimeoutError:
                continue

            for exchange in exchanges:
                data_logger.info("%s", exchange.data.hex())
                if exchange.group_id == group_id and exchange.data == expected:
                    logger.info(
                        "[WAIT_FOR_FDX_STREAM] [%s] matched group_id=%d data=%s",
                        sender_name,
                        group_id,
                        exchange.data.hex(),
                    )
                    return True
                logger.info(
                    "[WAIT_FOR_FDX_STREAM] [%s] received group_id=%d data=%s",
                    sender_name,
                    exchange.group_id,
                    exchange.data.hex(),
                )

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_FDX_STREAM] timeout: sender=%s group_id=%d expected=%s",
            sender_name,
            group_id,
            expected.hex(),
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"FDX FreeRunningデータ待ちがタイムアウトしました [{sender_name}] "
            f"group_id={group_id} data={expected.hex()}"
        )

    def execute_clear_rx(self, step):
        """clear_rxコマンド"""

        self.clear_received_queue(receiver_name=step.get("receiver"))

    def execute_step(self, step, index, default_timeout_ms, send_timeout_ms):
        """1ステップを実行する"""

        step_type = step.get("type")
        step_name = step.get("name")
        started_ms = _monotonic_ms()

        logger.info(
            "STEP START: %d %s name=%r",
            index,
            step_type,
            step_name,
        )

        try:
            if step_type == "comment":
                self.execute_comment(step)

            elif step_type == "send_text":
                self.execute_send_text(step, send_timeout_ms)

            elif step_type == "send_fdx":
                self.execute_send_fdx(step)

            elif step_type == "send_fdx_fields":
                self.execute_send_fdx_fields(step)

            elif step_type == "send_fdx_commands":
                self.execute_send_fdx_commands(step)

            elif step_type == "call_fdx_function":
                self.execute_call_fdx_function(step, default_timeout_ms)

            elif step_type == "start_measurement":
                self.execute_fdx_measurement(step, "start")

            elif step_type == "stop_measurement":
                self.execute_fdx_measurement(step, "stop")

            elif step_type == "send_file":
                self.execute_send_file(step, send_timeout_ms, index)

            elif step_type == "wait":
                self.execute_wait(step)

            elif step_type == "wait_for":
                self.execute_wait_for(step, default_timeout_ms, index)

            elif step_type == "wait_for_all":
                self.execute_wait_for_all(step, default_timeout_ms)

            elif step_type == "wait_for_fdx":
                self.execute_wait_for_fdx(step, default_timeout_ms)

            elif step_type == "wait_for_fdx_fields":
                self.execute_wait_for_fdx_fields(step, default_timeout_ms)

            elif step_type == "wait_for_fdx_stream":
                self.execute_wait_for_fdx_stream(step, default_timeout_ms)

            elif step_type == "request_fdx_status":
                self.execute_request_fdx_status(step, default_timeout_ms)

            elif step_type == "clear_rx":
                self.execute_clear_rx(step)

            else:
                raise ValueError(f"未対応のステップです: {step_type}")

        except Exception as exc:
            elapsed_ms = _monotonic_ms() - started_ms
            if isinstance(exc, InterruptedError):
                logger.warning(
                    "STEP INTERRUPTED: %d %s name=%r elapsed=%.3f ms reason=%s",
                    index,
                    step_type,
                    step_name,
                    elapsed_ms,
                    exc,
                )
            else:
                logger.error(
                    "STEP FAILED: %d %s name=%r elapsed=%.3f ms reason=%s",
                    index,
                    step_type,
                    step_name,
                    elapsed_ms,
                    exc,
                )
            raise

        elapsed_ms = _monotonic_ms() - started_ms
        logger.info(
            "STEP END: %d %s name=%r status=success elapsed=%.3f ms",
            index,
            step_type,
            step_name,
            elapsed_ms,
        )

    def execute_scenario(self, scenario):
        """JSONシナリオを順番に実行する"""

        name = scenario.get("name", "Unnamed scenario")
        settings = scenario.get("settings", {})

        stop_on_error = settings.get("stop_on_error", True)
        default_timeout_ms = settings.get("default_timeout_ms", 10000)
        send_timeout_ms = settings.get(
            "send_timeout_ms",
            self.config.default_send_timeout_ms,
        )

        steps = scenario["steps"]

        logger.info("========================================")
        logger.info("SCENARIO START: %s", name)
        logger.info("========================================")

        success_count = 0
        failure_count = 0
        started_ms = _monotonic_ms()

        for index, step in enumerate(steps, start=1):
            if self.stop_event.is_set():
                raise InterruptedError("シナリオが中断されました")

            logger.info(
                "STEP %d/%d",
                index,
                len(steps),
            )

            try:
                self.execute_step(step, index, default_timeout_ms, send_timeout_ms)
                success_count += 1

            except InterruptedError:
                # 中断はstop_on_errorに関わらず即座に伝播させる
                raise

            except Exception:
                failure_count += 1

                if stop_on_error:
                    raise

        logger.info("========================================")
        logger.info(
            "SCENARIO END: %s success=%d failure=%d elapsed=%.3f ms",
            name,
            success_count,
            failure_count,
            _monotonic_ms() - started_ms,
        )
        logger.info("========================================")

    # ---------------- 全体ライフサイクル ----------------

    def run(self, scenario_path):
        """サーバー・複数子プロセスの起動からシナリオ実行・終了処理までを制御する"""

        run_started_at = time.time()
        run_started_ms = _monotonic_ms()
        tcp_server = None
        server_thread = None
        temp_config_paths = []
        exit_code = 1
        run_status = "failed"
        exit_reason = "not completed"

        try:
            if not scenario_path.exists():
                raise FileNotFoundError(scenario_path)

            self.config, run_log_dir = prepare_run_logs(
                self.config,
                scenario_path,
                run_started_at,
            )
            setup_logger(self.config)
            self.setup_fdx_data_loggers()
            logger.info("Run log directory: %s", run_log_dir)

            scenario = load_scenario(scenario_path)
            self.scenario_dir = Path(scenario_path).resolve().parent
            validate_scenario(
                scenario,
                self.config,
                scenario_dir=self.scenario_dir,
            )
            has_serial_receivers = any(
                config.get("transport", "serial") == "serial"
                for config in self.config.receivers.values()
            )
            if has_serial_receivers:
                # receiver.pyからの通知を先に受け付ける
                tcp_server = ReceiverTCPServer(
                    (self.config.control_host, self.config.control_port),
                    ReceiverHandler,
                    self.received_queues,
                )

                server_thread = threading.Thread(
                    target=tcp_server.serve_forever,
                    name="receiver-tcp-server",
                    daemon=True,
                )
                server_thread.start()

                logger.info(
                    "Control TCP server started: %s:%d",
                    self.config.control_host,
                    self.config.control_port,
                )

            # すべての sender.py を起動し、準備完了を待つ
            for name, scfg in self.config.senders.items():
                if scfg.get("transport", "serial") != "serial":
                    continue
                serial_config = {
                    key: value
                    for key, value in scfg.items()
                    if key in DEFAULT_SENDER_CONFIG
                }
                cfg_path = write_temp_config(serial_config, f"sender_{name}_")
                temp_config_paths.append(cfg_path)

                self.sender_processes[name] = start_process(
                    self.config.sender_module,
                    f"sender.py[{name}]",
                    cwd=self.config.base_dir,
                    extra_args=[
                        "--server-only",
                        "--normalized-config",
                        "--config",
                        str(cfg_path),
                    ],
                )

            for name in self.sender_processes:
                self.wait_sender_ready(name)

            # すべての receiver.py を起動
            for name, rcfg in self.config.receivers.items():
                if rcfg.get("transport", "serial") != "serial":
                    continue
                serial_config = {
                    key: value
                    for key, value in rcfg.items()
                    if key in REQUIRED_RECEIVER_BASE_CONFIG_KEYS
                    | REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS
                    | OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS
                    | {"name"}
                }
                cfg_path = write_temp_config(serial_config, f"receiver_{name}_")
                temp_config_paths.append(cfg_path)

                self.receiver_processes[name] = start_process(
                    self.config.receiver_module,
                    f"receiver.py[{name}]",
                    cwd=self.config.base_dir,
                    extra_args=[
                        "--normalized-config",
                        "--config",
                        str(cfg_path),
                    ],
                )

            if self.receiver_processes:
                # receiver.pyの起動猶予
                time.sleep(milliseconds_to_seconds(1000))

                for name, proc in self.receiver_processes.items():
                    if proc.poll() is not None:
                        raise RuntimeError(f"receiver.py[{name}]が起動途中で終了しました")

            # シナリオ実行
            self.execute_scenario(scenario)

            logger.info("All scenario steps completed")

            exit_code = 0

        except KeyboardInterrupt:
            logger.warning("Interrupted by user or signal")
            exit_code = 130
            run_status = "interrupted"
            exit_reason = "KeyboardInterrupt or SIGTERM"

        except Exception as exc:
            logger.exception("Control execution failed")
            exit_code = 1
            exit_reason = f"{type(exc).__name__}: {exc}"

        finally:
            self.stop_children()
            self.close_fdx_resources()

            if tcp_server is not None:
                tcp_server.shutdown()
                tcp_server.server_close()

            if server_thread is not None:
                server_thread.join(timeout=milliseconds_to_seconds(2000))

            for temp_path in temp_config_paths:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

            elapsed_ms = _monotonic_ms() - run_started_ms
            if exit_code == 0:
                run_status = "completed"
                exit_reason = "all scenario steps completed"

            logger.info(
                "RUN SUMMARY: status=%s exit_code=%d elapsed=%.3f ms reason=%s",
                run_status,
                exit_code,
                elapsed_ms,
                exit_reason,
            )
            logger.info("Control stopped")

        return exit_code


# ============================================================
# メイン処理
# ============================================================


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="JSON scenario based communication controller"
    )

    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "-c",
        "--config",
        type=Path,
        help="JSON configuration file (use together with --scenario)",
    )

    selection.add_argument(
        "--profile",
        help="load configs/<name>.json and scenarios from scenarios/",
    )

    parser.add_argument(
        "-s",
        "--scenario",
        type=Path,
        help="scenario JSON file; with --profile, relative to scenarios/",
    )

    args = parser.parse_args(argv)
    if args.profile is not None:
        if args.scenario is None:
            parser.error("--profile requires --scenario")
    elif args.config is None or args.scenario is None:
        parser.error("specify --profile or both --config and --scenario")

    return args


def resolve_paths(args):
    if args.profile is not None:
        if (
            not args.profile
            or args.profile in {".", ".."}
            or Path(args.profile).name != args.profile
        ):
            raise ValueError(f"不正なプロファイル名です: {args.profile}")

        repository_dir = Path.cwd().resolve()
        configs_dir = (repository_dir / "configs").resolve()
        scenarios_dir = (repository_dir / "scenarios").resolve()

        scenario_path = Path(args.scenario).expanduser()
        if not scenario_path.is_absolute():
            scenario_path = scenarios_dir / scenario_path
        scenario_path = scenario_path.resolve()
        if not scenario_path.is_relative_to(scenarios_dir):
            raise ValueError(
                f"scenarios外のシナリオは指定できません: {args.scenario}"
            )

        return configs_dir / f"{args.profile}.json", scenario_path

    config_path = args.config
    if not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()

    scenario_path = args.scenario
    if not scenario_path.is_absolute():
        scenario_path = (Path.cwd() / scenario_path).resolve()

    return config_path, scenario_path


def main(argv=None):
    args = parse_args(argv)

    try:
        config_path, scenario_path = resolve_paths(args)
        config = load_config(config_path, explicit=True)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"設定ファイルの読み込みに失敗しました: {exc}", file=sys.stderr)
        return 1

    def _handle_sigterm(signum, frame):
        raise KeyboardInterrupt("SIGTERM received")

    previous_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        runner = ControlRunner(config=config)
        return runner.run(scenario_path)
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    sys.exit(main())
