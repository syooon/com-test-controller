import ipaddress
import socket
import struct
from dataclasses import dataclass

from com_test_controller.time_utils import milliseconds_to_seconds


FDX_SIGNATURE = 0x584446656F4E4143
_FDX_SIGNATURE_BYTES = struct.pack("<Q", FDX_SIGNATURE)
FDX_MAJOR_VERSION = 2
FDX_MINOR_VERSION = 1

COMMAND_START_MEASUREMENT = 0x0001
COMMAND_STOP_MEASUREMENT = 0x0002
COMMAND_KEY = 0x0003
COMMAND_STATUS = 0x0004
COMMAND_DATA_EXCHANGE = 0x0005
COMMAND_DATA_REQUEST = 0x0006
COMMAND_DATA_ERROR = 0x0007
COMMAND_FREE_RUNNING_REQUEST = 0x0008
COMMAND_FREE_RUNNING_CANCEL = 0x0009
COMMAND_STATUS_REQUEST = 0x000A
COMMAND_SEQUENCE_NUMBER_ERROR = 0x000B
COMMAND_FUNCTION_CALL = 0x000C
COMMAND_FUNCTION_CALL_ERROR = 0x000D
COMMAND_INCREMENT_TIME = 0x0011

MAX_UINT16_VALUE = 0xFFFF
MAX_UINT32_VALUE = 0xFFFFFFFF
MAX_UINT64_VALUE = 0xFFFFFFFFFFFFFFFF
MAX_FDX_SEQUENCE_NUMBER = 0x7FFF
MAX_UDP_PAYLOAD_SIZE = 65507
MAX_UDP_IPV6_PAYLOAD_SIZE = 65527
MAX_TCP_DATAGRAM_SIZE = 65535
MAX_UDP_RECEIVE_BUFFER_SIZE = 65535
FDX_PROTOCOL_FLAGS = 0
FDX_PROTOCOL_FLAG_BIG_ENDIAN = 0x01

_HEADER_SIZE = 16
_COMMAND_HEADER_SIZE = 4
_FIXED_COMMAND_SIZES = {
    COMMAND_START_MEASUREMENT: 4,
    COMMAND_STOP_MEASUREMENT: 4,
    COMMAND_KEY: 8,
    COMMAND_DATA_REQUEST: 6,
    COMMAND_FREE_RUNNING_REQUEST: 16,
    COMMAND_FREE_RUNNING_CANCEL: 6,
    COMMAND_STATUS_REQUEST: 4,
    COMMAND_INCREMENT_TIME: 16,
}
MAX_FDX_DATA_SIZE = (
    MAX_UDP_PAYLOAD_SIZE - _HEADER_SIZE - _COMMAND_HEADER_SIZE - 4
)


class FdxProtocolError(ValueError):
    """Raised when an FDX datagram is malformed or reports a protocol error."""


@dataclass(frozen=True)
class FdxDataExchange:
    group_id: int
    data: bytes


@dataclass(frozen=True)
class FdxDataErrorResponse:
    group_id: int
    error_code: int


@dataclass(frozen=True)
class FdxFunctionCallErrorResponse:
    function_id: int
    request_id: int
    error_code: int


@dataclass(frozen=True)
class FdxFunctionCallResponse:
    function_id: int
    request_id: int
    data: bytes


@dataclass(frozen=True)
class FdxSequenceNumberError:
    received_sequence_number: int
    expected_sequence_number: int


@dataclass(frozen=True)
class FdxStatus:
    measurement_state: int
    timestamp_ns: int

    @property
    def state_name(self):
        return {
            1: "not_running",
            2: "pre_start",
            3: "running",
            4: "stop",
        }.get(self.measurement_state, "unknown")


def _validate_byte_order(byte_order):
    if byte_order not in {"little", "big"}:
        raise ValueError("FDX byte_order must be 'little' or 'big'")
    return "<" if byte_order == "little" else ">"


def _validate_transport(transport):
    if transport not in {"udp", "tcp"}:
        raise ValueError("FDX transport must be 'udp' or 'tcp'")
    return transport


def _validate_address_family(address_family, *, allow_auto=False):
    allowed = {"ipv4", "ipv6"}
    if allow_auto:
        allowed.add("auto")
    if address_family not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"FDX address_family must be one of: {choices}")
    return address_family


