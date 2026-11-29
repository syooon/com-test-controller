import json
import logging
import socketserver
import time


logger = logging.getLogger("control")


# ============================================================
# receiver.pyからのTCP通知
# ============================================================


class ReceiverHandler(socketserver.StreamRequestHandler):
    def handle(self):
        """
        receiver.pyから届くJSONを1行ずつ処理する。

        受信形式:
            {"name": "receiver1", "hex": "313233"}
        """

        for raw_line in self.rfile:
            if not raw_line:
                continue

            try:
                message = json.loads(raw_line.decode("utf-8"))

                if not isinstance(message, dict):
                    raise ValueError("JSONルートがオブジェクトではありません")

                receiver_name = message.get("name", "default")
                if not isinstance(receiver_name, str) or not receiver_name:
                    raise ValueError("nameフィールドが空でない文字列ではありません")

                if not isinstance(self.server, ReceiverTCPServer):
                    raise TypeError("ReceiverHandler requires ReceiverTCPServer")

                target_queue = self.server.received_queues.get(receiver_name)
                if target_queue is None:
                    raise ValueError(f"未登録のreceiver名です: {receiver_name}")

                hex_data = message.get("hex")

                if not isinstance(hex_data, str):
                    raise ValueError("hexフィールドが文字列ではありません")

                data = bytes.fromhex(hex_data)

                # receiver.pyからのデータを文字列化
                text = data.decode(
                    "utf-8",
                    errors="replace",
                ).rstrip("\r\n")

                # 受信時刻とセットで該当receiverのキューへ格納
                target_queue.put((time.time(), text))

                logger.info(
                    "RECEIVED [%s]: %r",
                    receiver_name,
                    text,
                )

            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                logger.exception("receiver.pyからの通知を解析できません")


class ReceiverTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, received_queues):
        self.received_queues = received_queues
        super().__init__(server_address, RequestHandlerClass)


