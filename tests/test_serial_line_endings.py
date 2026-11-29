import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from com_test_controller.controller import load_config
from com_test_controller.serial.line_endings import (
    LINE_ENDING_BYTES,
    get_line_ending_bytes,
)
from com_test_controller.serial.receiver import receive_loop
from com_test_controller.serial.sender import send_file, send_text


class FakeSerial:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)

    def flush(self):
        pass


class ChunkedSerial:
    def __init__(self, chunks, stop_event):
        self.chunks = list(chunks)
        self.stop_event = stop_event

    @property
    def in_waiting(self):
        return len(self.chunks[0]) if self.chunks else 0

    def read(self, size):
        if self.chunks:
            return self.chunks.pop(0)
        self.stop_event.set()
        return b""


class SerialLineEndingTests(unittest.TestCase):
    def test_send_text_uses_each_configured_line_ending(self):
        for line_ending, delimiter in LINE_ENDING_BYTES.items():
            with self.subTest(line_ending=line_ending):
                ser = FakeSerial()
                with patch("com_test_controller.serial.sender.logging.getLogger"):
                    send_text(ser, "message", line_ending)

                self.assertEqual(b"".join(ser.writes), b"message" + delimiter)

    def test_send_file_uses_configured_line_ending_for_each_source_line(self):
        ser = FakeSerial()
        logger = Mock()
        with tempfile.TemporaryDirectory() as temp_dir:
            file_path = Path(temp_dir) / "commands.txt"
            file_path.write_bytes(b"first\r\nsecond\nthird\r")

            with patch("com_test_controller.serial.sender.logging.getLogger"):
                send_file(
                    ser,
                    logger,
                    file_path,
                    line_ending="CRLF",
                )

        self.assertEqual(b"".join(ser.writes), b"first\r\nsecond\r\nthird\r\n")

    def test_receiver_splits_lines_on_each_configured_delimiter(self):
        for line_ending, delimiter in LINE_ENDING_BYTES.items():
            with self.subTest(line_ending=line_ending):
                stop_event = Event()
                notifier = Mock()
                data_logger = Mock()
                serial_port = ChunkedSerial(
                    [
                        b"first" + delimiter[:1],
                        delimiter[1:] + b"second" + delimiter,
                    ],
                    stop_event,
                )

                receive_loop(
                    serial_port,
                    data_logger,
                    Mock(),
                    notifier,
                    stop_event,
                    line_ending,
                )

                self.assertEqual(
                    [call.args[0] for call in notifier.notify.call_args_list],
                    [b"first" + delimiter, b"second" + delimiter],
                )

    def test_rejects_unsupported_line_ending(self):
        with self.assertRaises(ValueError):
            get_line_ending_bytes("LFCR")

    def test_controller_config_accepts_line_ending_per_serial_endpoint(self):
        source = (
            Path(__file__).resolve().parents[1] / "configs" / "basic-serial.json"
        )
        raw_config = json.loads(source.read_text(encoding="utf-8"))
        raw_config["senders"][0]["line_ending"] = "CR"
        raw_config["receivers"][0]["line_ending"] = "CRLF"

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(json.dumps(raw_config), encoding="utf-8")
            config = load_config(config_path, explicit=True)

        self.assertEqual(config.senders["target1_sender"]["line_ending"], "CR")
        self.assertEqual(config.receivers["target1_receiver"]["line_ending"], "CRLF")

    def test_controller_config_defaults_line_ending_to_lf(self):
        source = (
            Path(__file__).resolve().parents[1] / "configs" / "basic-serial.json"
        )
        raw_config = json.loads(source.read_text(encoding="utf-8"))
        raw_config["senders"][0].pop("line_ending")
        raw_config["receivers"][0].pop("line_ending")

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(json.dumps(raw_config), encoding="utf-8")
            config = load_config(config_path, explicit=True)

        self.assertEqual(config.senders["target1_sender"]["line_ending"], "LF")
        self.assertEqual(config.receivers["target1_receiver"]["line_ending"], "LF")

    def test_controller_config_rejects_unsupported_line_ending(self):
        source = (
            Path(__file__).resolve().parents[1] / "configs" / "basic-serial.json"
        )
        for section in ("senders", "receivers"):
            with self.subTest(section=section):
                raw_config = json.loads(source.read_text(encoding="utf-8"))
                raw_config[section][0]["line_ending"] = "LFCR"

                with tempfile.TemporaryDirectory() as temp_dir:
                    config_path = Path(temp_dir) / "config.json"
                    config_path.write_text(json.dumps(raw_config), encoding="utf-8")

                    with self.assertRaisesRegex(ValueError, "line_ending"):
                        load_config(config_path, explicit=True)


if __name__ == "__main__":
    unittest.main()
