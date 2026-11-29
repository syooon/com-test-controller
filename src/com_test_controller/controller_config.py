from dataclasses import dataclass, field
from pathlib import Path

from com_test_controller.config_utils import (
    read_json_object,
    resolve_log_paths as _resolve_log_paths,
    resolve_path as _resolve_path,
)
from com_test_controller.fdx_description import load_fdx_description
from com_test_controller.serial.line_endings import (
    DEFAULT_LINE_ENDING,
    require_line_ending,
)
from com_test_controller.validation import require_int, require_number, require_str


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


