import argparse
import codecs
import json
import logging
import shlex
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import serial
from com_test_controller.config_utils import (
    merge_json_config,
    read_json_object,
    resolve_path as _resolve_path,
)
from com_test_controller.logging_utils import (
    clear_logger_handlers,
    make_console_handler,
    make_file_handler,
)
from com_test_controller.validation import (
    require_int as _require_int,
    require_number as _require_number,
    require_str as _require_str,
)
from com_test_controller.serial.line_endings import (
    DEFAULT_LINE_ENDING,
    get_line_ending_bytes,
    require_line_ending as _require_line_ending,
)

# ============================================================
# デフォルト設定
# ============================================================

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_FILE = SCRIPT_DIR.parents[2] / "configs" / "sender_config.json"

DEFAULT_CONFIG = {
    "base_dir": None,
    "serial_port": "/tmp/ttyV0",
    "baudrate": 115200,
    "serial_timeout_ms": 1000,
    "write_timeout_ms": 10000,
    "line_ending": DEFAULT_LINE_ENDING,
    "tcp_host": "127.0.0.1",
    "tcp_port": 5000,
    "tcp_backlog": 5,
    "tcp_accept_timeout_ms": 1000,
    "log_dir": "logs",
    "log_file": "sender.log",
    "chunk_size": 4096,
}


@dataclass(frozen=True)
class SenderConfig:
    base_dir: Path
    serial_port: str
    baudrate: int
    serial_timeout: float
    write_timeout: float
    line_ending: str
    tcp_host: str
    tcp_port: int
    tcp_backlog: int
    tcp_accept_timeout: float
    log_dir: Path
    log_file: Path
    chunk_size: int


def load_config(config_path=None, *, explicit=False):
    """JSON設定ファイルを読み込み、SenderConfigを構築する。"""
    merged, anchor_dir = merge_json_config(
        DEFAULT_CONFIG,
        config_path,
        DEFAULT_CONFIG_FILE,
        SCRIPT_DIR,
        explicit=explicit,
    )

    raw_base_dir = merged["base_dir"]
    if raw_base_dir is None or raw_base_dir == "":
        base_dir = anchor_dir
    else:
        _require_str(raw_base_dir, "base_dir")
        base_dir = _resolve_path(raw_base_dir, anchor_dir)

    log_dir_raw = _require_str(merged["log_dir"], "log_dir")
    log_dir = _resolve_path(log_dir_raw, base_dir)

    log_file_raw = _require_str(merged["log_file"], "log_file")
    log_file = _resolve_path(log_file_raw, log_dir)

    return SenderConfig(
        base_dir=base_dir,
        serial_port=_require_str(merged["serial_port"], "serial_port"),
        baudrate=_require_int(merged["baudrate"], "baudrate", min_value=1),
        serial_timeout=_require_number(
            merged["serial_timeout_ms"], "serial_timeout_ms", allow_zero=True
        ) / 1000,
        write_timeout=_require_number(
            merged["write_timeout_ms"], "write_timeout_ms", allow_zero=True
        ) / 1000,
        line_ending=_require_line_ending(merged["line_ending"]),
        tcp_host=_require_str(merged["tcp_host"], "tcp_host"),
        tcp_port=_require_int(
            merged["tcp_port"], "tcp_port", min_value=1, max_value=65535
        ),
        tcp_backlog=_require_int(merged["tcp_backlog"], "tcp_backlog", min_value=1),
        tcp_accept_timeout=_require_number(
            merged["tcp_accept_timeout_ms"],
            "tcp_accept_timeout_ms",
            allow_zero=False,
        ) / 1000,
        log_dir=log_dir,
        log_file=log_file,
        chunk_size=_require_int(merged["chunk_size"], "chunk_size", min_value=1),
    )