def resolve_fdx_address_family(host, address_family="auto"):
    address_family = _validate_address_family(address_family, allow_auto=True)
    if address_family != "auto":
        return address_family
    try:
        return "ipv6" if ipaddress.ip_address(host).version == 6 else "ipv4"
    except ValueError:
        return "ipv4"


def _validate_uint(value, field_name, maximum):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    if not 0 <= value <= maximum:
        raise ValueError(f"{field_name} must be between 0 and {maximum}")
    return value


def _validate_group_id(group_id):
    return _validate_uint(group_id, "FDX group_id", MAX_UINT16_VALUE)


def _command(command_code, body=b"", byte_order="little"):
    endian = _validate_byte_order(byte_order)
    if not isinstance(body, bytes):
        raise ValueError("FDX command body must be bytes")
    command_size = _COMMAND_HEADER_SIZE + len(body)
    if command_size > MAX_UINT16_VALUE:
        raise ValueError("FDX command exceeds the maximum command size")
    return struct.pack(endian + "HH", command_size, command_code) + body


def build_fdx_command(command_type, *, byte_order="little", **fields):
    endian = _validate_byte_order(byte_order)
    if command_type == "data_exchange":
        group_id = _validate_group_id(fields.get("group_id"))
        data = fields.get("data")
        if not isinstance(data, bytes):
            raise ValueError("FDX data must be bytes")
        body = struct.pack(endian + "HH", group_id, len(data)) + data
        return _command(COMMAND_DATA_EXCHANGE, body, byte_order)

    if command_type == "data_request":
        group_id = _validate_group_id(fields.get("group_id"))
        return _command(
            COMMAND_DATA_REQUEST,
            struct.pack(endian + "H", group_id),
            byte_order,
        )

    if command_type == "function_call":
        function_id = _validate_uint(
            fields.get("function_id"),
            "FDX function_id",
            MAX_UINT16_VALUE,
        )
        request_id = _validate_uint(
            fields.get("request_id"),
            "FDX request_id",
            MAX_UINT16_VALUE,
        )
        data = fields.get("data")
        if not isinstance(data, bytes):
            raise ValueError("FDX function data must be bytes")
        body = struct.pack(endian + "HHH", function_id, request_id, len(data)) + data
        return _command(COMMAND_FUNCTION_CALL, body, byte_order)

    if command_type == "start_measurement":
        return _command(COMMAND_START_MEASUREMENT, byte_order=byte_order)

    if command_type == "stop_measurement":
        return _command(COMMAND_STOP_MEASUREMENT, byte_order=byte_order)

    if command_type == "key":
        key_code = _validate_uint(
            fields.get("key_code"),
            "FDX key_code",
            MAX_UINT32_VALUE,
        )
        return _command(
            COMMAND_KEY,
            struct.pack(endian + "I", key_code),
            byte_order,
        )

    if command_type == "free_running_request":
        group_id = _validate_group_id(fields.get("group_id"))
        flags = _validate_uint(fields.get("flags"), "FDX free-running flags", 0x0F)
        if flags == 0:
            raise ValueError("FDX free-running flags must select at least one mode")
        cycle_time_ns = _validate_uint(
            fields.get("cycle_time_ns"),
            "FDX cycle_time_ns",
            MAX_UINT32_VALUE,
        )
        first_duration_ns = _validate_uint(
            fields.get("first_duration_ns"),
            "FDX first_duration_ns",
            MAX_UINT32_VALUE,
        )
        if flags & 0x04 and cycle_time_ns == 0:
            raise ValueError(
                "FDX cycle_time_ns must be greater than zero for cyclic transmission"
            )
        body = struct.pack(
            endian + "HHII",
            group_id,
            flags,
            cycle_time_ns,
            first_duration_ns,
        )
        return _command(COMMAND_FREE_RUNNING_REQUEST, body, byte_order)

    if command_type == "free_running_cancel":
        group_id = _validate_group_id(fields.get("group_id"))
        return _command(
            COMMAND_FREE_RUNNING_CANCEL,
            struct.pack(endian + "H", group_id),
            byte_order,
        )

    if command_type == "status_request":
        return _command(COMMAND_STATUS_REQUEST, byte_order=byte_order)

    if command_type == "increment_time":
        timestep_ns = _validate_uint(
            fields.get("timestep_ns"),
            "FDX timestep_ns",
            MAX_UINT64_VALUE,
        )
        if timestep_ns == 0:
            raise ValueError("FDX timestep_ns must be greater than zero")
        body = b"\x00" * 4 + struct.pack(endian + "Q", timestep_ns)
        return _command(COMMAND_INCREMENT_TIME, body, byte_order)

    raise ValueError(f"Unsupported FDX command type: {command_type}")


