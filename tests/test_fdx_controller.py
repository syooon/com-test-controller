import json
import logging
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from com_test_controller.controller import (
    ControlRunner,
    load_config,
    validate_scenario,
)
from com_test_controller.fdx import MAX_FDX_DATA_SIZE, build_data_exchange


class FdxControllerTests(unittest.TestCase):
    def test_scenario_sends_and_requests_fdx_data(self):
        response_data = b"\x99\x88"
        received_commands = []
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        server.settimeout(2)
        server_port = server.getsockname()[1]
        server_error = []

        def serve():
            try:
                for _ in range(4):
                    packet, peer = server.recvfrom(65535)
                    command_size, command_code = struct.unpack_from("<HH", packet, 16)
                    if command_code in (0x0001, 0x0002):
                        if command_size != 4:
                            raise AssertionError(
                                f"unexpected measurement command size={command_size}"
                            )
                        received_commands.append(command_code)
                    elif command_code == 0x0006:
                        received_commands.append(command_code)
                        group_id = struct.unpack_from("<H", packet, 20)[0]
                        server.sendto(
                            build_data_exchange(
                                group_id,
                                response_data,
                                sequence_number=2,
                            ),
                            peer,
                        )
                    elif command_code == 0x0005:
                        group_id, data_size = struct.unpack_from("<HH", packet, 20)
                        received_commands.append(
                            (command_code, group_id, packet[24 : 24 + data_size])
                        )
                    else:
                        raise AssertionError(
                            f"unexpected FDX command size={command_size} code={command_code}"
                        )
            except Exception as exc:
                server_error.append(exc)
            finally:
                server.close()

        server_thread = threading.Thread(target=serve)
        server_thread.start()

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "config.json"
            scenario_path = root / "scenario.json"
            config_path.write_text(
                json.dumps(
                    {
                        "control": {"base_dir": ".", "log_dir": "logs"},
                        "senders": [
                            {
                                "name": "fdx_tx",
                                "transport": "fdx",
                                "fdx_host": "127.0.0.1",
                                "fdx_port": server_port,
                                "base_dir": ".",
                                "log_dir": "logs",
                                "log_file": "fdx_tx.log",
                            }
                        ],
                        "receivers": [
                            {
                                "name": "fdx_rx",
                                "transport": "fdx",
                                "fdx_host": "127.0.0.1",
                                "fdx_port": server_port,
                                "base_dir": ".",
                                "log_dir": "logs",
                                "log_file": "fdx_rx.log",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            scenario_path.write_text(
                json.dumps(
                    {
                        "settings": {"default_timeout_ms": 1000},
                        "steps": [
                            {
                                "type": "start_measurement",
                                "sender": "fdx_tx",
                            },
                            {
                                "type": "send_fdx",
                                "sender": "fdx_tx",
                                "group_id": 2,
                                "data_hex": "010203",
                            },
                            {
                                "type": "wait_for_fdx",
                                "receiver": "fdx_rx",
                                "group_id": 1,
                                "data_hex": response_data.hex(),
                                "timeout_ms": 1000,
                            },
                            {
                                "type": "stop_measurement",
                                "sender": "fdx_tx",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            config = load_config(config_path, explicit=True)
            oversized_scenario = {
                "steps": [
                    {
                        "type": "send_fdx",
                        "sender": "fdx_tx",
                        "group_id": 1,
                        "data_hex": (b"\x00" * (MAX_FDX_DATA_SIZE + 1)).hex(),
                    }
                ]
            }
            with self.assertRaisesRegex(ValueError, "send_fdx.data_hexが長すぎます"):
                validate_scenario(oversized_scenario, config)
            oversized_response = {
                "steps": [
                    {
                        "type": "wait_for_fdx",
                        "receiver": "fdx_rx",
                        "group_id": 1,
                        "data_hex": (b"\x00" * (MAX_FDX_DATA_SIZE + 1)).hex(),
                    }
                ]
            }
            with self.assertRaisesRegex(
                ValueError,
                "wait_for_fdx.data_hexが長すぎます",
            ):
                validate_scenario(oversized_response, config)

            runner = ControlRunner(config)
            try:
                self.assertEqual(runner.run(scenario_path), 0)
            finally:
                for handler in list(logging.getLogger("control").handlers):
                    handler.close()
                    logging.getLogger("control").removeHandler(handler)

            log_dir = next((root / "logs").glob("scenario_*"))
            self.assertIn("010203", (log_dir / "fdx_tx.log").read_text(encoding="utf-8"))
            self.assertIn(response_data.hex(), (log_dir / "fdx_rx.log").read_text(encoding="utf-8"))

        server_thread.join(timeout=2)
        self.assertFalse(server_thread.is_alive())
        self.assertFalse(server_error)
        self.assertEqual(
            received_commands,
            [
                0x0001,
                (0x0005, 2, b"\x01\x02\x03"),
                0x0006,
                0x0002,
            ],
        )

    def test_fdx_template_uses_chapter_four_bytearray_example(self):
        repository_root = Path(__file__).resolve().parents[1]
        config = load_config(
            repository_root / "configs" / "fdx-template.json",
            explicit=True,
        )
        scenario = json.loads(
            (repository_root / "scenarios" / "fdx-system-variables-template.json")
            .read_text(encoding="utf-8")
        )

        validate_scenario(scenario, config)
        send_step = next(step for step in scenario["steps"] if step["type"] == "send_fdx")
        wait_step = next(
            step for step in scenario["steps"] if step["type"] == "wait_for_fdx"
        )
        self.assertEqual(send_step["group_id"], 7)
        self.assertEqual(send_step["data_hex"], "050000001122334455000000")
        self.assertEqual(wait_step["group_id"], 7)
        self.assertEqual(wait_step["data_hex"], send_step["data_hex"])


if __name__ == "__main__":
    unittest.main()