def load_normalized_config(config_path):
    """controler.pyが正規化済みの設定を読み込む。既定値の再適用は行わない。"""
    raw, _target_path, _anchor_dir = read_json_object(
        config_path,
        DEFAULT_CONFIG_FILE,
        SCRIPT_DIR,
        explicit=True,
    )
    missing_keys = set(DEFAULT_CONFIG) - set(raw)
    unknown_keys = set(raw) - set(DEFAULT_CONFIG)
    if missing_keys:
        raise ValueError(
            f"正規化済みsender設定にキーが不足しています: {sorted(missing_keys)}"
        )
    if unknown_keys:
        raise ValueError(
            f"正規化済みsender設定に未対応のキーがあります: {sorted(unknown_keys)}"
        )

    base_dir = Path(raw["base_dir"])
    log_dir = Path(raw["log_dir"])
    log_file = Path(raw["log_file"])
    if not base_dir.is_absolute():
        raise ValueError("正規化済みbase_dirは絶対パスにしてください")

    return SenderConfig(
        base_dir=base_dir,
        serial_port=_require_str(raw["serial_port"], "serial_port"),
        baudrate=_require_int(raw["baudrate"], "baudrate", min_value=1),
        serial_timeout=_require_number(
            raw["serial_timeout_ms"], "serial_timeout_ms", allow_zero=True
        ) / 1000,
        write_timeout=_require_number(
            raw["write_timeout_ms"], "write_timeout_ms", allow_zero=True
        ) / 1000,
        line_ending=_require_line_ending(raw["line_ending"]),
        tcp_host=_require_str(raw["tcp_host"], "tcp_host"),
        tcp_port=_require_int(
            raw["tcp_port"], "tcp_port", min_value=1, max_value=65535
        ),
        tcp_backlog=_require_int(raw["tcp_backlog"], "tcp_backlog", min_value=1),
        tcp_accept_timeout=_require_number(
            raw["tcp_accept_timeout_ms"],
            "tcp_accept_timeout_ms",
            allow_zero=False,
        ) / 1000,
        log_dir=log_dir,
        log_file=log_file,
        chunk_size=_require_int(raw["chunk_size"], "chunk_size", min_value=1),
    )


# ============================================================
# ロギング
# ============================================================


def _make_logger(name, path, fmt):
    logger = logging.getLogger(name)
    clear_logger_handlers(logger)
    logger.setLevel(logging.INFO)
    logger.addHandler(make_file_handler(path, fmt))
    return logger


def setup_logger(config):
    config.log_dir.mkdir(parents=True, exist_ok=True)
    config.log_file.parent.mkdir(parents=True, exist_ok=True)

    # --------------------------------------------------------
    # 通信データ専用ロガー
    # sender.logには実際の送信データだけを記録
    # --------------------------------------------------------
    _make_logger(
        "sender.data",
        config.log_file,
        "[%(asctime)s.%(msecs)03d] %(message)s",
    )

    # --------------------------------------------------------
    # 通常ログ
    # 起動・終了・エラーなどはstderrに出力
    # --------------------------------------------------------
    logger = logging.getLogger("sender")
    clear_logger_handlers(logger)
    logger.setLevel(logging.INFO)
    logger.addHandler(make_console_handler(sys.stderr))

    return logger


# ============================================================
# シリアル通信
# ============================================================


def open_serial(config, logger):
    ser = serial.Serial(
        port=config.serial_port,
        baudrate=config.baudrate,
        timeout=config.serial_timeout,
        write_timeout=config.write_timeout,
    )

    logger.info(
        "Serial port opened: %s, baudrate=%d",
        config.serial_port,
        config.baudrate,
    )

    return ser


def write_all(ser, data):
    """全バイトを書き込む。書き込みが進まない場合は例外を発生させる。"""
    view = memoryview(data)
    total = 0

    while total < len(view):
        written = ser.write(view[total:])

        if written is None or written <= 0:
            raise IOError("Serial write returned no progress")

        total += written

    return total


def send_data(ser, data):
    """データを送信し、全バイトがシリアルポートへ出力された後に返す。

    TCP応答（"OK: ..."）はこの関数の戻り後に呼び出し元が送信するため、
    controler.pyはこの応答を送信完了の通知として利用できる。
    """
    if not data:
        return 0

    written = write_all(ser, data)
    ser.flush()

    text = data.decode(
        "utf-8",
        errors="backslashreplace",
    ).rstrip("\r\n")

    # 通信データのみ記録 → sender.log
    logging.getLogger("sender.data").info("%s", text)

    return written


def send_text(ser, text, line_ending=DEFAULT_LINE_ENDING):
    data = text.encode("utf-8") + get_line_ending_bytes(line_ending)
    return send_data(ser, data)