def max_fdx_data_size(transport="udp", address_family="ipv4"):
    transport = _validate_transport(transport)
    address_family = _validate_address_family(address_family)
    if transport == "udp":
        datagram_limit = (
            MAX_UDP_IPV6_PAYLOAD_SIZE
            if address_family == "ipv6"
            else MAX_UDP_PAYLOAD_SIZE
        )
    else:
        datagram_limit = MAX_TCP_DATAGRAM_SIZE
    return datagram_limit - _HEADER_SIZE - 8


def build_datagram(
    commands,
    sequence_number=1,
    *,
    transport="udp",
    byte_order="little",
    address_family="ipv4",
):
    transport = _validate_transport(transport)
    endian = _validate_byte_order(byte_order)
    address_family = _validate_address_family(address_family)
    if not isinstance(commands, (list, tuple)) or not commands:
        raise ValueError("FDX datagram must contain at least one command")
    if len(commands) > MAX_UINT16_VALUE:
        raise ValueError("FDX datagram contains too many commands")

    for command in commands:
        if not isinstance(command, bytes) or len(command) < _COMMAND_HEADER_SIZE:
            raise ValueError("FDX command is malformed")
        command_size = struct.unpack_from(endian + "H", command)[0]
        if command_size != len(command):
            raise ValueError("FDX command size does not match its data")

    command_bytes = b"".join(commands)
    datagram_size = _HEADER_SIZE + len(command_bytes)
    if transport == "udp":
        limit = (
            MAX_UDP_IPV6_PAYLOAD_SIZE
            if address_family == "ipv6"
            else MAX_UDP_PAYLOAD_SIZE
        )
    else:
        limit = MAX_TCP_DATAGRAM_SIZE
    if datagram_size > limit:
        raise ValueError(
            f"FDX datagram exceeds the maximum {transport.upper()} datagram size "
            f"({limit} bytes)"
        )

    if transport == "udp":
        sequence_number = _validate_uint(
            sequence_number,
            "FDX sequence number",
            0x8000,
        )
        sequence_or_length = sequence_number
    else:
        sequence_or_length = datagram_size

    flags = FDX_PROTOCOL_FLAG_BIG_ENDIAN if byte_order == "big" else FDX_PROTOCOL_FLAGS
    header = _FDX_SIGNATURE_BYTES + struct.pack(
        endian + "BBHHBB",
        FDX_MAJOR_VERSION,
        FDX_MINOR_VERSION,
        len(commands),
        sequence_or_length,
        flags,
        0,
    )
    return header + command_bytes


def _build_single_command(
    command_type,
    sequence_number,
    *,
    transport="udp",
    byte_order="little",
    address_family="ipv4",
    **fields,
):
    command = build_fdx_command(command_type, byte_order=byte_order, **fields)
    return build_datagram(
        [command],
        sequence_number,
        transport=transport,
        byte_order=byte_order,
        address_family=address_family,
    )


def build_data_request(
    group_id,
    sequence_number,
    *,
    transport="udp",
    byte_order="little",
    address_family="ipv4",
):
    return _build_single_command(
        "data_request",
        sequence_number,
        transport=transport,
        byte_order=byte_order,
        address_family=address_family,
        group_id=group_id,
    )


def build_data_exchange(
    group_id,
    data,
    sequence_number,
    *,
    transport="udp",
    byte_order="little",
    address_family="ipv4",
):
    return _build_single_command(
        "data_exchange",
        sequence_number,
        transport=transport,
        byte_order=byte_order,
        address_family=address_family,
        group_id=group_id,
        data=data,
    )


def build_start_measurement(
    sequence_number,
    *,
    transport="udp",
    byte_order="little",
    address_family="ipv4",
):
    return _build_single_command(
        "start_measurement",
        sequence_number,
        transport=transport,
        byte_order=byte_order,
        address_family=address_family,
    )


def build_stop_measurement(
    sequence_number,
    *,
    transport="udp",
    byte_order="little",
    address_family="ipv4",
):
    return _build_single_command(
        "stop_measurement",
        sequence_number,
        transport=transport,
        byte_order=byte_order,
        address_family=address_family,
    )


