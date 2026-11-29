import json
import logging
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from com_test_controller.controller import (
    ControlRunner,
    load_config,
    validate_scenario,
)
from com_test_controller.fdx import (
    MAX_FDX_DATA_SIZE,
    build_datagram,
    build_data_exchange,
    build_fdx_command,
    max_fdx_data_size,
)
from com_test_controller.fdx_description import FdxDescription

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
FIXTURE_DESCRIPTION = FIXTURES_DIR / "fdx-description-test.xml"


class FdxControllerTests(unittest.TestCase):
    def test_fixture_config_resolves_relative_description_and_scenario_validates(self):
        config = load_config(
            FIXTURES_DIR / "fdx-controller-config.json",
            explicit=True,
        )
        scenario = json.loads(
            (FIXTURES_DIR / "fdx-controller-scenario.json").read_text(
                encoding="utf-8"
            )
        )

        validate_scenario(
            scenario,
            config,
            scenario_dir=FIXTURES_DIR,
        )

        self.assertEqual(
            config.senders["test_sender"]["fdx_description"],
            str(FIXTURE_DESCRIPTION),
        )
        self.assertEqual(
            config.receivers["test_receiver"]["fdx_description"],
            str(FIXTURE_DESCRIPTION),
        )

    def test_field_validation_does_not_encode_or_build_packets(self):
        config = load_config(
            FIXTURES_DIR / "fdx-controller-config.json",
            explicit=True,
        )
        scenario = json.loads(
            (FIXTURES_DIR / "fdx-controller-scenario.json").read_text(
                encoding="utf-8"
            )
        )
        original_scenario = json.loads(json.dumps(scenario))

        with (
            patch.object(FdxDescription, "encode_group") as encode_group,
            patch(
                "com_test_controller.scenario_validation.build_fdx_command"
            ) as build_command,
            patch(
                "com_test_controller.scenario_validation.build_datagram"
            ) as build_datagram,
        ):
            validate_scenario(
                scenario,
                config,
                scenario_dir=FIXTURES_DIR,
            )

        self.assertEqual(scenario, original_scenario)
        encode_group.assert_not_called()
        build_command.assert_not_called()
        build_datagram.assert_not_called()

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
                for _ in range(7):
                    packet, peer = server.recvfrom(65535)
                    command_count = struct.unpack_from("<H", packet, 10)[0]
                    offset = 16
                    for _ in range(command_count):
                        command_size, command_code = struct.unpack_from(
                            "<HH", packet, offset
                        )
                        if command_code in (0x0001, 0x0002):
                            if command_size != 4:
                                raise AssertionError(
                                    f"unexpected measurement command size={command_size}"
                                )
                            received_commands.append(command_code)
                        elif command_code == 0x0006:
                            group_id = struct.unpack_from("<H", packet, offset + 4)[0]
                            received_commands.append((command_code, group_id))
                            server.sendto(
                                build_data_exchange(
                                    group_id,
                                    response_data,
                                    sequence_number=2,
                                ),
                                peer,
                            )
                        elif command_code == 0x0005:
                            group_id, data_size = struct.unpack_from(
                                "<HH", packet, offset + 4
                            )
                            received_commands.append(
                                (
                                    command_code,
                                    group_id,
                                    packet[offset + 8 : offset + 8 + data_size],
                                )
                            )
                        elif command_code == 0x000A:
                            received_commands.append(command_code)
                            status = struct.pack("<HHB3xq", 16, 4, 3, 123456789)
                            server.sendto(
                                build_datagram([status], sequence_number=3),
                                peer,
                            )
                        elif command_code == 0x000C:
                            function_id, request_id, data_size = struct.unpack_from(
                                "<HHH", packet, offset + 4
                            )
                            received_commands.append(
                                (command_code, function_id, request_id, data_size)
                            )
                            response = build_fdx_command(
                                "function_call",
                                function_id=function_id,
                                request_id=request_id,
                                data=b"\x03\x00\x00\x00",
                            )
                            server.sendto(
                                build_datagram([response], sequence_number=4),
                                peer,
                            )
                        elif command_code == 0x0008:
                            group_id, flags, cycle_time, first_duration = (
                                struct.unpack_from("<HHII", packet, offset + 4)
                            )
                            received_commands.append(
                                (
                                    command_code,
                                    group_id,
                                    flags,
                                    cycle_time,
                                    first_duration,
                                )
                            )
                            server.sendto(
                                build_data_exchange(
                                    group_id,
                                    b"\xaa\xbb",
                                    sequence_number=5,
                                ),
                                peer,
                            )
                        else:
                            raise AssertionError(
                                f"unexpected FDX command size={command_size} code={command_code}"
                            )
                        offset += command_size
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
                                "type": "send_fdx_commands",
                                "sender": "fdx_tx",
                                "commands": [
                                    {
                                        "type": "data_exchange",
                                        "group_id": 8,
                                        "data_hex": "aabb",
                                    },
                                    {"type": "data_request", "group_id": 1},
                                    {
                                        "type": "free_running_request",
                                        "group_id": 8,
                                        "flags": 4,
                                        "cycle_time_ns": 1000000,
                                        "first_duration_ns": 0,
                                    },
                                ],
                            },
                            {
                                "type": "wait_for_fdx_stream",
                                "sender": "fdx_tx",
                                "group_id": 8,
                                "data_hex": "aabb",
                                "timeout_ms": 1000,
                            },
                            {
                                "type": "wait_for_fdx",
                                "receiver": "fdx_rx",
                                "group_id": 1,
                                "data_hex": response_data.hex(),
                                "timeout_ms": 1000,
                            },
                            {
                                "type": "request_fdx_status",
                                "sender": "fdx_tx",
                                "timeout_ms": 1000,
                            },
                            {
                                "type": "call_fdx_function",
                                "sender": "fdx_tx",
                                "function_id": 1,
                                "request_id": 17,
                                "data_hex": "0100000002000000",
                                "expected_data_hex": "03000000",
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
            tcp_config_path = root / "tcp-config.json"
            tcp_config_path.write_text(
                json.dumps(
                    {
                        "control": {"base_dir": ".", "log_dir": "logs"},
                        "senders": [
                            {
                                "name": "fdx_tx",
                                "transport": "fdx",
                                "fdx_transport": "tcp",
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
                                "fdx_transport": "tcp",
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
            tcp_config = load_config(tcp_config_path, explicit=True)
            validate_scenario(
                {
                    "steps": [
                        {
                            "type": "send_fdx",
                            "sender": "fdx_tx",
                            "group_id": 1,
                            "data_hex": (
                                b"\x00" * max_fdx_data_size("tcp")
                            ).hex(),
                        }
                    ]
                },
                tcp_config,
            )
            validate_scenario(
                {
                    "steps": [
                        {
                            "type": "wait_for_fdx",
                            "receiver": "fdx_rx",
                            "group_id": 1,
                            "data_hex": (
                                b"\x00" * max_fdx_data_size("tcp")
                            ).hex(),
                        }
                    ]
                },
                tcp_config,
            )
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
                (0x0005, 8, b"\xaa\xbb"),
                (0x0006, 1),
                (0x0008, 8, 4, 1000000, 0),
                (0x0006, 1),
                0x000A,
                (0x000C, 1, 17, 8),
                0x0002,
            ],
        )

    def test_scenario_encodes_named_fields_and_checks_decoded_values(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        server.settimeout(2)
        server_port = server.getsockname()[1]
        server_error = []
        expected_write = bytes.fromhex("4101010378563412")
        read_data = struct.pack("<hBBI", 321, 1, 2, 0x10203040)

        def serve():
            try:
                write_packet, _ = server.recvfrom(65535)
                self.assertEqual(struct.unpack_from("<H", write_packet, 10)[0], 1)
                self.assertEqual(
                    struct.unpack_from("<HHHH", write_packet, 16),
                    (16, 5, 101, 8),
                )
                self.assertEqual(write_packet[24:], expected_write)

                request_packet, peer = server.recvfrom(65535)
                self.assertEqual(
                    request_packet[16:],
                    struct.pack("<HHH", 6, 6, 102),
                )
                server.sendto(
                    build_data_exchange(102, read_data, sequence_number=2),
                    peer,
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
            config = {
                "control": {"base_dir": ".", "log_dir": "logs"},
                "senders": [
                    {
                        "name": "canoe",
                        "transport": "fdx",
                        "fdx_host": "127.0.0.1",
                        "fdx_port": server_port,
                        "fdx_description": str(FIXTURE_DESCRIPTION),
                        "base_dir": ".",
                        "log_dir": "logs",
                        "log_file": "canoe_tx.log",
                    }
                ],
                "receivers": [
                    {
                        "name": "canoe",
                        "transport": "fdx",
                        "fdx_host": "127.0.0.1",
                        "fdx_port": server_port,
                        "fdx_description": str(FIXTURE_DESCRIPTION),
                        "base_dir": ".",
                        "log_dir": "logs",
                        "log_file": "canoe_rx.log",
                    }
                ],
            }
            scenario = {
                "settings": {"default_timeout_ms": 1000},
                "steps": [
                    {
                        "type": "send_fdx_fields",
                        "sender": "canoe",
                        "group_id": 101,
                        "values": {
                            "InputCount": 321,
                            "InputEnabled": 1,
                            "InputKind": 3,
                            "InputToken": 305419896,
                        },
                    },
                    {
                        "type": "wait_for_fdx_fields",
                        "receiver": "canoe",
                        "group_id": 102,
                        "expected": {
                            "OutputCount": 321,
                            "OutputEnabled": 1,
                        },
                    },
                ],
            }
            config_path.write_text(json.dumps(config), encoding="utf-8")
            scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
            runner = ControlRunner(load_config(config_path, explicit=True))
            normalization_calls = []
            original_normalize = FdxDescription.normalize_values

            def track_normalize(description, *args, **kwargs):
                normalization_calls.append(args[0])
                return original_normalize(description, *args, **kwargs)

            try:
                with patch.object(FdxDescription, "normalize_values", track_normalize):
                    self.assertEqual(runner.run(scenario_path), 0)
            finally:
                for handler in list(logging.getLogger("control").handlers):
                    handler.close()
                    logging.getLogger("control").removeHandler(handler)

            self.assertEqual(normalization_calls, [101, 102])

        server_thread.join(timeout=2)
        self.assertFalse(server_thread.is_alive())
        self.assertFalse(server_error)

if __name__ == "__main__":
    unittest.main()
