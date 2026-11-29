import argparse
import json
import logging
import queue
import re
import shlex
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from com_test_controller.controller_config import (
    DEFAULT_CONTROL_CONFIG,
    DEFAULT_CONFIG_FILE,
    DEFAULT_SENDER_CONFIG,
    FDX_ENDPOINT_OPTIONS,
    OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS,
    RECEIVER_CONFIG_OPTIONAL_KEYS,
    REQUIRED_FDX_CONFIG_KEYS,
    REQUIRED_RECEIVER_BASE_CONFIG_KEYS,
    REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS,
    SCRIPT_DIR,
    SENDER_TRANSPORT_CONFIG_KEYS,
    ControlConfig,
    load_config,
)
from com_test_controller.controller_logging import prepare_run_logs, setup_logger
from com_test_controller.fdx_scenario_runner import FdxScenarioRunner
from com_test_controller.process_manager import (
    start_process,
    stop_process,
    write_temp_config,
)
from com_test_controller.receiver_notifications import (
    ReceiverHandler,
    ReceiverTCPServer,
)
from com_test_controller.sender_client import SenderClient
from com_test_controller.scenario_validation import (
    _resolve_scenario_file,
    _validate_and_normalize_scenario,
    load_scenario,
    validate_scenario,
)
from com_test_controller.sender_client import SenderClient
from com_test_controller.time_utils import milliseconds_to_seconds, monotonic_ms
from com_test_controller.validation import require_str

logger = logging.getLogger("control")


# ============================================================
# ユーティリティ・バリデーションヘルパー
# ============================================================


def format_time(epoch=None):
    """ISO 8601形式(ミリ秒・タイムゾーン付き)の文字列を返す"""

    if epoch is None:
        moment = datetime.now()
    else:
        moment = datetime.fromtimestamp(epoch)

    return moment.astimezone().isoformat(timespec="milliseconds")


def _monotonic_ms() -> float:
    return monotonic_ms()


def is_match(received, expected, match_type):
    """受信データと期待値を比較する"""

    if match_type == "exact":
        return received == expected

    if match_type == "contains":
        return expected in received

    if match_type == "regex":
        return re.search(expected, received) is not None

    raise ValueError(f"未対応のmatch指定です: {match_type}")


# ============================================================
# シナリオ実行ランナー
# ============================================================