def parse_datagram(packet, transport="udp", address_family="ipv4"):
    transport = _validate_transport(transport)
    address_family = _validate_address_family(address_family)
    if len(packet) < _HEADER_SIZE:
        raise FdxProtocolError("FDX datagram is shorter than its header")

    signature = struct.unpack_from("<Q", packet)[0]
    flags = packet[14]
    endian = ">" if flags & FDX_PROTOCOL_FLAG_BIG_ENDIAN else "<"
    major, _, command_count, sequence_or_length, flags, reserved = (
        struct.unpack_from(endian + "BBHHBB", packet, 8)
    )
    if signature != FDX_SIGNATURE:
        raise FdxProtocolError("FDX signature does not match")
    if major not in (1, FDX_MAJOR_VERSION):
        raise FdxProtocolError(f"Unsupported FDX major version: {major}")
    if flags & ~FDX_PROTOCOL_FLAG_BIG_ENDIAN:
        raise FdxProtocolError("FDX protocol flags contain reserved bits")
    if major == 1 and flags & FDX_PROTOCOL_FLAG_BIG_ENDIAN:
        raise FdxProtocolError("Big-endian data requires FDX protocol version 2")
    if reserved != 0:
        raise FdxProtocolError("FDX reserved header byte must be zero")
    if command_count == 0:
        raise FdxProtocolError("FDX datagram must contain at least one command")

    if transport == "tcp":
        if sequence_or_length != len(packet):
            raise FdxProtocolError("FDX TCP datagram length does not match")
        if len(packet) > MAX_TCP_DATAGRAM_SIZE:
            raise FdxProtocolError("FDX TCP datagram exceeds the maximum size")
    elif len(packet) > (
        MAX_UDP_IPV6_PAYLOAD_SIZE
        if address_family == "ipv6"
        else MAX_UDP_PAYLOAD_SIZE
    ):
        raise FdxProtocolError("FDX UDP datagram exceeds the maximum size")

    exchanges = []
    offset = _HEADER_SIZE
    for _ in range(command_count):
        if len(packet) - offset < _COMMAND_HEADER_SIZE:
            raise FdxProtocolError("FDX command header is truncated")

        command_size, command_code = struct.unpack_from(endian + "HH", packet, offset)
        if command_size < _COMMAND_HEADER_SIZE:
            raise FdxProtocolError("FDX command size is invalid")
        command_end = offset + command_size
        if command_end > len(packet):
            raise FdxProtocolError("FDX command exceeds the datagram size")

        body = packet[offset + _COMMAND_HEADER_SIZE : command_end]
        if command_code == COMMAND_DATA_EXCHANGE:
            if len(body) < 4:
                raise FdxProtocolError("FDX DataExchange command is truncated")
            group_id, data_size = struct.unpack_from(endian + "HH", body)
            data = body[4:]
            if len(data) != data_size or command_size != 8 + data_size:
                raise FdxProtocolError("FDX DataExchange data size does not match")
            exchanges.append(FdxDataExchange(group_id, data))
        elif command_code == COMMAND_DATA_ERROR:
            if command_size != 8:
                raise FdxProtocolError("FDX DataError command size is invalid")
            group_id, error_code = struct.unpack(endian + "HH", body)
            exchanges.append(FdxDataErrorResponse(group_id, error_code))
        elif command_code == COMMAND_FUNCTION_CALL_ERROR:
            if command_size != 10:
                raise FdxProtocolError("FDX FunctionCallError command size is invalid")
            function_id, request_id, error_code = struct.unpack(endian + "HHH", body)
            exchanges.append(
                FdxFunctionCallErrorResponse(function_id, request_id, error_code)
            )
        elif command_code == COMMAND_FUNCTION_CALL:
            if len(body) < 6:
                raise FdxProtocolError("FDX FunctionCall command is truncated")
            function_id, request_id, data_size = struct.unpack_from(
                endian + "HHH", body
            )
            data = body[6:]
            if len(data) != data_size or command_size != 10 + data_size:
                raise FdxProtocolError("FDX FunctionCall data size does not match")
            exchanges.append(FdxFunctionCallResponse(function_id, request_id, data))
        elif command_code == COMMAND_SEQUENCE_NUMBER_ERROR:
            if command_size != 8:
                raise FdxProtocolError(
                    "FDX SequenceNumberError command size is invalid"
                )
            received, expected = struct.unpack(endian + "HH", body)
            exchanges.append(FdxSequenceNumberError(received, expected))
        elif command_code in _FIXED_COMMAND_SIZES:
            if command_size != _FIXED_COMMAND_SIZES[command_code]:
                raise FdxProtocolError(
                    f"FDX command {command_code} has an invalid size"
                )
            if (
                command_code == COMMAND_INCREMENT_TIME
                and body[:4] != b"\x00\x00\x00\x00"
            ):
                raise FdxProtocolError(
                    "FDX IncrementTime reserved bytes must be zero"
                )
        elif command_code == COMMAND_STATUS:
            if command_size != 16:
                raise FdxProtocolError("FDX Status command size is invalid")
            measurement_state = body[0]
            if body[1:4] != b"\x00\x00\x00":
                raise FdxProtocolError("FDX Status reserved bytes must be zero")
            timestamp_ns = struct.unpack_from(endian + "q", body, 4)[0]
            exchanges.append(FdxStatus(measurement_state, timestamp_ns))

        offset = command_end

    if offset != len(packet):
        raise FdxProtocolError("FDX datagram contains trailing bytes")
    return exchanges


