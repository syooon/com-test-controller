import json
import logging
from pathlib import Path


LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def clear_logger_handlers(logger):
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def make_console_handler(stream, fmt="[%(asctime)s.%(msecs)03d] %(levelname)s %(message)s"):
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATE_FORMAT))
    return handler


def make_file_handler(path, fmt="[%(asctime)s.%(msecs)03d] %(message)s"):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(Path(path), encoding="utf-8")
    handler.setFormatter(logging.Formatter(fmt, datefmt=LOG_DATE_FORMAT))
    return handler


class _JsonLogFormatter(logging.Formatter):
    def format(self, record):
        timestamp = self.formatTime(record, LOG_DATE_FORMAT)
        milliseconds = f"{record.msecs:03.0f}"
        item = {
            "timestamp": f"{timestamp}.{milliseconds}",
            "level": record.levelname,
            "message": record.getMessage(),
        }
        if record.exc_info:
            item["exception"] = self.formatException(record.exc_info)
        return json.dumps(item, ensure_ascii=False)


def make_json_file_handler(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    class JsonArrayHandler(logging.FileHandler):
        def __init__(self, filename):
            super().__init__(filename, encoding="utf-8")
            self.setFormatter(_JsonLogFormatter())
            self._first = True
            stream = self.stream
            if stream is None:
                raise RuntimeError("ログファイルを開けませんでした")
            stream.seek(0)
            stream.truncate(0)
            stream.write("[")
            stream.flush()

        def emit(self, record):
            try:
                text = self.format(record)
                lock = self.lock
                if lock is not None:
                    lock.acquire()
                try:
                    stream = self.stream
                    if stream is None:
                        raise RuntimeError("ログファイルが閉じられています")
                    if not self._first:
                        stream.write(",")
                    stream.write("\n")
                    stream.write(text)
                    stream.flush()
                    self._first = False
                finally:
                    if lock is not None:
                        lock.release()
            except Exception:
                self.handleError(record)

        def close(self):
            if not getattr(self, "_closed", False):
                try:
                    lock = self.lock
                    if lock is not None:
                        lock.acquire()
                    try:
                        stream = self.stream
                        if stream is not None:
                            stream.write("\n]")
                            stream.flush()
                    finally:
                        if lock is not None:
                            lock.release()
                finally:
                    super().close()

    return JsonArrayHandler(path)
