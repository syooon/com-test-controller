import json
import tempfile
import unittest
from pathlib import Path

from com_test_controller.controller import load_config
from com_test_controller.serial.receiver import load_config as load_receiver_config
from com_test_controller.serial.sender import load_config as load_sender_config


class TimeoutUnitTests(unittest.TestCase):
    def test_sender_config_path_must_be_explicit(self):
        with self.assertRaisesRegex(ValueError, "sender設定ファイルのパス"):
            load_sender_config()

    def test_controller_config_converts_milliseconds_to_runtime_seconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)

        self.assertEqual(config.startup_timeout, 10)
        self.assertEqual(config.shutdown_timeout, 5)
        self.assertEqual(config.connect_timeout, 3)
        self.assertEqual(config.default_send_timeout, 30)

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