# ============================================================
# ファイル送信
# ============================================================


def validate_text_file(path, encoding, chunk_size):
    """送信前にファイル全体の文字エンコーディングを検証する。"""
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")

    with path.open("rb") as file:
        while True:
            chunk = file.read(chunk_size)

            if not chunk:
                break

            decoder.decode(chunk, final=False)

    decoder.decode(b"", final=True)


def send_file(
    ser,
    logger,
    filename,
    encoding="utf-8",
    chunk_size=DEFAULT_CONFIG["chunk_size"],
    line_ending=DEFAULT_LINE_ENDING,
):
    path = Path(filename).expanduser()

    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")

    # 送信前にファイル全体の文字エンコーディングを検証する。
    validate_text_file(path, encoding, chunk_size)

    file_size = path.stat().st_size

    logger.info(
        "FILE TX START: %s (%d source bytes, encoding=%s)",
        path,
        file_size,
        encoding,
    )

    start_time = time.perf_counter()
    sent = 0

    with path.open("r", encoding=encoding, newline=None) as file:
        for line in file:
            text = line[:-1] if line.endswith("\n") else line
            sent += send_text(ser, text, line_ending)

    ser.flush()

    elapsed = time.perf_counter() - start_time

    logger.info(
        "FILE TX END: %s (%d bytes sent, %.3f sec)",
        path,
        sent,
        elapsed,
    )

    return sent


# ============================================================
# コマンド処理
# ============================================================

HELP_TEXT = """Commands:
  send <text>                         Send UTF-8 text with configured line ending
  sendfile <file>                     Send each text line with configured line ending
  sendfile <file> --encoding <name>   Decode text lines with the specified encoding
  wait <milliseconds>                Wait for the specified time
  ping                                Health check (responds "OK: pong")
  help                                Show this help
  exit                                Exit sender (manual console only)

Quote file names containing spaces, for example:
  sendfile "test data.txt"
"""


def parse_sendfile_args(args):
    """sendfileコマンドの引数を解析する。"""
    if len(args) < 2:
        raise ValueError("Usage: sendfile <file> [--encoding <name>]")

    filename = args[1]
    encoding = "utf-8"
    index = 2

    while index < len(args):
        option = args[index]

        if option == "--encoding":
            if index + 1 >= len(args):
                raise ValueError("--encoding requires a value")

            encoding = args[index + 1]
            index += 1

        else:
            raise ValueError(f"Unknown option: {option}")

        index += 1

    return filename, encoding


def process_command(
    ser,
    logger,
    command,
    allow_exit=False,
    stop_event=None,
    chunk_size=DEFAULT_CONFIG["chunk_size"],
    line_ending=DEFAULT_LINE_ENDING,
):
    """1コマンドを実行する。(keep_running, success, message)を返す。"""

    try:
        args = shlex.split(command)

        if not args:
            return True, True, "Empty command"

        cmd = args[0].lower()

        # ----------------------------------------------------
        # sendコマンド
        # ----------------------------------------------------
        if cmd == "send":
            if len(args) < 2:
                raise ValueError("Usage: send <text>")

            text = " ".join(args[1:])
            count = send_text(ser, text, line_ending)

            return True, True, f"OK: {count} bytes sent"

        # ----------------------------------------------------
        # sendfileコマンド
        # ----------------------------------------------------
        if cmd == "sendfile":
            filename, encoding = parse_sendfile_args(args)

            count = send_file(
                ser,
                logger,
                filename,
                encoding=encoding,
                chunk_size=chunk_size,
                line_ending=line_ending,
            )

            return True, True, f"OK: {count} bytes sent"

        # ----------------------------------------------------
        # waitコマンド
        # ----------------------------------------------------
        if cmd == "wait":
            if len(args) != 2:
                raise ValueError("Usage: wait <milliseconds>")

            milliseconds = int(args[1])

            if milliseconds < 0:
                raise ValueError("milliseconds must be >= 0")

            logger.info(
                "WAIT START: %d ms",
                milliseconds,
            )

            if stop_event is not None:
                if stop_event.wait(milliseconds / 1000):
                    logger.info("WAIT INTERRUPTED")
                    return False, True, "OK: wait interrupted"
            else:
                time.sleep(milliseconds / 1000)

            logger.info("WAIT END")

            return (
                True,
                True,
                f"OK: waited {milliseconds} ms",
            )

        # ----------------------------------------------------
        # pingコマンド
        # ----------------------------------------------------
        if cmd == "ping":
            return True, True, "OK: pong"

        # ----------------------------------------------------
        # helpコマンド
        # ----------------------------------------------------
        if cmd == "help":
            return (
                True,
                True,
                HELP_TEXT.replace("\n", " | "),
            )

        # ----------------------------------------------------
        # exitコマンド
        # ----------------------------------------------------
        if cmd == "exit":
            if allow_exit:
                return False, True, "EXIT"

            raise ValueError("exit is available only in the sender console")

        raise ValueError(f"Unknown command: {cmd}")

    except (
        ValueError,
        LookupError,
        OSError,
        UnicodeError,
        serial.SerialException,
    ) as exc:
        logger.warning(
            "COMMAND ERROR: %s | command=%r",
            exc,
            command,
        )

        return True, False, f"ERROR: {exc}"

    except Exception as exc:
        logger.exception(
            "Unexpected command error: %s",
            command,
        )

        return True, False, f"ERROR: {exc}"


