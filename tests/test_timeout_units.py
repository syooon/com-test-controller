import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from com_test_controller.controller import ControlRunner, load_config
from com_test_controller.serial.receiver import load_config as load_receiver_config
from com_test_controller.serial.sender import load_config as load_sender_config


class TimeoutUnitTests(unittest.TestCase):
    def test_sender_config_path_must_be_explicit(self):
        with self.assertRaisesRegex(ValueError, "sender設定ファイルのパス"):
            load_sender_config()

    def test_controller_config_retains_millisecond_units(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)

        self.assertEqual(config.startup_timeout_ms, 10000)
        self.assertEqual(config.shutdown_timeout_ms, 5000)
        self.assertEqual(config.connect_timeout_ms, 3000)
        self.assertEqual(config.default_send_timeout_ms, 30000)

    def test_control_runner_converts_connect_timeout_at_socket_boundary(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        runner = ControlRunner(config=config)

        self.assertEqual(
            {client.connect_timeout for client in runner.sender_clients.values()},
            {3.0},
        )

    def test_wait_sender_ready_uses_milliseconds_as_seconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: ready"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        with patch(
            "com_test_controller.controller.time.monotonic",
            side_effect=[0, 10.1],
        ):
            with self.assertRaises(TimeoutError):
                runner.wait_sender_ready("target1_sender")

        client.connect.assert_not_called()

    def test_send_command_converts_default_milliseconds_to_seconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: 5 bytes sent"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        runner.send_command("hello", sender_name="target1_sender")

        client.request.assert_called_once_with("send hello", 30.0)

    def test_stop_children_converts_shutdown_milliseconds_to_seconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        receiver_process = Mock()
        sender_process = Mock()
        runner = ControlRunner(config=config, sender_clients={})
        runner.receiver_processes = {"receiver": receiver_process}
        runner.sender_processes = {"sender": sender_process}

        with patch("com_test_controller.controller.stop_process") as stop_process:
            runner.stop_children()

        stop_process.assert_any_call(
            receiver_process,
            "receiver.py[receiver]",
            5.0,
        )
        stop_process.assert_any_call(
            sender_process,
            "sender.py[sender]",
            5.0,
        )

    def test_sender_config_converts_millisecond_fields_to_seconds(self):
        raw_config = {
            "serial_timeout_ms": 250,
            "write_timeout_ms": 1250,
            "tcp_accept_timeout_ms": 500,
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "sender.json"
            config_path.write_text(json.dumps(raw_config), encoding="utf-8")
            config = load_sender_config(config_path, explicit=True)

        self.assertEqual(config.serial_timeout, 0.25)
        self.assertEqual(config.write_timeout, 1.25)
        self.assertEqual(config.tcp_accept_timeout, 0.5)

    def test_receiver_config_converts_millisecond_fields_to_seconds(self):
        raw_config = {
            "name": "receiver1",
            "base_dir": ".",
            "port": "/tmp/ttyV1",
            "baudrate": 115200,
            "timeout_ms": 250,
            "log_dir": "logs",
            "log_file": "receiver.log",
            "control_host": "127.0.0.1",
            "control_port": 5001,
            "notify_timeout_ms": 750,
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "receiver.json"
            config_path.write_text(json.dumps(raw_config), encoding="utf-8")
            config = load_receiver_config(config_path)

        self.assertEqual(config.timeout, 0.25)
        self.assertEqual(config.notify_timeout, 0.75)


if __name__ == "__main__":
    unittest.main()