class FdxClient:
    def __init__(
        self,
        host,
        port,
        transport="udp",
        byte_order="little",
        address_family="auto",
    ):
        self._transport = _validate_transport(transport)
        _validate_byte_order(byte_order)
        address_family = _validate_address_family(address_family, allow_auto=True)
        self._byte_order = byte_order
        socket_type = socket.SOCK_STREAM if transport == "tcp" else socket.SOCK_DGRAM
        family = (
            socket.AF_INET6
            if address_family == "ipv6"
            else socket.AF_INET
            if address_family == "ipv4"
            else socket.AF_UNSPEC
        )
        addresses = socket.getaddrinfo(
            host,
            port,
            family=family,
            type=socket_type,
        )
        if address_family == "auto":
            addresses.sort(key=lambda result: result[0] != socket.AF_INET)
        connection_error = None
        for resolved_family, socket_kind, protocol, _, endpoint in addresses:
            candidate = socket.socket(resolved_family, socket_kind, protocol)
            try:
                candidate.connect(endpoint)
            except OSError as exc:
                candidate.close()
                connection_error = exc
                continue
            self._socket = candidate
            break
        else:
            if connection_error is not None:
                raise connection_error
            raise OSError(f"Could not resolve FDX endpoint: {host}:{port}")

        self._address_family = (
            "ipv6" if self._socket.family == socket.AF_INET6 else "ipv4"
        )
        self._sequence_number = 0
        self._tcp_buffer = bytearray()

    def _next_sequence_number(self):
        sequence_number = self._sequence_number
        if self._sequence_number >= MAX_FDX_SEQUENCE_NUMBER:
            self._sequence_number = 1
        else:
            self._sequence_number += 1
        return sequence_number

    def send_commands(self, commands):
        packet = build_datagram(
            commands,
            self._next_sequence_number(),
            transport=self._transport,
            byte_order=self._byte_order,
            address_family=self._address_family,
        )
        return self._send_packet(packet)

    def send_command(self, command_type, **fields):
        command = build_fdx_command(
            command_type,
            byte_order=self._byte_order,
            **fields,
        )
        return self.send_commands([command])

    def send_data_exchange(self, group_id, data):
        return self.send_command("data_exchange", group_id=group_id, data=data)

    def start_measurement(self):
        return self.send_command("start_measurement")

    def stop_measurement(self):
        return self.send_command("stop_measurement")

    def _receive_datagram(self):
        if self._transport == "udp":
            return self._socket.recv(MAX_UDP_RECEIVE_BUFFER_SIZE)

        while len(self._tcp_buffer) < _HEADER_SIZE:
            chunk = self._socket.recv(MAX_TCP_DATAGRAM_SIZE - len(self._tcp_buffer))
            if not chunk:
                raise ConnectionError("CANoe closed the FDX TCP connection")
            self._tcp_buffer.extend(chunk)

        flags = self._tcp_buffer[14]
        if flags & ~FDX_PROTOCOL_FLAG_BIG_ENDIAN:
            raise FdxProtocolError("FDX protocol flags contain reserved bits")
        endian = ">" if flags & FDX_PROTOCOL_FLAG_BIG_ENDIAN else "<"
        datagram_size = struct.unpack_from(endian + "H", self._tcp_buffer, 12)[0]
        if not _HEADER_SIZE <= datagram_size <= MAX_TCP_DATAGRAM_SIZE:
            raise FdxProtocolError("FDX TCP datagram length is invalid")
        while len(self._tcp_buffer) < datagram_size:
            chunk = self._socket.recv(datagram_size - len(self._tcp_buffer))
            if not chunk:
                raise ConnectionError("CANoe closed the FDX TCP connection")
            self._tcp_buffer.extend(chunk)

        datagram = bytes(self._tcp_buffer[:datagram_size])
        del self._tcp_buffer[:datagram_size]
        return datagram

    def _send_packet(self, packet):
        if self._transport == "tcp":
            self._socket.sendall(packet)
            return len(packet)

        sent = self._socket.send(packet)
        if sent != len(packet):
            raise OSError(f"FDX datagram sent partially: {sent}/{len(packet)} bytes")
        return sent

    def request_data(self, group_id, timeout_ms):
        self._socket.settimeout(milliseconds_to_seconds(timeout_ms))
        self.send_command("data_request", group_id=group_id)
        try:
            while True:
                response = self._receive_datagram()
                for item in parse_datagram(
                    response, self._transport, self._address_family
                ):
                    _raise_if_remote_error(item)
                    if isinstance(item, FdxDataExchange) and item.group_id == group_id:
                        return item.data
        except socket.timeout as exc:
            raise TimeoutError(
                f"FDX DataRequest timed out for group {group_id}"
            ) from exc

    def request_status(self, timeout_ms):
        self._socket.settimeout(milliseconds_to_seconds(timeout_ms))
        self.send_command("status_request")
        try:
            while True:
                response = self._receive_datagram()
                for item in parse_datagram(
                    response, self._transport, self._address_family
                ):
                    _raise_if_remote_error(item)
                    if isinstance(item, FdxStatus):
                        return item
        except socket.timeout as exc:
            raise TimeoutError("FDX StatusRequest timed out") from exc

    def receive_data(self, timeout_ms):
        self._socket.settimeout(milliseconds_to_seconds(timeout_ms))
        try:
            response = self._receive_datagram()
            exchanges = parse_datagram(
                response, self._transport, self._address_family
            )
            for item in exchanges:
                _raise_if_remote_error(item)
            return [item for item in exchanges if isinstance(item, FdxDataExchange)]
        except socket.timeout as exc:
            raise TimeoutError("FDX data receive timed out") from exc

    def call_function(
        self,
        function_id,
        request_id,
        data,
        timeout_ms,
        one_way=False,
    ):
        self._socket.settimeout(milliseconds_to_seconds(timeout_ms))
        self.send_command(
            "function_call",
            function_id=function_id,
            request_id=request_id,
            data=data,
        )
        if one_way:
            return None

        try:
            while True:
                response = self._receive_datagram()
                for item in parse_datagram(
                    response, self._transport, self._address_family
                ):
                    _raise_if_remote_error(item)
                    if (
                        isinstance(item, FdxFunctionCallResponse)
                        and item.function_id == function_id
                        and item.request_id == request_id
                    ):
                        return item.data
        except socket.timeout as exc:
            raise TimeoutError(
                f"FDX FunctionCall timed out for function {function_id}, "
                f"request {request_id}"
            ) from exc

    def close(self):
        self._socket.close()


def _data_error_description(error_code):
    return {
        1: "measurement is not running",
        2: "group ID is invalid",
        3: "data is too large",
    }.get(error_code, "unknown data error")


def _function_error_description(error_code):
    return {
        1: "measurement is not running",
        2: "function ID is invalid",
        3: "response is too large",
        4: "parameter format is invalid",
        5: "function call timed out",
        6: "measurement stopped before the response",
    }.get(error_code, "unknown function error")


def _raise_if_remote_error(item):
    if isinstance(item, FdxDataErrorResponse):
        raise FdxProtocolError(
            f"CANoe FDX DataError for group {item.group_id}: "
            f"{_data_error_description(item.error_code)} (code {item.error_code})"
        )
    if isinstance(item, FdxFunctionCallErrorResponse):
        raise FdxProtocolError(
            f"CANoe FDX FunctionCallError for function {item.function_id}, "
            f"request {item.request_id}: "
            f"{_function_error_description(item.error_code)} (code {item.error_code})"
        )
    if isinstance(item, FdxSequenceNumberError):
        raise FdxProtocolError(
            "CANoe FDX SequenceNumberError: "
            f"received={item.received_sequence_number}, "
            f"expected={item.expected_sequence_number}"
        )
