import io
import logging
import tempfile
import unittest
from pathlib import Path

from com_test_controller.logging_utils import make_console_handler, make_file_handler


class LogFormatterTests(unittest.TestCase):
    def test_console_and_file_logs_format_milliseconds_once(self):
        record = logging.LogRecord(
            "test",
            logging.INFO,
            "test.py",
            1,
            "sample message",
            (),
            None,
        )
        record.created = 1_700_000_000.123
        record.msecs = 123

        console_stream = io.StringIO()
        console_handler = make_console_handler(console_stream)
        console_handler.emit(record)
        console_handler.close()

        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "sample.log"
            file_handler = make_file_handler(log_path)
            file_handler.emit(record)
            file_handler.close()
            file_output = log_path.read_text(encoding="utf-8").strip()

        self.assertRegex(
            console_stream.getvalue().strip(),
            r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\] INFO sample message$",
        )
        self.assertRegex(
            file_output,
            r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\] sample message$",
        )


if __name__ == "__main__":
    unittest.main()
