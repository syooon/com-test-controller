import logging

from com_test_controller.fdx import FdxClient, build_fdx_command
from com_test_controller.fdx_description import (
    load_endpoint_description as _fdx_description,
)
from com_test_controller.logging_utils import clear_logger_handlers, make_file_handler
from com_test_controller.time_utils import milliseconds_to_seconds, monotonic_ms

logger = logging.getLogger("control")
_monotonic_ms = monotonic_ms


class FdxScenarioRunner:
    """Execute FDX scenario steps and manage FDX client/log resources."""

    def __init__(self, config, stop_event):
        self.config = config
        self.stop_event = stop_event
        self.fdx_clients = {}
        self.fdx_data_loggers = {}

    def _fdx_client(self, endpoint_type, name):
        key = (endpoint_type, name)
        if key not in self.fdx_clients:
            config = getattr(self.config, f"{endpoint_type}s")[name]
            self.fdx_clients[key] = FdxClient(
                config["fdx_host"],
                config["fdx_port"],
                transport=config.get("fdx_transport", "udp"),
                byte_order=config.get("fdx_byte_order", "little"),
                address_family=config.get("fdx_address_family", "auto"),
            )
        return self.fdx_clients[key]

    def setup_fdx_data_loggers(self):
        for endpoint_type, endpoints in (
            ("sender", self.config.senders),
            ("receiver", self.config.receivers),
        ):
            for name, config in endpoints.items():
                if config.get("transport", "serial") != "fdx":
                    continue
                data_logger = logging.getLogger(f"fdx.data.{endpoint_type}.{name}")
                clear_logger_handlers(data_logger)
                data_logger.setLevel(logging.INFO)
                data_logger.propagate = False
                data_logger.addHandler(
                    make_file_handler(
                        config["log_file"],
                        "[%(asctime)s.%(msecs)03d] %(message)s",
                    )
                )
                self.fdx_data_loggers[(endpoint_type, name)] = data_logger

    def close_fdx_resources(self):
        for client in self.fdx_clients.values():
            client.close()
        self.fdx_clients.clear()
        for data_logger in self.fdx_data_loggers.values():
            clear_logger_handlers(data_logger)
            data_logger.propagate = True
        self.fdx_data_loggers.clear()

    def send_fdx_data(self, sender_name, group_id, data):
        client = self._fdx_client("sender", sender_name)
        packet_bytes = client.send_data_exchange(group_id, data)
        self.fdx_data_loggers[("sender", sender_name)].info("%s", data.hex())
        logger.info(
            "FDX SEND [%s] group_id=%d data=%s datagram_bytes=%d",
            sender_name,
            group_id,
            data.hex(),
            packet_bytes,
        )
        return packet_bytes

    def execute_send_fdx(self, step):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        data = bytes.fromhex(step["data_hex"])
        self.send_fdx_data(sender_name, step["group_id"], data)

    def execute_send_fdx_fields(self, step):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        endpoint_config = self.config.senders[sender_name]
        description = _fdx_description(endpoint_config, "send_fdx_fields")
        data = description.encode_normalized_group(
            step["group_id"],
            step["_normalized_fdx_values"],
            endpoint_config.get("fdx_byte_order", "little"),
        )
        self._fdx_client("sender", sender_name).send_data_exchange(
            step["group_id"],
            data,
        )
        self.fdx_data_loggers[("sender", sender_name)].info("%s", data.hex())
        logger.info(
            "FDX SEND FIELDS [%s] group_id=%d values=%s data=%s",
            sender_name,
            step["group_id"],
            step["values"],
            data.hex(),
        )

    def execute_send_fdx_commands(self, step):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        client = self._fdx_client("sender", sender_name)
        endpoint_config = self.config.senders[sender_name]
        encoded_commands = []
        command_summaries = []
        for command in step["commands"]:
            command_type = command["type"]
            fields = {
                key: value
                for key, value in command.items()
                if key not in {"type", "data_hex"}
            }
            if "data_hex" in command:
                fields["data"] = bytes.fromhex(command["data_hex"])
            encoded_commands.append(
                build_fdx_command(
                    command_type,
                    byte_order=endpoint_config.get("fdx_byte_order", "little"),
                    **fields,
                )
            )
            command_summaries.append(command_type)
            if command_type == "data_exchange":
                self.fdx_data_loggers[("sender", sender_name)].info(
                    "%s", fields["data"].hex()
                )

        packet_bytes = client.send_commands(encoded_commands)
        logger.info(
            "FDX SEND [%s] commands=%s datagram_bytes=%d",
            sender_name,
            command_summaries,
            packet_bytes,
        )

    def execute_call_fdx_function(self, step, default_timeout_ms):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        data = bytes.fromhex(step.get("data_hex", ""))
        one_way = step.get("one_way", False)
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        response = self._fdx_client("sender", sender_name).call_function(
            step["function_id"],
            step["request_id"],
            data,
            timeout_ms,
            one_way=one_way,
        )
        self.fdx_data_loggers[("sender", sender_name)].info(
            "function_id=%d request_id=%d request=%s response=%s",
            step["function_id"],
            step["request_id"],
            data.hex(),
            "one-way" if response is None else response.hex(),
        )
        if response is not None and "expected_data_hex" in step:
            expected = bytes.fromhex(step["expected_data_hex"])
            if response != expected:
                raise RuntimeError(
                    f"FDX FunctionCall response mismatch for function "
                    f"{step['function_id']} request {step['request_id']}: "
                    f"expected={expected.hex()} actual={response.hex()}"
                )
        logger.info(
            "FDX FUNCTION_CALL [%s] function_id=%d request_id=%d response=%s",
            sender_name,
            step["function_id"],
            step["request_id"],
            "one-way" if response is None else response.hex(),
        )
        return response

    def execute_fdx_measurement(self, step, action):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )

        client = self._fdx_client("sender", sender_name)
        if action == "start":
            packet_bytes = client.start_measurement()
        elif action == "stop":
            packet_bytes = client.stop_measurement()
        else:
            raise ValueError(f"未対応のFDX計測操作です: {action}")
        logger.info(
            "FDX %s_MEASUREMENT [%s] datagram_bytes=%d",
            action.upper(),
            sender_name,
            packet_bytes,
        )

    def execute_request_fdx_status(self, step, default_timeout_ms):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        status = self._fdx_client("sender", sender_name).request_status(timeout_ms)
        logger.info(
            "FDX STATUS [%s] state=%s timestamp_ns=%d",
            sender_name,
            status.state_name,
            status.timestamp_ns,
        )
        return status

    def execute_wait_for_fdx(self, step, default_timeout_ms):
        receiver_name = step.get("receiver")
        if receiver_name is None:
            receiver_name = next(
                name
                for name, config in self.config.receivers.items()
                if config.get("transport") == "fdx"
            )

        group_id = step["group_id"]
        expected = bytes.fromhex(step["data_hex"])
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        on_timeout = step.get("on_timeout", "stop")
        deadline_ms = _monotonic_ms() + timeout_ms
        client = self._fdx_client("receiver", receiver_name)
        data_logger = self.fdx_data_loggers[("receiver", receiver_name)]

        logger.info(
            "[WAIT_FOR_FDX] receiver=%s group_id=%d expected=%s timeout=%.3f ms",
            receiver_name,
            group_id,
            expected.hex(),
            timeout_ms,
        )

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break

            try:
                data = client.request_data(group_id, min(remaining_ms, 500))
            except TimeoutError:
                continue

            data_logger.info("%s", data.hex())
            if data == expected:
                logger.info(
                    "[WAIT_FOR_FDX] [%s] matched group_id=%d data=%s",
                    receiver_name,
                    group_id,
                    data.hex(),
                )
                return True

            logger.info(
                "[WAIT_FOR_FDX] [%s] received group_id=%d data=%s",
                receiver_name,
                group_id,
                data.hex(),
            )
            remaining_ms = max(0, deadline_ms - _monotonic_ms())
            if self.stop_event.wait(
                milliseconds_to_seconds(min(50, remaining_ms))
            ):
                raise InterruptedError("シナリオが中断されました")

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_FDX] timeout: receiver=%s group_id=%d expected=%s",
            receiver_name,
            group_id,
            expected.hex(),
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"FDX受信待ちがタイムアウトしました [{receiver_name}] "
            f"group_id={group_id} data={expected.hex()}"
        )

    def execute_wait_for_fdx_fields(self, step, default_timeout_ms):
        receiver_name = step.get("receiver")
        if receiver_name is None:
            receiver_name = next(
                name
                for name, config in self.config.receivers.items()
                if config.get("transport") == "fdx"
            )
        endpoint_config = self.config.receivers[receiver_name]
        description = _fdx_description(endpoint_config, "wait_for_fdx_fields")
        group_id = step["group_id"]
        expected = step["_normalized_fdx_values"]
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        on_timeout = step.get("on_timeout", "stop")
        deadline_ms = _monotonic_ms() + timeout_ms
        client = self._fdx_client("receiver", receiver_name)
        data_logger = self.fdx_data_loggers[("receiver", receiver_name)]

        logger.info(
            "[WAIT_FOR_FDX_FIELDS] receiver=%s group_id=%d expected=%s timeout=%.3f ms",
            receiver_name,
            group_id,
            expected,
            timeout_ms,
        )

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break

            try:
                data = client.request_data(group_id, min(remaining_ms, 500))
            except TimeoutError:
                continue

            actual = description.decode_group(
                group_id,
                data,
                endpoint_config.get("fdx_byte_order", "little"),
            )
            data_logger.info("%s fields=%s", data.hex(), actual)
            logger.info(
                "[WAIT_FOR_FDX_FIELDS] [%s] received group_id=%d values=%s",
                receiver_name,
                group_id,
                actual,
            )
            if all(actual[field_id] == value for field_id, value in expected.items()):
                logger.info(
                    "[WAIT_FOR_FDX_FIELDS] [%s] matched group_id=%d",
                    receiver_name,
                    group_id,
                )
                return True

            remaining_ms = max(0, deadline_ms - _monotonic_ms())
            if self.stop_event.wait(
                milliseconds_to_seconds(min(50, remaining_ms))
            ):
                raise InterruptedError("シナリオが中断されました")

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_FDX_FIELDS] timeout: receiver=%s group_id=%d expected=%s",
            receiver_name,
            group_id,
            expected,
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"FDXフィールド待ちがタイムアウトしました [{receiver_name}] "
            f"group_id={group_id} expected={expected}"
        )

    def execute_wait_for_fdx_stream(self, step, default_timeout_ms):
        sender_name = step.get("sender")
        if sender_name is None:
            sender_name = next(
                name
                for name, config in self.config.senders.items()
                if config.get("transport") == "fdx"
            )
        group_id = step["group_id"]
        expected = bytes.fromhex(step["data_hex"])
        timeout_ms = step.get("timeout_ms", default_timeout_ms)
        deadline_ms = _monotonic_ms() + timeout_ms
        on_timeout = step.get("on_timeout", "stop")
        client = self._fdx_client("sender", sender_name)
        data_logger = self.fdx_data_loggers[("sender", sender_name)]

        logger.info(
            "[WAIT_FOR_FDX_STREAM] sender=%s group_id=%d expected=%s timeout=%.3f ms",
            sender_name,
            group_id,
            expected.hex(),
            timeout_ms,
        )

        while not self.stop_event.is_set():
            remaining_ms = deadline_ms - _monotonic_ms()
            if remaining_ms <= 0:
                break
            try:
                exchanges = client.receive_data(min(remaining_ms, 200))
            except TimeoutError:
                continue

            for exchange in exchanges:
                data_logger.info("%s", exchange.data.hex())
                if exchange.group_id == group_id and exchange.data == expected:
                    logger.info(
                        "[WAIT_FOR_FDX_STREAM] [%s] matched group_id=%d data=%s",
                        sender_name,
                        group_id,
                        exchange.data.hex(),
                    )
                    return True
                logger.info(
                    "[WAIT_FOR_FDX_STREAM] [%s] received group_id=%d data=%s",
                    sender_name,
                    exchange.group_id,
                    exchange.data.hex(),
                )

        if self.stop_event.is_set():
            raise InterruptedError("シナリオが中断されました")

        logger.error(
            "[WAIT_FOR_FDX_STREAM] timeout: sender=%s group_id=%d expected=%s",
            sender_name,
            group_id,
            expected.hex(),
        )
        if on_timeout == "continue":
            return False
        raise TimeoutError(
            f"FDX FreeRunningデータ待ちがタイムアウトしました [{sender_name}] "
            f"group_id={group_id} data={expected.hex()}"
        )

