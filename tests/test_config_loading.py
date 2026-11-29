import json
from pathlib import Path
from unittest.mock import Mock, patch

from com_test_controller.controller import (
    DEFAULT_SENDER_CONFIG,
    OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS,
    REQUIRED_RECEIVER_BASE_CONFIG_KEYS,
    REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS,
    load_config as load_controller_config,
)
from com_test_controller.serial.receiver import (
    load_config as load_receiver_config,
    load_normalized_config as load_normalized_receiver_config,
    main as receiver_main,
)
from com_test_controller.serial.sender import (
    load_config as load_sender_config,
    load_normalized_config as load_normalized_sender_config,
    main as sender_main,
)


def _write_json(path: Path, data: dict[str, object]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_sender_normal_and_normalized_loaders_build_same_runtime_config(tmp_path):
    base_dir = tmp_path / "project directory"
    base_dir.mkdir()
    log_dir = base_dir / "logs"
    raw = dict(DEFAULT_SENDER_CONFIG)
    raw.update(
        {
            "base_dir": str(base_dir),
            "log_dir": str(log_dir),
            "log_file": str(log_dir / "sender log.txt"),
            "serial_timeout_ms": 250,
            "write_timeout_ms": 1250,
            "tcp_accept_timeout_ms": 500,
        }
    )
    normal_path = _write_json(tmp_path / "sender.json", raw)
    normalized_path = _write_json(tmp_path / "sender-normalized.json", raw)

    normal_config = load_sender_config(normal_path, explicit=True)
    normalized_config = load_normalized_sender_config(normalized_path)

    assert normal_config == normalized_config
    assert normal_config.serial_timeout_ms == 250
    assert normal_config.write_timeout_ms == 1250
    assert normal_config.tcp_accept_timeout_ms == 500

    logger = Mock()
    with (
        patch(
            "com_test_controller.serial.sender.setup_logger",
            return_value=logger,
        ),
        patch("com_test_controller.serial.sender.open_serial") as open_serial,
        patch("com_test_controller.serial.sender.SenderApp") as sender_app,
    ):
        sender_app.return_value.run.return_value = 0

        assert sender_main(config_path=normal_path) == 0

    sender_app.assert_called_once_with(
        open_serial.return_value,
        logger,
        normal_config,
    )


def test_receiver_normal_and_normalized_loaders_build_same_runtime_config(tmp_path):
    base_dir = tmp_path / "project directory"
    base_dir.mkdir()
    log_dir = base_dir / "logs"
    raw = {
        "name": "receiver1",
        "base_dir": str(base_dir),
        "port": "/tmp/ttyV1",
        "baudrate": 115200,
        "timeout_ms": 250,
        "log_dir": str(log_dir),
        "log_file": str(log_dir / "receiver log.txt"),
        "control_host": "127.0.0.1",
        "control_port": 5001,
        "notify_timeout_ms": 750,
    }
    normal_path = _write_json(tmp_path / "receiver.json", raw)
    normalized_path = _write_json(tmp_path / "receiver-normalized.json", raw)

    normal_config = load_receiver_config(normal_path)
    normalized_config = load_normalized_receiver_config(normalized_path)

    assert normal_config == normalized_config
    assert normal_config.timeout_ms == 250
    assert normal_config.notify_timeout_ms == 750

    data_logger = Mock()
    err_logger = Mock()
    with (
        patch(
            "com_test_controller.serial.receiver.setup_loggers",
            return_value=(data_logger, err_logger),
        ),
        patch(
            "com_test_controller.serial.receiver.ControlNotifier"
        ) as control_notifier,
        patch("com_test_controller.serial.receiver.signal.signal"),
        patch("com_test_controller.serial.receiver.serial.Serial") as serial_port,
        patch("com_test_controller.serial.receiver.receive_loop") as receive_loop,
    ):
        serial_port.return_value.__enter__.return_value = Mock()

        assert receiver_main(config_path=normal_path) == 0

    receive_loop.assert_called_once()
    control_notifier.assert_called_once_with(
        normal_config.control_host,
        normal_config.control_port,
        err_logger,
        name=normal_config.name,
        timeout_ms=750,
    )
    serial_port.assert_called_once_with(
        port=normal_config.port,
        baudrate=normal_config.baudrate,
        timeout=0.25,
    )


def test_controller_serial_child_configs_load_without_reapplying_defaults(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    controller_config = load_controller_config(
        project_root / "configs/basic-serial.json",
        explicit=True,
    )

    sender_config = controller_config.senders["target1_sender"]
    sender_payload = {
        key: value
        for key, value in sender_config.items()
        if key in DEFAULT_SENDER_CONFIG
    }
    sender_path = _write_json(tmp_path / "sender-child.json", sender_payload)

    receiver_config = controller_config.receivers["target1_receiver"]
    receiver_keys = (
        REQUIRED_RECEIVER_BASE_CONFIG_KEYS
        | REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS
        | OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS
        | {"name"}
    )
    receiver_payload = {
        key: value for key, value in receiver_config.items() if key in receiver_keys
    }
    receiver_path = _write_json(tmp_path / "receiver-child.json", receiver_payload)

    sender = load_normalized_sender_config(sender_path)
    receiver = load_normalized_receiver_config(receiver_path)

    assert sender.base_dir == Path(sender_config["base_dir"])
    assert sender.log_file == Path(sender_config["log_file"])
    assert sender.serial_timeout_ms == sender_config["serial_timeout_ms"]
    assert receiver.base_dir == Path(receiver_config["base_dir"])
    assert receiver.log_file == Path(receiver_config["log_file"])
    assert receiver.timeout_ms == receiver_config["timeout_ms"]