class ControlRunner:
    """シナリオ実行と複数プロセス・通信・結果の状態を管理するクラス"""

    def __init__(self, config=None, sender_clients=None):
        self.config = config or load_config()
        if sender_clients is None:
            sender_clients = {
                name: SenderClient(
                    scfg["tcp_host"],
                    scfg["tcp_port"],
                    name=name,
                    connect_timeout_ms=self.config.connect_timeout_ms,
                )
                for name, scfg in self.config.senders.items()
                if scfg.get("transport", "serial") == "serial"
            }
        self.sender_clients = sender_clients
        self.received_queues = {name: queue.Queue() for name in self.config.receivers}
        self.stop_event = threading.Event()
        self.sender_processes = {}
        self.receiver_processes = {}
        self.fdx_runner = FdxScenarioRunner(self.config, self.stop_event)
        self.fdx_clients = self.fdx_runner.fdx_clients
        self.fdx_data_loggers = self.fdx_runner.fdx_data_loggers
        self.scenario_dir = Path(self.config.base_dir)

    # ---------------- 通信・起動待機 ----------------

    def _default_sender_name(self):
        return next(iter(self.sender_clients))

    def _default_receiver_name(self):
        return next(
            name
            for name, config in self.config.receivers.items()
            if config.get("transport", "serial") == "serial"
        )

    def send_command(self, text, sender_name=None, timeout_ms=None):
        """
        指定したsender.pyへテキスト送信コマンドを送り、送信完了まで待つ。

        sender.pyのプロトコル:
            send <text>\\n  ->  OK: <n> bytes sent\\n  /  ERROR: <message>\\n
        """

        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("sender_nameを指定してください")
            sender_name = self._default_sender_name()

        client = self.sender_clients[sender_name]

        if timeout_ms is None:
            timeout_ms = self.config.default_send_timeout_ms

        require_str(text, "send.text", allow_newline=False)

        command = f"send {shlex.quote(text)}"
        started_ms = _monotonic_ms()

        try:
            response = client.request(command, timeout_ms)

        except OSError:
            logger.exception("sender.py[%s]への送信指示に失敗しました", sender_name)
            raise

        elapsed_ms = _monotonic_ms() - started_ms

        if not response.startswith("OK"):
            logger.error(
                "SEND [%s] failed: %r -> %s",
                sender_name,
                text,
                response,
            )

            raise RuntimeError(
                f"sender.py[{sender_name}]が送信に失敗しました: {response}"
            )

        logger.info(
            "SEND [%s] completed: %r (%s, %.3f ms)",
            sender_name,
            text,
            response,
            elapsed_ms,
        )

        return response


    def send_file_command(
        self,
        filename,
        sender_name=None,
        timeout_ms=None,
        encoding=None,
    ):
        """指定senderへテキストファイル送信コマンドを送り、完了まで待つ"""

        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("sender_nameを指定してください")
            sender_name = self._default_sender_name()

        client = self.sender_clients[sender_name]

        if timeout_ms is None:
            timeout_ms = self.config.default_send_timeout_ms

        filename = require_str(
            str(filename),
            "send_file.file",
            allow_newline=False,
            allow_empty=False,
        )
        command = f"sendfile {shlex.quote(filename)}"
        if encoding is not None:
            encoding = require_str(
                encoding,
                "send_file.encoding",
                allow_newline=False,
                allow_empty=False,
            )
            command += f" --encoding {shlex.quote(encoding)}"

        started_ms = _monotonic_ms()
        try:
            response = client.request(command, timeout_ms)
        except OSError:
            logger.exception("sender.py[%s]へのファイル送信指示に失敗しました", sender_name)
            raise

        elapsed_ms = _monotonic_ms() - started_ms
        if not response.startswith("OK"):
            logger.error(
                "SEND_FILE [%s] failed: %r -> %s",
                sender_name,
                filename,
                response,
            )
            raise RuntimeError(
                f"sender.py[{sender_name}]がファイル送信に失敗しました: {response}"
            )

        logger.info(
            "SEND_FILE [%s] completed: %r (%s, %.3f ms)",
            sender_name,
            filename,
            response,
            elapsed_ms,
        )
        return response

    def wait_sender_ready(self, sender_name, timeout_ms=None):
        """指定sender.pyのTCPサーバーが起動するまで待機し、常時接続を確立する"""

        if timeout_ms is None:
            timeout_ms = self.config.startup_timeout_ms

        client = self.sender_clients[sender_name]
        process = self.sender_processes.get(sender_name)
        deadline_ms = _monotonic_ms() + timeout_ms

        while _monotonic_ms() < deadline_ms:
            if self.stop_event.is_set():
                raise InterruptedError("起動処理が中断されました")

            if process is not None and process.poll() is not None:
                raise RuntimeError(f"sender.py[{sender_name}]が起動途中で終了しました")

            try:
                client.connect(timeout_ms=500)

                response = client.request("ping", timeout_ms=2000)

                if response.startswith("OK"):
                    logger.info("sender.py[%s] ready", sender_name)
                    return

                logger.warning(
                    "sender.py[%s]のpingに想定外の応答: %s",
                    sender_name,
                    response,
                )

            except OSError:
                pass

            client.close()
            time.sleep(milliseconds_to_seconds(200))

        raise TimeoutError(f"sender.py[{sender_name}]の起動待ちがタイムアウトしました")

    def stop_children(self):
        """すべてのsender / receiver子プロセスを終了する"""

        self.stop_event.set()

        # sender.pyへの接続を先に閉じる(sender.py側が切断を正常に検知できる)
        for client in self.sender_clients.values():
            client.close()

        # receiver群を先に終了
        for name, proc in list(self.receiver_processes.items()):
            stop_process(
                proc,
                f"receiver.py[{name}]",
                self.config.shutdown_timeout_ms,
            )
        self.receiver_processes.clear()

        for name, proc in list(self.sender_processes.items()):
            stop_process(
                proc,
                f"sender.py[{name}]",
                self.config.shutdown_timeout_ms,
            )
        self.sender_processes.clear()

    # ---------------- 受信キュー・結果管理 ----------------

    def clear_received_queue(self, receiver_name=None):
        """指定receiver(未指定時はすべて)の受信済みデータを破棄する"""

        targets = (
            [receiver_name]
            if receiver_name is not None
            else list(self.received_queues.keys())
        )

        total_count = 0

        for name in targets:
            target_queue = self.received_queues[name]
            count = 0

            while True:
                try:
                    target_queue.get_nowait()
                    count += 1
                except queue.Empty:
                    break

            total_count += count
            logger.info(
                "RX queue [%s] cleared: %d item(s)",
                name,
                count,
            )

        return total_count

    # ---------------- ステップ実行 ----------------

    def execute_comment(self, step):
        text = step.get("text", "")
        logger.info("[COMMENT] %s", text)

    def execute_send_text(self, step, default_send_timeout_ms):
        """send_textステップでテキストを送信する"""

        sender_name = step.get("sender")
        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("複数のsenderが存在するため 'sender' の指定が必須です")
            sender_name = self._default_sender_name()

        text = step["text"]
        repeat = step.get("repeat", 1)
        interval_ms = step.get("interval_ms", 0)
        timeout_ms = step.get("timeout_ms", default_send_timeout_ms)

        for index in range(repeat):
            if self.stop_event.is_set():
                raise InterruptedError("シナリオが中断されました")

            # sender.pyの応答(送信完了)を待ってから次へ進む
            self.send_command(
                text,
                sender_name=sender_name,
                timeout_ms=timeout_ms,
            )

            if index < repeat - 1 and interval_ms > 0:
                if self.stop_event.wait(milliseconds_to_seconds(interval_ms)):
                    raise InterruptedError("シナリオが中断されました")

    def execute_send_file(self, step, default_send_timeout_ms, index):
        """send_fileステップでテキストファイルを送信する"""

        sender_name = step.get("sender")
        if sender_name is None:
            if len(self.sender_clients) != 1:
                raise ValueError("複数のsenderが存在するため 'sender' の指定が必須です")
            sender_name = self._default_sender_name()

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        path = _resolve_scenario_file(
            step["file"], self.config, index, base_dir=self.scenario_dir
        )
        self.send_file_command(
            path,
            sender_name=sender_name,
            timeout_ms=step.get("timeout_ms", default_send_timeout_ms),
            encoding=step.get("encoding"),
        )

    def execute_wait(self, step):
        """waitコマンド"""

        wait_ms = step["milliseconds"]
        logger.info("[WAIT] %.3f ms", wait_ms)

        if self.stop_event.wait(milliseconds_to_seconds(wait_ms)):
            raise InterruptedError("シナリオが中断されました")

    def execute_wait_for(self, step, default_timeout_ms, index=None):
        """特定の受信データが来るまで待機する"""

        receiver_name = step.get("receiver")
        if receiver_name is None:
            if len(self.received_queues) != 1:
                raise ValueError(
                    "複数のreceiverが存在するため 'receiver' の指定が必須です"
                )
            receiver_name = self._default_receiver_name()

        target_queue = self.received_queues[receiver_name]

        expected = step["text"]
        match_type = step.get("match", "exact")
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        on_timeout = step.get("on_timeout", "stop")

        logger.info(
            "[WAIT_FOR] receiver=%s expected=%r match=%s timeout=%.3f ms",
            receiver_name,
            expected,
            match_type,
            timeout_ms,
        )

        started_ms = _monotonic_ms()
        deadline_ms = started_ms + timeout_ms

        matched_item = None
        checked_count = 0
        mismatches = []

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()

            try:
                if remaining_ms <= 0:
                    # timeout=0 の場合でもキューに溜まっている受信済みデータは確認する
                    item = target_queue.get_nowait()
                else:
                    item = target_queue.get(
                        timeout=milliseconds_to_seconds(min(remaining_ms, 200))
                    )

            except queue.Empty:
                if remaining_ms <= 0:
                    break
                continue

            received_at, received = item
            checked_count += 1

            logger.info(
                "[WAIT_FOR] [%s] checking received=%r",
                receiver_name,
                received,
            )

            if is_match(received, expected, match_type):
                matched_item = item
                break

            mismatches.append((received_at, received))

        elapsed_ms = _monotonic_ms() - started_ms
        if matched_item is not None:
            logger.info(
                "[WAIT_FOR] [%s] matched: %r checked=%d elapsed=%.3f ms",
                receiver_name,
                matched_item[1],
                checked_count,
                elapsed_ms,
            )
            return True

        if self.stop_event.is_set():
            logger.warning(
                "[WAIT_FOR] [%s] interrupted checked=%d elapsed=%.3f ms",
                receiver_name,
                checked_count,
                elapsed_ms,
            )
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR] [%s] timeout: expected=%r checked=%d mismatch=%d elapsed=%.3f ms",
            receiver_name,
            expected,
            checked_count,
            len(mismatches),
            elapsed_ms,
        )
        for mismatch_index, (received_at, received) in enumerate(mismatches, start=1):
            logger.warning(
                "[WAIT_FOR] [%s] mismatch[%d]: received_at=%s text=%r",
                receiver_name,
                mismatch_index,
                format_time(received_at),
                received,
            )

        if on_timeout == "continue":
            return False

        raise TimeoutError(
            f"受信待ちがタイムアウトしました [{receiver_name}]: {expected!r}"
        )

    def execute_wait_for_all(self, step, default_timeout_ms):
        checks = {check["receiver"]: check for check in step["checks"]}
        pending = dict(checks)
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        deadline_ms = _monotonic_ms() + timeout_ms
        on_timeout = step.get("on_timeout", "stop")
        drain_initial_queues = timeout_ms == 0

        logger.info(
            "[WAIT_FOR_ALL] receivers=%s timeout=%.3f ms",
            sorted(pending),
            timeout_ms,
        )

        while pending and not self.stop_event.is_set():
            made_progress = False

            for receiver_name in list(pending):
                target_queue = self.received_queues[receiver_name]
                check = pending[receiver_name]

                while True:
                    if not drain_initial_queues and _monotonic_ms() >= deadline_ms:
                        break
                    try:
                        received_at, received = target_queue.get_nowait()
                    except queue.Empty:
                        break

                    made_progress = True
                    if is_match(
                        received,
                        check["text"],
                        check.get("match", "exact"),
                    ):
                        logger.info(
                            "[WAIT_FOR_ALL] [%s] matched: %r",
                            receiver_name,
                            received,
                        )
                        del pending[receiver_name]
                        break

                    logger.info(
                        "[WAIT_FOR_ALL] [%s] mismatch: received_at=%s text=%r",
                        receiver_name,
                        format_time(received_at),
                        received,
                    )

            if not pending:
                return True

            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break
            if not made_progress:
                self.stop_event.wait(
                    milliseconds_to_seconds(min(remaining_ms, 50))
                )
            drain_initial_queues = False

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_ALL] timeout: pending receivers=%s",
            sorted(pending),
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"複数receiverの受信待ちがタイムアウトしました: {sorted(pending)}"
        )

    def execute_clear_rx(self, step):
        """clear_rxコマンド"""

        self.clear_received_queue(receiver_name=step.get("receiver"))

    def execute_step(self, step, index, default_timeout_ms, send_timeout_ms):
        """1ステップを実行する"""

        step_type = step.get("type")
        step_name = step.get("name")
        started_ms = _monotonic_ms()

        logger.info(
            "STEP START: %d %s name=%r",
            index,
            step_type,
            step_name,
        )

        try:
            if step_type == "comment":
                self.execute_comment(step)

            elif step_type == "send_text":
                self.execute_send_text(step, send_timeout_ms)

            elif step_type == "send_fdx":
                self.fdx_runner.execute_send_fdx(step)

            elif step_type == "send_fdx_fields":
                self.fdx_runner.execute_send_fdx_fields(step)

            elif step_type == "send_fdx_commands":
                self.fdx_runner.execute_send_fdx_commands(step)

            elif step_type == "call_fdx_function":
                self.fdx_runner.execute_call_fdx_function(step, default_timeout_ms)

            elif step_type == "start_measurement":
                self.fdx_runner.execute_fdx_measurement(step, "start")

            elif step_type == "stop_measurement":
                self.fdx_runner.execute_fdx_measurement(step, "stop")

            elif step_type == "send_file":
                self.execute_send_file(step, send_timeout_ms, index)

            elif step_type == "wait":
                self.execute_wait(step)

            elif step_type == "wait_for":
                self.execute_wait_for(step, default_timeout_ms, index)

            elif step_type == "wait_for_all":
                self.execute_wait_for_all(step, default_timeout_ms)

            elif step_type == "wait_for_fdx":
                self.fdx_runner.execute_wait_for_fdx(step, default_timeout_ms)

            elif step_type == "wait_for_fdx_fields":
                self.fdx_runner.execute_wait_for_fdx_fields(step, default_timeout_ms)

            elif step_type == "wait_for_fdx_stream":
                self.fdx_runner.execute_wait_for_fdx_stream(step, default_timeout_ms)

            elif step_type == "request_fdx_status":
                self.fdx_runner.execute_request_fdx_status(step, default_timeout_ms)

            elif step_type == "clear_rx":
                self.execute_clear_rx(step)

            else:
                raise ValueError(f"未対応のステップです: {step_type}")

        except Exception as exc:
            elapsed_ms = _monotonic_ms() - started_ms
            if isinstance(exc, InterruptedError):
                logger.warning(
                    "STEP INTERRUPTED: %d %s name=%r elapsed=%.3f ms reason=%s",
                    index,
                    step_type,
                    step_name,
                    elapsed_ms,
                    exc,
                )
            else:
                logger.error(
                    "STEP FAILED: %d %s name=%r elapsed=%.3f ms reason=%s",
                    index,
                    step_type,
                    step_name,
                    elapsed_ms,
                    exc,
                )
            raise

        elapsed_ms = _monotonic_ms() - started_ms
        logger.info(
            "STEP END: %d %s name=%r status=success elapsed=%.3f ms",
            index,
            step_type,
            step_name,
            elapsed_ms,
        )

    def execute_scenario(self, scenario):
        """JSONシナリオを順番に実行する"""

        name = scenario.get("name", "Unnamed scenario")
        settings = scenario.get("settings", {})

        stop_on_error = settings.get("stop_on_error", True)
        default_timeout_ms = settings.get("default_timeout_ms", 10000)
        send_timeout_ms = settings.get(
            "send_timeout_ms",
            self.config.default_send_timeout_ms,
        )

        steps = scenario["steps"]

        logger.info("========================================")
        logger.info("SCENARIO START: %s", name)
        logger.info("========================================")

        success_count = 0
        failure_count = 0
        started_ms = _monotonic_ms()

        for index, step in enumerate(steps, start=1):
            if self.stop_event.is_set():
                raise InterruptedError("シナリオが中断されました")

            logger.info(
                "STEP %d/%d",
                index,
                len(steps),
            )

            try:
                self.execute_step(step, index, default_timeout_ms, send_timeout_ms)
                success_count += 1

            except InterruptedError:
                # 中断はstop_on_errorに関わらず即座に伝播させる
                raise

            except Exception:
                failure_count += 1

                if stop_on_error:
                    raise

        logger.info("========================================")
        logger.info(
            "SCENARIO END: %s success=%d failure=%d elapsed=%.3f ms",
            name,
            success_count,
            failure_count,
            _monotonic_ms() - started_ms,
        )
        logger.info("========================================")

    # ---------------- 全体ライフサイクル ----------------

    def run(self, scenario_path):
        """サーバー・複数子プロセスの起動からシナリオ実行・終了処理までを制御する"""

        run_started_at = time.time()
        run_started_ms = _monotonic_ms()
        tcp_server = None
        server_thread = None
        temp_config_paths = []
        exit_code = 1
        run_status = "failed"
        exit_reason = "not completed"

        try:
            if not scenario_path.exists():
                raise FileNotFoundError(scenario_path)

            self.config, run_log_dir = prepare_run_logs(
                self.config,
                scenario_path,
                run_started_at,
            )
            setup_logger(self.config)
            self.fdx_runner.config = self.config
            self.fdx_runner.setup_fdx_data_loggers()
            logger.info("Run log directory: %s", run_log_dir)

            scenario = load_scenario(scenario_path)
            self.scenario_dir = Path(scenario_path).resolve().parent
            scenario = _validate_and_normalize_scenario(
                scenario,
                self.config,
                scenario_dir=self.scenario_dir,
            )
            has_serial_receivers = any(
                config.get("transport", "serial") == "serial"
                for config in self.config.receivers.values()
            )
            if has_serial_receivers:
                # receiver.pyからの通知を先に受け付ける
                tcp_server = ReceiverTCPServer(
                    (self.config.control_host, self.config.control_port),
                    ReceiverHandler,
                    self.received_queues,
                )

                server_thread = threading.Thread(
                    target=tcp_server.serve_forever,
                    name="receiver-tcp-server",
                    daemon=True,
                )
                server_thread.start()

                logger.info(
                    "Control TCP server started: %s:%d",
                    self.config.control_host,
                    self.config.control_port,
                )

            # すべての sender.py を起動し、準備完了を待つ
            for name, scfg in self.config.senders.items():
                if scfg.get("transport", "serial") != "serial":
                    continue
                serial_config = {
                    key: value
                    for key, value in scfg.items()
                    if key in DEFAULT_SENDER_CONFIG
                }
                cfg_path = write_temp_config(serial_config, f"sender_{name}_")
                temp_config_paths.append(cfg_path)

                self.sender_processes[name] = start_process(
                    self.config.sender_module,
                    f"sender.py[{name}]",
                    cwd=self.config.base_dir,
                    extra_args=[
                        "--server-only",
                        "--normalized-config",
                        "--config",
                        str(cfg_path),
                    ],
                )

            for name in self.sender_processes:
                self.wait_sender_ready(name)

            # すべての receiver.py を起動
            for name, rcfg in self.config.receivers.items():
                if rcfg.get("transport", "serial") != "serial":
                    continue
                serial_config = {
                    key: value
                    for key, value in rcfg.items()
                    if key in REQUIRED_RECEIVER_BASE_CONFIG_KEYS
                    | REQUIRED_SERIAL_RECEIVER_CONFIG_KEYS
                    | OPTIONAL_SERIAL_RECEIVER_CONFIG_KEYS
                    | {"name"}
                }
                cfg_path = write_temp_config(serial_config, f"receiver_{name}_")
                temp_config_paths.append(cfg_path)

                self.receiver_processes[name] = start_process(
                    self.config.receiver_module,
                    f"receiver.py[{name}]",
                    cwd=self.config.base_dir,
                    extra_args=[
                        "--normalized-config",
                        "--config",
                        str(cfg_path),
                    ],
                )

            if self.receiver_processes:
                # receiver.pyの起動猶予
                time.sleep(milliseconds_to_seconds(1000))

                for name, proc in self.receiver_processes.items():
                    if proc.poll() is not None:
                        raise RuntimeError(f"receiver.py[{name}]が起動途中で終了しました")

            # シナリオ実行
            self.execute_scenario(scenario)

            logger.info("All scenario steps completed")

            exit_code = 0

        except KeyboardInterrupt:
            logger.warning("Interrupted by user or signal")
            exit_code = 130
            run_status = "interrupted"
            exit_reason = "KeyboardInterrupt or SIGTERM"

        except Exception as exc:
            logger.exception("Control execution failed")
            exit_code = 1
            exit_reason = f"{type(exc).__name__}: {exc}"

        finally:
            self.stop_children()
            self.fdx_runner.close_fdx_resources()

            if tcp_server is not None:
                tcp_server.shutdown()
                tcp_server.server_close()

            if server_thread is not None:
                server_thread.join(timeout=milliseconds_to_seconds(2000))

            for temp_path in temp_config_paths:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

            elapsed_ms = _monotonic_ms() - run_started_ms
            if exit_code == 0:
                run_status = "completed"
                exit_reason = "all scenario steps completed"

            logger.info(
                "RUN SUMMARY: status=%s exit_code=%d elapsed=%.3f ms reason=%s",
                run_status,
                exit_code,
                elapsed_ms,
                exit_reason,
            )
            logger.info("Control stopped")

        return exit_code


