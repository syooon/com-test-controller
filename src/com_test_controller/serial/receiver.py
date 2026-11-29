import argparse
import json
import logging
import signal
import socket
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import serial
from com_test_controller.config_utils import read_json_object, resolve_path as _resolve_path
from com_test_controller.serial.line_endings import (
    DEFAULT_LINE_ENDING,
    extract_complete_lines,
    require_line_ending as _require_line_ending,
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

# ============================================================
# 設定
# ============================================================

SCRIPT_DIR = Path(__file__).resolve().parent
REQUIRED_CONFIG_KEYS = frozenset(
    {
        "name",
        "base_dir",
        "port",
        "baudrate",
        "timeout_ms",
        "log_dir",
        "log_file",
        "control_host",
        "control_port",
        "notify_timeout_ms",
    }
)
OPTIONAL_CONFIG_KEYS = frozenset({"line_ending"})


@dataclass(frozen=True)
class ReceiverConfig:
    name: str
    base_dir: Path
    port: str
    baudrate: int
    timeout: float
    log_dir: Path
    log_file: Path
    control_host: str
    control_port: int
    notify_timeout: float
    line_ending: str


def load_config(config_path=None):
    """JSON設定ファイルを読み込み、ReceiverConfigを構築する。"""
    if config_path is None:
        raise ValueError("receiver設定ファイルのパスが指定されていません")

    raw, _target_path, anchor_dir = read_json_object(
        config_path,
        Path(config_path),
        SCRIPT_DIR,
        explicit=True,
    )
    missing_keys = REQUIRED_CONFIG_KEYS - set(raw)
    unknown_keys = set(raw) - REQUIRED_CONFIG_KEYS - OPTIONAL_CONFIG_KEYS
    if missing_keys:
        raise ValueError(f"receiver設定に必須キーが不足しています: {sorted(missing_keys)}")
    if unknown_keys:
        raise ValueError(f"receiver設定に未対応のキーがあります: {sorted(unknown_keys)}")

    raw_base_dir = _require_str(raw["base_dir"], "base_dir", allow_empty=False)
    base_dir = _resolve_path(raw_base_dir, anchor_dir)

    log_dir_raw = _require_str(raw["log_dir"], "log_dir", allow_empty=False)
    log_dir = _resolve_path(log_dir_raw, base_dir)

    log_file_raw = _require_str(raw["log_file"], "log_file", allow_empty=False)
    log_file = _resolve_path(log_file_raw, log_dir)

    return ReceiverConfig(
        name=_require_str(raw["name"], "name", allow_empty=False),
        base_dir=base_dir,
        port=_require_str(raw["port"], "port", allow_empty=False),
        baudrate=_require_int(raw["baudrate"], "baudrate", min_value=1),
        timeout=_require_number(
            raw["timeout_ms"], "timeout_ms", allow_zero=True
        ) / 1000,
        log_dir=log_dir,
        log_file=log_file,
        control_host=_require_str(
            raw["control_host"], "control_host", allow_empty=False
        ),
        control_port=_require_int(
            raw["control_port"], "control_port", min_value=1, max_value=65535
        ),
        notify_timeout=_require_number(
            raw["notify_timeout_ms"], "notify_timeout_ms", allow_zero=False
        ) / 1000,
        line_ending=_require_line_ending(
            raw.get("line_ending", DEFAULT_LINE_ENDING)
        ),
    )


def load_normalized_config(config_path):
    """controller.pyが正規化済みの設定を読み込む。既定値の再適用は行わない。"""
    if config_path is None:
        raise ValueError("正規化済みreceiver設定のパスが指定されていません")

    raw, _target_path, _anchor_dir = read_json_object(
        config_path,
        Path(config_path),
        SCRIPT_DIR,
        explicit=True,
    )
    missing_keys = REQUIRED_CONFIG_KEYS - set(raw)
    unknown_keys = set(raw) - REQUIRED_CONFIG_KEYS - OPTIONAL_CONFIG_KEYS
    if missing_keys:
        raise ValueError(
            f"正規化済みreceiver設定にキーが不足しています: {sorted(missing_keys)}"
        )
    if unknown_keys:
        raise ValueError(
            f"正規化済みreceiver設定に未対応のキーがあります: {sorted(unknown_keys)}"
        )

    base_dir = Path(_require_str(raw["base_dir"], "base_dir", allow_empty=False))
    log_dir = Path(_require_str(raw["log_dir"], "log_dir", allow_empty=False))
    log_file = Path(_require_str(raw["log_file"], "log_file", allow_empty=False))
    if not base_dir.is_absolute():
        raise ValueError("正規化済みbase_dirは絶対パスにしてください")
    if not log_dir.is_absolute() or not log_file.is_absolute():
        raise ValueError("正規化済みlog_dirとlog_fileは絶対パスにしてください")

    return ReceiverConfig(
        name=_require_str(raw["name"], "name", allow_empty=False),
        base_dir=base_dir,
        port=_require_str(raw["port"], "port", allow_empty=False),
        baudrate=_require_int(raw["baudrate"], "baudrate", min_value=1),
        timeout=_require_number(
            raw["timeout_ms"], "timeout_ms", allow_zero=True
        ) / 1000,
        log_dir=log_dir,
        log_file=log_file,
        control_host=_require_str(
            raw["control_host"], "control_host", allow_empty=False
        ),
        control_port=_require_int(
            raw["control_port"], "control_port", min_value=1, max_value=65535
        ),
        notify_timeout=_require_number(
            raw["notify_timeout_ms"], "notify_timeout_ms", allow_zero=False
        ) / 1000,
        line_ending=_require_line_ending(
            raw.get("line_ending", DEFAULT_LINE_ENDING)
        ),
    )


# ============================================================
# ロガー
# ============================================================


def setup_loggers(config):
    """受信データ専用ロガーとエラー通知用ロガーを初期化する"""

    config.log_dir.mkdir(parents=True, exist_ok=True)
    config.log_file.parent.mkdir(parents=True, exist_ok=True)

    # 受信データ専用ロガー (receiver.logには受信データのみ記録)
    data_logger = logging.getLogger("receiver.data")
    clear_logger_handlers(data_logger)
    data_logger.setLevel(logging.INFO)
    data_logger.addHandler(make_file_handler(
        config.log_file,
        "[%(asctime)s.%(msecs)03d] %(message)s",
    ))

    # 運用・エラーログ用ロガー (stderrへ出力)
    err_logger = logging.getLogger("receiver")
    clear_logger_handlers(err_logger)
    err_logger.setLevel(logging.INFO)
    err_logger.addHandler(make_console_handler(
        sys.stderr,
        f"[%(asctime)s.%(msecs)03d] %(levelname)s [{config.name}] %(message)s",
    ))

    return data_logger, err_logger


# ============================================================
# controller.pyへの通知
# ============================================================


class ControlNotifier:
    """
    controller.pyへのTCP通知クライアント(接続を再利用する)。

    通知形式:
        {"name": "<receiver名>", "hex": "..."}\n
    """

    def __init__(self, host, port, err_logger, name="default", timeout=3.0):
        self.host = host
        self.port = port
        self.err_logger = err_logger
        self.name = name
        self.timeout = timeout
        self._sock = None

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def notify(self, data):
        """受信した1行分のバイトデータをcontroller.pyへ通知する"""

        payload = (json.dumps({"name": self.name, "hex": data.hex()}) + "\n").encode(
            "utf-8"
        )

        for attempt in range(2):
            try:
                if self._sock is None:
                    sock = socket.create_connection(
                        (self.host, self.port),
                        timeout=self.timeout,
                    )
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    self._sock = sock

                self._sock.sendall(payload)
                return

            except OSError as exc:
                self.close()
                if attempt == 1:
                    self.err_logger.warning(
                        "controller.pyへの通知に失敗しました: %s",
                        exc,
                    )


# ============================================================
# 受信データのログ記録
# ============================================================


def log_received_line(data, data_logger):
    """
    1行分の受信データをログ出力する。

    ログ形式:
    2026-11-21 22:50:01.123 9
    """

    # CR/LFを除去してログに記録する
    trimmed = data.rstrip(b"\r\n")

    # UTF-8に変換
    text_data = trimmed.decode(
        "utf-8",
        errors="backslashreplace",
    )

    # 日時 + 実際の受信データのみ記録
    data_logger.info("%s", text_data)


# ============================================================
# 受信ループ
# ============================================================


def receive_loop(
    ser,
    data_logger,
    err_logger,
    notifier,
    stop_event,
    line_ending=DEFAULT_LINE_ENDING,
):
    buffer = bytearray()

    try:
        while not stop_event.is_set():
            # 溜まっている分は一括取得し、空の場合は1バイト到着時点で即座に返す
            waiting = ser.in_waiting
            data = ser.read(waiting if waiting > 0 else 1)

            if not data:
                continue

            buffer.extend(data)

            for line in extract_complete_lines(buffer, line_ending):
                # ログ記録
                log_received_line(line, data_logger)

                # controller.pyへ通知
                notifier.notify(line)

    except KeyboardInterrupt:
        err_logger.info("受信を中断しました")

    finally:
        # 終了時に改行なしの残余データがあればログに記録する
        # (controller.pyへの通知は1行単位のため対象外)
        if buffer:
            log_received_line(
                bytes(buffer),
                data_logger,
            )


# ============================================================
# メイン処理
# ============================================================


def main(port=None, baudrate=None, config_path=None, normalized_config=False):
    try:
        if normalized_config:
            if config_path is None:
                raise ValueError("正規化済みreceiver設定のパスが指定されていません")
            config = load_normalized_config(config_path)
        else:
            config = load_config(config_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"設定ファイルの読み込みに失敗しました: {exc}", file=sys.stderr)
        return 1

    try:
        target_port = port if port is not None else config.port
        target_baudrate = baudrate if baudrate is not None else config.baudrate
        target_port = _require_str(target_port, "--port", allow_empty=False)
        target_baudrate = _require_int(target_baudrate, "--baudrate", min_value=1)
    except ValueError as exc:
        print(f"receiverオプションが不正です: {exc}", file=sys.stderr)
        return 1

    data_logger, err_logger = setup_loggers(config)
    stop_event = threading.Event()
    notifier = ControlNotifier(
        config.control_host,
        config.control_port,
        err_logger,
        name=config.name,
        timeout=config.notify_timeout,
    )

    def _request_stop(signum, frame):
        stop_event.set()

    previous_sigint = signal.signal(signal.SIGINT, _request_stop)
    previous_sigterm = signal.signal(signal.SIGTERM, _request_stop)

    try:
        with serial.Serial(
            port=target_port,
            baudrate=target_baudrate,
            timeout=config.timeout,
        ) as ser:
            receive_loop(
                ser,
                data_logger,
                err_logger,
                notifier,
                stop_event,
                config.line_ending,
            )

    except serial.SerialException:
        err_logger.exception("シリアル通信エラーが発生しました")
        return 1

    except Exception:
        err_logger.exception("予期しないエラーが発生しました")
        return 1

    finally:
        notifier.close()
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)

    return 0


# ============================================================
# エントリーポイント
# ============================================================

def cli_main():
    parser = argparse.ArgumentParser(description="Serial receiver")
    parser.add_argument("--port", default=None, help="Serial port path")
    parser.add_argument("--baudrate", type=int, default=None, help="Serial baudrate")
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        required=True,
        help="JSON configuration file (required)",
    )
    parser.add_argument(
        "--normalized-config",
        action="store_true",
        help="Load a normalized configuration generated by controller.py",
    )
    args = parser.parse_args()

    return main(
        port=args.port,
        baudrate=args.baudrate,
        config_path=args.config,
        normalized_config=args.normalized_config,
    )


if __name__ == "__main__":
    sys.exit(cli_main())
