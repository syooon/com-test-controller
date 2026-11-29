import socket
import struct
from dataclasses import dataclass


FDX_SIGNATURE = 0x584446656F4E4143
FDX_MAJOR_VERSION = 1
FDX_MINOR_VERSION = 0

COMMAND_START_MEASUREMENT = 0x0001
COMMAND_STOP_MEASUREMENT = 0x0002
COMMAND_DATA_EXCHANGE = 0x0005
COMMAND_DATA_REQUEST = 0x0006
COMMAND_DATA_ERROR = 0x0007

MAX_UINT16_VALUE = 0xFFFF
MAX_FDX_SEQUENCE_NUMBER = 0x7FFF
MAX_UDP_PAYLOAD_SIZE = 65507
MAX_UDP_RECEIVE_BUFFER_SIZE = 65535
FDX_COMMAND_COUNT = 1
FDX_PROTOCOL_FLAGS = 0

_HEADER = struct.Struct("<QBBHHH")
_COMMAND_HEADER = struct.Struct("<HH")
_EMPTY_COMMANDS = {
    COMMAND_START_MEASUREMENT,
    COMMAND_STOP_MEASUREMENT,
}
_DATA_REQUEST_COMMAND = struct.Struct("<HHH")
_DATA_EXCHANGE_COMMAND = struct.Struct("<HHHH")
_DATA_EXCHANGE_BODY_HEADER = struct.Struct("<HH")
MAX_FDX_DATA_SIZE = (
    MAX_UDP_PAYLOAD_SIZE - _HEADER.size - _DATA_EXCHANGE_COMMAND.size
)


class FdxProtocolError(ValueError):
    """Raised when an FDX datagram is malformed or reports a protocol error."""


@dataclass(frozen=True)
class FdxDataExchange:
    group_id: int
    data: bytes


def _validate_group_id(group_id):
    if isinstance(group_id, bool) or not isinstance(group_id, int):
        raise ValueError("FDX group_id must be an integer")
    if not 0 <= group_id <= MAX_UINT16_VALUE:
        raise ValueError(
            f"FDX group_id must be between 0 and {MAX_UINT16_VALUE}"
        )
    return group_id


def _build_packet(command, sequence_number):
    if not 1 <= sequence_number <= MAX_FDX_SEQUENCE_NUMBER:
        raise ValueError(
            f"FDX sequence number must be between 1 and {MAX_FDX_SEQUENCE_NUMBER}"
        )
    packet_size = _HEADER.size + len(command)
    if packet_size > MAX_UDP_PAYLOAD_SIZE:
        raise ValueError(
            f"FDX datagram exceeds the maximum UDP payload size "
            f"({MAX_UDP_PAYLOAD_SIZE} bytes)"
        )
    header = _HEADER.pack(
        FDX_SIGNATURE,
        FDX_MAJOR_VERSION,
        FDX_MINOR_VERSION,
        FDX_COMMAND_COUNT,
        sequence_number,
        FDX_PROTOCOL_FLAGS,
    )
    return header + command


def build_data_request(group_id, sequence_number):
    group_id = _validate_group_id(group_id)
    command = _DATA_REQUEST_COMMAND.pack(
        _DATA_REQUEST_COMMAND.size,
        COMMAND_DATA_REQUEST,
        group_id,
    )
    return _build_packet(command, sequence_number)


def build_start_measurement(sequence_number):
    command = _COMMAND_HEADER.pack(
        _COMMAND_HEADER.size,
        COMMAND_START_MEASUREMENT,
    )
    return _build_packet(command, sequence_number)


def build_stop_measurement(sequence_number):
    command = _COMMAND_HEADER.pack(
        _COMMAND_HEADER.size,
        COMMAND_STOP_MEASUREMENT,
    )
    return _build_packet(command, sequence_number)