# ============================================================
# Senderアプリケーション（TCPサーバーとコンソール）
# ============================================================


class SenderApp:
    """シリアルポート・排他ロック・TCPサーバーの状態を管理するクラス"""

    def __init__(self, ser, logger, config):
        self.ser = ser
        self.logger = logger
        self.config = config
        self.serial_lock = threading.Lock()
        self.stop_event = threading.Event()

    def handle_client(self, conn, addr):
        """1つのTCPクライアントを処理する。

        接続を維持して再利用し、受信した各行を1コマンドとして処理する。
        コマンド終了後に応答行（"OK: ..." / "ERROR: ..."）を1件だけ返す。
        """
        self.logger.info(
            "TCP client connected: %s",
            addr,
        )

        try:
            with conn:
                # 小さな要求・応答メッセージの遅延を避ける。
                conn.setsockopt(
                    socket.IPPROTO_TCP,
                    socket.TCP_NODELAY,
                    1,
                )

                reader = conn.makefile(
                    "r",
                    encoding="utf-8",
                    errors="replace",
                    newline="\n",
                )

                with reader:
                    for line in reader:
                        if self.stop_event.is_set():
                            break

                        command = line.rstrip("\r\n")

                        if not command:
                            continue

                        self.logger.info(
                            "TCP COMMAND from %s: %s",
                            addr,
                            command,
                        )

                        # すべてのシリアル操作を排他制御する。
                        with self.serial_lock:
                            if not self.ser.is_open:
                                raise serial.SerialException("Serial port is closed")

                            _, _, message = process_command(
                                self.ser,
                                self.logger,
                                command,
                                allow_exit=False,
                                stop_event=self.stop_event,
                                chunk_size=self.config.chunk_size,
                                line_ending=self.config.line_ending,
                            )

                        response = message.replace("\r", " ").replace("\n", " ")

                        conn.sendall((response + "\n").encode("utf-8"))

        except ConnectionError as exc:
            # 常時接続クライアントが切断した場合（正常系）。
            self.logger.warning(
                "TCP client connection lost: %s (%s)",
                addr,
                exc,
            )

        except OSError:
            self.logger.exception(
                "TCP client communication error: %s",
                addr,
            )

        except Exception:
            self.logger.exception(
                "TCP client error: %s",
                addr,
            )

        finally:
            self.logger.info(
                "TCP client disconnected: %s",
                addr,
            )

    def start_tcp_server(self):
        server = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        server.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_REUSEADDR,
            1,
        )

        try:
            server.bind((self.config.tcp_host, self.config.tcp_port))
            server.listen(self.config.tcp_backlog)
            server.settimeout(self.config.tcp_accept_timeout)

            self.logger.info(
                "TCP server started: %s:%d",
                self.config.tcp_host,
                self.config.tcp_port,
            )

            while not self.stop_event.is_set():
                try:
                    conn, addr = server.accept()

                except socket.timeout:
                    continue

                client_thread = threading.Thread(
                    target=self.handle_client,
                    args=(conn, addr),
                    daemon=True,
                )

                client_thread.start()

        except OSError:
            if not self.stop_event.is_set():
                self.logger.exception("TCP server failed")
                self.stop_event.set()

        finally:
            server.close()
            self.logger.info("TCP server stopped")

    def run(self, server_only=False):
        tcp_thread = threading.Thread(
            target=self.start_tcp_server,
            name="tcp-server",
            daemon=True,
        )

        tcp_thread.start()

        exit_code = 0

        try:
            if server_only:
                # controler.pyがこのプロセスを管理する。
                # 標準入力は読み取らない。
                self.logger.info(
                    "Server-only mode: waiting for TCP commands on %s:%d",
                    self.config.tcp_host,
                    self.config.tcp_port,
                )

                while not self.stop_event.wait(0.5):
                    if not tcp_thread.is_alive():
                        self.logger.error("TCP server thread stopped unexpectedly")
                        exit_code = 1
                        break

                if not tcp_thread.is_alive():
                    exit_code = 1

            else:
                # 手動実行用の対話モード。
                print("Serial sender started.")
                print(f"Serial: {self.config.serial_port} ({self.config.baudrate} bps)")
                print(f"TCP:    {self.config.tcp_host}:{self.config.tcp_port}")
                print("Type 'help' for commands. Type 'exit' to stop sender.")

                while not self.stop_event.is_set():
                    try:
                        command = input("> ")

                    except EOFError:
                        print()
                        break

                    except KeyboardInterrupt:
                        print()
                        self.logger.info("Keyboard interrupt: return to prompt")
                        continue

                    # コンソールとTCPクライアントで同じシリアル排他ロックを共有する。
                    with self.serial_lock:
                        keep_running, _, message = process_command(
                            self.ser,
                            self.logger,
                            command,
                            allow_exit=True,
                            stop_event=self.stop_event,
                            chunk_size=self.config.chunk_size,
                            line_ending=self.config.line_ending,
                        )

                    if message and message != "EXIT":
                        print(message)

                    if not keep_running:
                        break

        except KeyboardInterrupt:
            self.logger.info("Sender interrupted")

        finally:
            self.stop_event.set()

            tcp_thread.join(timeout=self.config.tcp_accept_timeout + 1.0)

            with self.serial_lock:
                if self.ser.is_open:
                    self.ser.close()

            self.logger.info("Serial port closed")
            self.logger.info("Sender stopped")

        return exit_code