# ============================================================
# メイン処理
# ============================================================


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="JSON scenario based communication controller"
    )

    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "-c",
        "--config",
        type=Path,
        help="JSON configuration file (use together with --scenario)",
    )

    selection.add_argument(
        "--profile",
        help="load configs/<name>.json and scenarios from scenarios/",
    )

    parser.add_argument(
        "-s",
        "--scenario",
        type=Path,
        help="scenario JSON file; with --profile, relative to scenarios/",
    )

    args = parser.parse_args(argv)
    if args.profile is not None:
        if args.scenario is None:
            parser.error("--profile requires --scenario")
    elif args.config is None or args.scenario is None:
        parser.error("specify --profile or both --config and --scenario")

    return args


def resolve_paths(args):
    if args.profile is not None:
        if (
            not args.profile
            or args.profile in {".", ".."}
            or Path(args.profile).name != args.profile
        ):
            raise ValueError(f"不正なプロファイル名です: {args.profile}")

        repository_dir = Path.cwd().resolve()
        configs_dir = (repository_dir / "configs").resolve()
        scenarios_dir = (repository_dir / "scenarios").resolve()

        scenario_path = Path(args.scenario).expanduser()
        if not scenario_path.is_absolute():
            scenario_path = scenarios_dir / scenario_path
        scenario_path = scenario_path.resolve()
        if not scenario_path.is_relative_to(scenarios_dir):
            raise ValueError(
                f"scenarios外のシナリオは指定できません: {args.scenario}"
            )

        return configs_dir / f"{args.profile}.json", scenario_path

    config_path = args.config
    if not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()

    scenario_path = args.scenario
    if not scenario_path.is_absolute():
        scenario_path = (Path.cwd() / scenario_path).resolve()

    return config_path, scenario_path


def main(argv=None):
    args = parse_args(argv)

    try:
        config_path, scenario_path = resolve_paths(args)
        config = load_config(config_path, explicit=True)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"設定ファイルの読み込みに失敗しました: {exc}", file=sys.stderr)
        return 1

    def _handle_sigterm(signum, frame):
        raise KeyboardInterrupt("SIGTERM received")

    previous_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        runner = ControlRunner(config=config)
        return runner.run(scenario_path)
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    sys.exit(main())
