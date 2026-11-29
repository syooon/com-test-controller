import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from com_test_controller.controller import (
    ControlRunner,
    SenderClient,
    load_config,
    stop_process,
)
from com_test_controller.serial.receiver import (
    ControlNotifier,
    load_config as load_receiver_config,
)
from com_test_controller.serial.sender import (
    SenderApp,
    load_config as load_sender_config,
    open_serial as open_sender_serial,
)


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

    def test_control_runner_retains_connect_timeout_in_milliseconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        runner = ControlRunner(config=config)

        self.assertEqual(
            {
                client.connect_timeout_ms
                for client in runner.sender_clients.values()
            },
            {3000},
        )

    def test_sender_client_converts_connect_timeout_at_socket_boundary(self):
        client = SenderClient("127.0.0.1", 5000, connect_timeout_ms=3000)

        with patch(
            "com_test_controller.sender_client.socket.create_connection"
        ) as connect:
            client.connect()
            client.connect(timeout_ms=500)

        self.assertEqual(
            connect.call_args_list,
            [
                call(("127.0.0.1", 5000), timeout=3.0),
                call(("127.0.0.1", 5000), timeout=0.5),
            ],
        )

    def test_sender_client_converts_request_timeout_at_socket_boundary(self):
        client = SenderClient("127.0.0.1", 5000)
        sock = Mock()
        sock.recv.return_value = b"OK\n"
        client._sock = sock

        with (
            patch.object(client, "_is_alive_locked", return_value=True),
            patch(
                "com_test_controller.sender_client.monotonic_ms",
                side_effect=[0, 250],
            ),
        ):
            response = client.request("ping", timeout_ms=2000)

        self.assertEqual(response, "OK")
        self.assertEqual(sock.settimeout.call_args_list, [call(2.0), call(1.75)])

    def test_wait_sender_ready_passes_connect_and_request_timeouts_in_milliseconds(
        self,
    ):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: ready"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        with patch(
            "com_test_controller.controller._monotonic_ms",
            side_effect=[0, 100],
        ):
            runner.wait_sender_ready("target1_sender")

        client.connect.assert_called_once_with(timeout_ms=500)
        client.request.assert_called_once_with("ping", timeout_ms=2000)

    def test_wait_sender_ready_uses_millisecond_configured_deadline(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: ready"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        with patch(
            "com_test_controller.controller._monotonic_ms",
            side_effect=[0, 10001],
        ):
            with self.assertRaises(TimeoutError):
                runner.wait_sender_ready("target1_sender")

        client.connect.assert_not_called()

    def test_send_command_passes_default_timeout_in_milliseconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: 5 bytes sent"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        runner.send_command("hello", sender_name="target1_sender")

        client.request.assert_called_once_with("send hello", 30000)

    def test_scenario_send_timeout_is_passed_to_sender_client_in_milliseconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: 5 bytes sent"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        runner.execute_send_text({"text": "hello", "timeout_ms": 250}, 30000)

        client.request.assert_called_once_with("send hello", 250)

    def test_send_file_timeout_is_passed_to_sender_client_in_milliseconds(self):
        project_root = Path(__file__).resolve().parents[1]
        config = load_config(project_root / "configs/basic-serial.json", explicit=True)
        client = Mock()
        client.request.return_value = "OK: 5 bytes sent"
        runner = ControlRunner(
            config=config,
            sender_clients={"target1_sender": client},
        )

        runner.send_file_command(
            "commands.txt",
            sender_name="target1_sender",
            timeout_ms=250,
        )

        client.request.assert_called_once_with("sendfile commands.txt", 250)

    def test_stop_children_passes_shutdown_timeout_in_milliseconds(self):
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
            5000,
        )
        stop_process.assert_any_call(
            sender_process,
            "sender.py[sender]",
            5000,
        )

    def test_stop_process_converts_milliseconds_at_process_api_boundary(self):
        process = Mock()
        process.poll.return_value = None

        stop_process(process, "sender", 5000)

        process.wait.assert_called_once_with(timeout=5.0)

    def test_sender_config_retains_millisecond_fields_and_converts_at_serial_boundary(
        self,
    ):
        raw_config = {
            "serial_timeout_ms": 250,
            "write_timeout_ms": 1250,
            "tcp_accept_timeout_ms": 500,
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "sender.json"
            config_path.write_text(json.dumps(raw_config), encoding="utf-8")
            config = load_sender_config(config_path, explicit=True)

        self.assertEqual(config.serial_timeout_ms, 250)
        self.assertEqual(config.write_timeout_ms, 1250)
        self.assertEqual(config.tcp_accept_timeout_ms, 500)

        with patch(
            "com_test_controller.serial.sender.serial.Serial"
        ) as serial_constructor:
            open_sender_serial(config, Mock())

        serial_constructor.assert_called_once_with(
            port=config.serial_port,
            baudrate=config.baudrate,
            timeout=0.25,
            write_timeout=1.25,
        )

    def test_sender_tcp_timeouts_convert_milliseconds_at_socket_boundaries(self):
        raw_config = {"tcp_accept_timeout_ms": 500}

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "sender.json"
            config_path.write_text(json.dumps(raw_config), encoding="utf-8")
            config = load_sender_config(config_path, explicit=True)

        server_app = SenderApp(Mock(is_open=True), Mock(), config)
        server_app.stop_event.set()
        with patch("com_test_controller.serial.sender.socket.socket") as socket:
            server_app.start_tcp_server()

        socket.return_value.settimeout.assert_called_once_with(0.5)

        runner = SenderApp(Mock(is_open=True), Mock(), config)
        runner.stop_event = Mock()
        runner.stop_event.wait.return_value = True
        with patch("com_test_controller.serial.sender.threading.Thread") as thread:
            runner.run(server_only=True)

        thread.return_value.join.assert_called_once_with(timeout=1.5)

    def test_receiver_config_retains_millisecond_fields(self):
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

        self.assertEqual(config.timeout_ms, 250)
        self.assertEqual(config.notify_timeout_ms, 750)

    def test_receiver_notifier_converts_milliseconds_at_socket_boundary(self):
        notifier = ControlNotifier(
            "127.0.0.1",
            5001,
            Mock(),
            timeout_ms=750,
        )

        with patch(
            "com_test_controller.serial.receiver.socket.create_connection"
        ) as connect:
            notifier.notify(b"data")

        connect.assert_called_once_with(("127.0.0.1", 5001), timeout=0.75)


if __name__ == "__main__":
    unittest.main()