# ============================================================
# メイン処理
# ============================================================


def main(server_only=False, config_path=None, normalized_config=False):
    try:
        if normalized_config:
            if config_path is None:
                raise ValueError("正規化済みsender設定のパスが指定されていません")
            config = load_normalized_config(config_path)
        else:
            config = load_config(config_path, explicit=config_path is not None)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"設定ファイルの読み込みに失敗しました: {exc}", file=sys.stderr)
        return 1

    logger = setup_logger(config)

    logger.info(
        "Sender starting (server_only=%s)",
        server_only,
    )

    try:
        ser = open_serial(config, logger)

    except (serial.SerialException, OSError):
        logger.exception(
            "Failed to open serial port: %s",
            config.serial_port,
        )

        return 1

    app = SenderApp(ser, logger, config)

    previous_sigterm = None
    if server_only:
        # 管理モードでは、SIGTERMで正常終了を要求する。
        previous_sigterm = signal.signal(
            signal.SIGTERM,
            lambda signum, frame: app.stop_event.set(),
        )

    try:
        return app.run(server_only=server_only)
    finally:
        if previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)


# ============================================================
# エントリーポイント
# ============================================================

def cli_main():
    parser = argparse.ArgumentParser(description="Serial sender")

    parser.add_argument(
        "--server-only",
        action="store_true",
        help="Run as a TCP-controlled background process without console input",
    )

    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help="JSON configuration file (default: configs/sender_config.json)",
    )
    parser.add_argument(
        "--normalized-config",
        action="store_true",
        help="Load a normalized configuration generated by controler.py",
    )

    args = parser.parse_args()

    return main(
        server_only=args.server_only,
        config_path=args.config,
        normalized_config=args.normalized_config,
    )


if __name__ == "__main__":
    sys.exit(cli_main())
