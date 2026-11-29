import codecs
import json
import re
from pathlib import Path

from com_test_controller.fdx import (
    build_datagram,
    build_fdx_command,
    max_fdx_data_size,
    resolve_fdx_address_family,
)
from com_test_controller.fdx_description import (
    load_endpoint_description as _fdx_description,
)
from com_test_controller.validation import (
    require_bool,
    require_int,
    require_number,
    require_str,
)


def _fdx_address_family(endpoint_config):
    return resolve_fdx_address_family(
        endpoint_config["fdx_host"],
        endpoint_config.get("fdx_address_family", "auto"),
    )


def _fdx_max_data_size(endpoint_config):
    return max_fdx_data_size(
        endpoint_config.get("fdx_transport", "udp"),
        _fdx_address_family(endpoint_config),
    )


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


def _validate_and_normalize_scenario(
    scenario, config, default_send_timeout_ms=None, scenario_dir=None
):
    """Validate a scenario and retain normalized FDX field values in a copy."""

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

    normalized_scenario = {
        **scenario,
        "steps": [
            dict(step) if isinstance(step, dict) else step
            for step in scenario["steps"]
        ],
    }

    for index, step in enumerate(normalized_scenario["steps"], start=1):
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
            step["_normalized_fdx_values"] = description.normalize_values(
                group_id,
                step.get("values"),
                require_all=True,
            )
            group = description.get_group(group_id)
            if group.size > _fdx_max_data_size(endpoint_config):
                raise ValueError(f"step {index}: send_fdx_fieldsのデータが長すぎます")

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
            step["_normalized_fdx_values"] = description.normalize_values(
                group_id,
                step.get("expected"),
            )
            if len(step["_normalized_fdx_values"]) != len(step["expected"]):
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

    return normalized_scenario


def validate_scenario(
    scenario, config, default_send_timeout_ms=None, scenario_dir=None
):
    """シナリオ全体を実行前に検証する(Fail-Fast)"""
    _validate_and_normalize_scenario(
        scenario,
        config,
        default_send_timeout_ms=default_send_timeout_ms,
        scenario_dir=scenario_dir,
    )


