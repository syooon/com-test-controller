import logging
import select
import socket
import threading

from com_test_controller.time_utils import milliseconds_to_seconds, monotonic_ms


logger = logging.getLogger("control")


# ============================================================
# sender.pyへのTCP通信(接続を再利用する)
# ============================================================


class SenderClient:
    """
    sender.pyへの常時接続クライアント。

    - 1本のTCP接続を使い回す(コマンドごとに接続し直さない)
    - コマンドを1行送り、応答を1行受け取るまで待つ
      (sender.pyはシリアル送信とflushが終わってから応答するため、
       応答の受信 = 送信完了となる)
    - 接続が切れていた場合や想定外データ受信時は、送信前に検出して再接続する
    """

    def __init__(
        self,
        host,
        port,
        name="default",
        connect_timeout_ms: float = 3000,
    ):
        self.host = host
        self.port = port
        self.name = name
        self.connect_timeout_ms = connect_timeout_ms
        self._sock: socket.socket | None = None
        self._buffer = b""
        self._lock = threading.Lock()

    # ---------------- 接続管理 ----------------

    def connect(self, timeout_ms: float | None = None) -> None:
        with self._lock:
            self._connect_locked(
                self.connect_timeout_ms if timeout_ms is None else timeout_ms
            )

    def close(self):
        with self._lock:
            self._close_locked()

    def _connect_locked(self, timeout_ms: float) -> None:
        self._close_locked()

        sock = socket.create_connection(
            (self.host, self.port),
            timeout=milliseconds_to_seconds(timeout_ms),
        )
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

        self._sock = sock
        self._buffer = b""

        logger.info(
            "sender.py[%s] connected: %s:%d",
            self.name,
            self.host,
            self.port,
        )

    def _close_locked(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

            self._sock = None
            self._buffer = b""

    def _is_alive_locked(self):
        """接続が生きているか確認する(送信前チェック)"""

        if self._sock is None:
            return False

        try:
            readable, _, _ = select.select([self._sock], [], [], 0)

            if not readable:
                return True

            # 読み取り可能 = 相手が切断した(EOF)か、想定外のデータがある
            data = self._sock.recv(4096)

            if not data:
                return False

            logger.warning(
                "sender.py[%s]から想定外のデータを受信したため再接続します: %r",
                self.name,
                data,
            )

            return False

        except (OSError, ValueError):
            return False

    def _require_socket_locked(self) -> socket.socket:
        sock = self._sock
        if sock is None:
            raise ConnectionError(f"sender.py[{self.name}]との接続がありません")
        return sock

    # ---------------- 送受信 ----------------

    def _read_line_locked(self, timeout_ms: float) -> str:
        deadline_ms = monotonic_ms() + timeout_ms
        sock = self._require_socket_locked()

        while True:
            index = self._buffer.find(b"\n")

            if index >= 0:
                line = self._buffer[:index]
                self._buffer = self._buffer[index + 1 :]

                return line.decode("utf-8", errors="replace").rstrip("\r")

            remaining_ms = deadline_ms - monotonic_ms()

            if remaining_ms <= 0:
                raise TimeoutError(
                    f"sender.py[{self.name}]からの応答待ちがタイムアウトしました"
                )

            sock.settimeout(milliseconds_to_seconds(remaining_ms))

            try:
                chunk = sock.recv(4096)

            except socket.timeout:
                raise TimeoutError(
                    f"sender.py[{self.name}]からの応答待ちがタイムアウトしました"
                ) from None

            if not chunk:
                raise ConnectionError(f"sender.py[{self.name}]が接続を閉じました")

            self._buffer += chunk

    def request(self, command: str, timeout_ms: float) -> str:
        """
        コマンドを1行送信し、応答1行を受け取って返す。

        送信前に切断・同期ズレを検出できた場合は再接続する。
        応答待ち中のエラー/タイムアウトは、コマンドが実行済みか不明なため
        再送せず、接続を破棄して例外を送出する(次回の要求で再接続)。
        """

        data = (command + "\n").encode("utf-8")

        with self._lock:
            if not self._is_alive_locked():
                if self._sock is not None:
                    logger.warning("sender.py[%s]との接続を再確立します", self.name)

                self._connect_locked(self.connect_timeout_ms)

            try:
                try:
                    sock = self._require_socket_locked()
                    sock.settimeout(milliseconds_to_seconds(timeout_ms))
                    sock.sendall(data)

                except ConnectionError:
                    # 送信に失敗した場合のみ、1回だけ再接続して再送する
                    logger.warning(
                        "sender.py[%s]への送信に失敗しました。再接続して再送します",
                        self.name,
                    )

                    self._connect_locked(self.connect_timeout_ms)
                    sock = self._require_socket_locked()
                    sock.settimeout(milliseconds_to_seconds(timeout_ms))
                    sock.sendall(data)

                return self._read_line_locked(timeout_ms)

            except BaseException:
                # 状態が不明なので接続を破棄する(KeyboardInterrupt含む)
                self._close_locked()
                raise