def build_data_exchange(group_id, data, sequence_number):
    group_id = _validate_group_id(group_id)
    if not isinstance(data, bytes):
        raise ValueError("FDX data must be bytes")
    command_size = _DATA_EXCHANGE_COMMAND.size + len(data)
    if command_size > MAX_UINT16_VALUE:
        raise ValueError("FDX data exceeds the maximum command size")
    command = _DATA_EXCHANGE_COMMAND.pack(
        command_size,
        COMMAND_DATA_EXCHANGE,
        group_id,
        len(data),
    ) + data
    return _build_packet(command, sequence_number)


def parse_datagram(packet):
    if len(packet) < _HEADER.size:
        raise FdxProtocolError("FDX datagram is shorter than its header")

    signature, major, _minor, command_count, _sequence, _protocol_flags = (
        _HEADER.unpack_from(packet)
    )
    if signature != FDX_SIGNATURE:
        raise FdxProtocolError("FDX signature does not match")
    if major != FDX_MAJOR_VERSION:
        raise FdxProtocolError(f"Unsupported FDX major version: {major}")

    exchanges = []
    offset = _HEADER.size
    for _ in range(command_count):
        if len(packet) - offset < _COMMAND_HEADER.size:
            raise FdxProtocolError("FDX command header is truncated")

        command_size, command_code = _COMMAND_HEADER.unpack_from(packet, offset)
        if command_size < _COMMAND_HEADER.size:
            raise FdxProtocolError("FDX command size is invalid")
        command_end = offset + command_size
        if command_end > len(packet):
            raise FdxProtocolError("FDX command exceeds the datagram size")

        body = packet[offset + _COMMAND_HEADER.size : command_end]
        if command_code == COMMAND_DATA_EXCHANGE:
            if len(body) < _DATA_EXCHANGE_BODY_HEADER.size:
                raise FdxProtocolError("FDX DataExchange command is truncated")
            group_id, data_size = _DATA_EXCHANGE_BODY_HEADER.unpack_from(body)
            data = body[_DATA_EXCHANGE_BODY_HEADER.size :]
            expected_command_size = _DATA_EXCHANGE_COMMAND.size + data_size
            if len(data) != data_size or command_size != expected_command_size:
                raise FdxProtocolError("FDX DataExchange data size does not match")
            exchanges.append(FdxDataExchange(group_id, data))
        elif command_code in _EMPTY_COMMANDS:
            if command_size != _COMMAND_HEADER.size:
                raise FdxProtocolError(
                    "FDX measurement command must not contain a payload"
                )
        elif command_code == COMMAND_DATA_ERROR:
            raise FdxProtocolError("CANoe returned an FDX DataError command")

        offset = command_end

    if offset != len(packet):
        raise FdxProtocolError("FDX datagram contains trailing bytes")
    return exchanges


class FdxClient:
    def __init__(self, host, port):
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._socket.connect((host, port))
        except Exception:
            self._socket.close()
            raise
        self._sequence_number = 0

    def _next_sequence_number(self):
        self._sequence_number = (
            self._sequence_number % MAX_FDX_SEQUENCE_NUMBER + 1
        )
        return self._sequence_number

    def send_data_exchange(self, group_id, data):
        packet = build_data_exchange(group_id, data, self._next_sequence_number())
        return self._send_packet(packet)

    def start_measurement(self):
        packet = build_start_measurement(self._next_sequence_number())
        return self._send_packet(packet)

    def stop_measurement(self):
        packet = build_stop_measurement(self._next_sequence_number())
        return self._send_packet(packet)

    def _send_packet(self, packet):
        sent = self._socket.send(packet)
        if sent != len(packet):
            raise OSError(f"FDX datagram sent partially: {sent}/{len(packet)} bytes")
        return sent

    def request_data(self, group_id, timeout):
        packet = build_data_request(group_id, self._next_sequence_number())
        self._socket.send(packet)
        self._socket.settimeout(timeout)
        try:
            while True:
                response = self._socket.recv(MAX_UDP_RECEIVE_BUFFER_SIZE)
                for exchange in parse_datagram(response):
                    if exchange.group_id == group_id:
                        return exchange.data
        except socket.timeout as exc:
            raise TimeoutError(f"FDX DataRequest timed out for group {group_id}") from exc

    def close(self):
        self._socket.close()
