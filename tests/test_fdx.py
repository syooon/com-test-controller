import socket
import struct
import threading
import unittest
from unittest.mock import Mock

from com_test_controller.fdx import (
    FDX_SIGNATURE,
    FdxClient,
    FdxDataErrorResponse,
    FdxDataExchange,
    FdxFunctionCallResponse,
    FdxProtocolError,
    FdxSequenceNumberError,
    FdxStatus,
    build_datagram,
    build_data_exchange,
    build_data_request,
    build_fdx_command,
    build_start_measurement,
    build_stop_measurement,
    max_fdx_data_size,
    parse_datagram,
)


class FdxPacketTests(unittest.TestCase):
    def test_request_data_converts_milliseconds_at_socket_boundary(self):
        client = FdxClient.__new__(FdxClient)
        client._socket = Mock()
        client._transport = "udp"
        client._address_family = "ipv4"
        client.send_command = Mock()
        client._receive_datagram = Mock(side_effect=socket.timeout)

        with self.assertRaises(TimeoutError):
            client.request_data(1, 250)

        client._socket.settimeout.assert_called_once_with(0.25)

    def test_build_and_parse_data_exchange(self):
        packet = build_data_exchange(2, b"\x10\x20\xff", sequence_number=7)

        self.assertEqual(packet[:8], struct.pack("<Q", FDX_SIGNATURE))
        self.assertEqual(packet[8:10], bytes((2, 1)))
        self.assertEqual(
            parse_datagram(packet),
            [FdxDataExchange(group_id=2, data=b"\x10\x20\xff")],
        )

    def test_builds_big_endian_datagram_with_multiple_commands(self):
        commands = [
            build_fdx_command(
                "data_exchange",
                byte_order="big",
                group_id=2,
                data=b"\x10\x20",
            ),
            build_fdx_command("data_request", byte_order="big", group_id=3),
        ]
        packet = build_datagram(commands, sequence_number=7, byte_order="big")

        self.assertEqual(packet[8:16], bytes((2, 1, 0, 2, 0, 7, 1, 0)))
        self.assertEqual(
            parse_datagram(packet),
            [FdxDataExchange(group_id=2, data=b"\x10\x20")],
        )

    def test_build_data_request_uses_fdx_request_command(self):
        packet = build_data_request(1, sequence_number=1)

        self.assertEqual(
            packet[16:],
            struct.pack("<HHH", 6, 0x0006, 1),
        )

    def test_measurement_commands_have_no_payload(self):
        self.assertEqual(
            build_start_measurement(sequence_number=1)[16:],
            struct.pack("<HH", 4, 0x0001),
        )
        self.assertEqual(
            build_stop_measurement(sequence_number=2)[16:],
            struct.pack("<HH", 4, 0x0002),
        )

    def test_builds_key_free_running_and_increment_time_commands(self):
        key = build_fdx_command("key", key_code=0x12345678)
        free_running = build_fdx_command(
            "free_running_request",
            group_id=12,
            flags=5,
            cycle_time_ns=1_000_000,
            first_duration_ns=250_000,
        )
        increment_time = build_fdx_command(
            "increment_time",
            timestep_ns=1_000_000,
        )

        self.assertEqual(key, struct.pack("<HHI", 8, 3, 0x12345678))
        self.assertEqual(
            free_running,
            struct.pack("<HHHHII", 16, 8, 12, 5, 1_000_000, 250_000),
        )
        self.assertEqual(
            increment_time,
            struct.pack("<HH4xQ", 16, 0x0011, 1_000_000),
        )

    def test_parses_status_and_data_error_responses(self):
        status = struct.pack("<HHB3xq", 16, 4, 3, 123456789)
        data_error = struct.pack("<HHHH", 8, 7, 12, 2)
        function_response = build_fdx_command(
            "function_call",
            function_id=1,
            request_id=17,
            data=b"\x03\x00\x00\x00",
        )
        sequence_error = struct.pack("<HHHH", 8, 0x000B, 9, 10)
        packet = build_datagram(
            [status, data_error, function_response, sequence_error],
            sequence_number=1,
        )

        self.assertEqual(
            parse_datagram(packet),
            [
                FdxStatus(measurement_state=3, timestamp_ns=123456789),
                FdxDataErrorResponse(group_id=12, error_code=2),
                FdxFunctionCallResponse(
                    function_id=1,
                    request_id=17,
                    data=b"\x03\x00\x00\x00",
                ),
                FdxSequenceNumberError(
                    received_sequence_number=9,
                    expected_sequence_number=10,
                ),
            ],
        )

    def test_udp_and_tcp_data_limits(self):
        self.assertEqual(max_fdx_data_size("udp"), 65483)
        self.assertEqual(max_fdx_data_size("tcp"), 65511)
        tcp_packet = build_data_exchange(
            1,
            b"\x00" * max_fdx_data_size("tcp"),
            sequence_number=1,
            transport="tcp",
        )
        self.assertEqual(len(tcp_packet), 65535)
        self.assertEqual(struct.unpack_from("<H", tcp_packet, 12)[0], 65535)
        with self.assertRaisesRegex(ValueError, "maximum TCP datagram size"):
            build_data_exchange(
                1,
                b"\x00" * (max_fdx_data_size("tcp") + 1),
                sequence_number=1,
                transport="tcp",
            )

    def test_ipv6_udp_supports_larger_datagrams_and_loopback_requests(self):
        self.assertEqual(max_fdx_data_size("udp", "ipv6"), 65503)
        packet = build_data_exchange(
            1,
            b"\x00" * max_fdx_data_size("udp", "ipv6"),
            sequence_number=1,
            address_family="ipv6",
        )
        self.assertEqual(len(packet), 65527)
        self.assertEqual(len(parse_datagram(packet, address_family="ipv6")[0].data), 65503)

        server = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        try:
            server.bind(("::1", 0))
        except OSError as exc:
            server.close()
            self.skipTest(f"IPv6 loopback is unavailable: {exc}")
        server.settimeout(1)

        def respond_to_ipv6_request():
            request, peer = server.recvfrom(65535)
            self.assertEqual(struct.unpack_from("<H", request, 12)[0], 0)
            server.sendto(
                build_data_exchange(
                    4,
                    b"\x12\x34",
                    sequence_number=1,
                    address_family="ipv6",
                ),
                peer,
            )

        thread = threading.Thread(target=respond_to_ipv6_request)
        thread.start()
        client = FdxClient(
            "::1",
            server.getsockname()[1],
            address_family="ipv6",
        )
        try:
            self.assertEqual(client.request_data(4, 500), b"\x12\x34")
        finally:
            client.close()
            server.close()
            thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_data_exchange_respects_maximum_udp_payload_size(self):
        max_data_size = 65507 - 16 - 8
        packet = build_data_exchange(
            1,
            b"\x00" * max_data_size,
            sequence_number=1,
        )

        self.assertEqual(len(packet), 65507)
        with self.assertRaisesRegex(ValueError, "maximum UDP datagram size"):
            build_data_exchange(
                1,
                b"\x00" * (max_data_size + 1),
                sequence_number=1,
            )

    def test_rejects_datagram_with_invalid_signature(self):
        packet = bytearray(build_data_request(1, sequence_number=1))
        packet[0] ^= 0xFF

        with self.assertRaises(FdxProtocolError):
            parse_datagram(bytes(packet))

    def test_rejects_empty_datagrams_and_malformed_known_commands(self):
        empty = bytearray(build_data_request(1, sequence_number=1))
        struct.pack_into("<H", empty, 10, 0)
        with self.assertRaisesRegex(FdxProtocolError, "at least one command"):
            parse_datagram(bytes(empty))

        malformed = build_datagram(
            [struct.pack("<HHB", 5, 0x0001, 0)],
            sequence_number=1,
        )
        with self.assertRaisesRegex(FdxProtocolError, "invalid size"):
            parse_datagram(malformed)

    def test_request_data_returns_requested_group(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        server.settimeout(1)

        def respond_to_request():
            request, peer = server.recvfrom(65535)
            self.assertEqual(struct.unpack_from("<H", request, 12)[0], 0)
            self.assertEqual(request[16:], struct.pack("<HHH", 6, 0x0006, 3))
            server.sendto(
                build_data_exchange(3, b"\x99\x88", sequence_number=2),
                peer,
            )

        thread = threading.Thread(target=respond_to_request)
        thread.start()
        client = FdxClient("127.0.0.1", server.getsockname()[1])
        try:
            self.assertEqual(client.request_data(3, 500), b"\x99\x88")
        finally:
            client.close()
            server.close()
            thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_tcp_request_data_uses_datagram_length_framing(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(1)
        server_error = []

        def respond_to_request():
            try:
                connection, _peer = server.accept()
                with connection:
                    connection.settimeout(1)
                    header = bytearray()
                    while len(header) < 16:
                        header.extend(connection.recv(16 - len(header)))
                    datagram_size = struct.unpack_from(">H", header, 12)[0]
                    request = bytearray(header)
                    while len(request) < datagram_size:
                        request.extend(connection.recv(datagram_size - len(request)))
                    self.assertEqual(len(request), datagram_size)
                    self.assertEqual(header[14], 1)
                    self.assertEqual(
                        struct.unpack_from(">HHH", request, 16),
                        (6, 6, 3),
                    )
                    connection.sendall(
                        build_data_exchange(
                            3,
                            b"\x99\x88",
                            sequence_number=1,
                            transport="tcp",
                            byte_order="big",
                        )
                    )
            except Exception as exc:
                server_error.append(exc)
            finally:
                server.close()

        thread = threading.Thread(target=respond_to_request)
        thread.start()
        client = FdxClient(
            "127.0.0.1",
            server.getsockname()[1],
            transport="tcp",
            byte_order="big",
        )
        try:
            self.assertEqual(client.request_data(3, 500), b"\x99\x88")
        finally:
            client.close()
            thread.join(timeout=1)
        self.assertFalse(thread.is_alive())
        self.assertFalse(server_error)

    def test_function_call_matches_response_by_request_id(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        server.settimeout(1)

        def respond_to_call():
            request, peer = server.recvfrom(65535)
            self.assertEqual(struct.unpack_from("<HHHHH", request, 16), (18, 12, 1, 17, 8))
            server.sendto(
                build_datagram(
                    [
                        build_fdx_command(
                            "function_call",
                            function_id=1,
                            request_id=17,
                            data=b"\x03\x00\x00\x00",
                        )
                    ],
                    sequence_number=2,
                ),
                peer,
            )

        thread = threading.Thread(target=respond_to_call)
        thread.start()
        client = FdxClient("127.0.0.1", server.getsockname()[1])
        try:
            response = client.call_function(
                function_id=1,
                request_id=17,
                data=b"\x01\x00\x00\x00\x02\x00\x00\x00",
                timeout_ms=500,
            )
        finally:
            client.close()
            server.close()
            thread.join(timeout=1)
        self.assertEqual(response, b"\x03\x00\x00\x00")
        self.assertFalse(thread.is_alive())

    def test_request_data_surfaces_canoe_data_error(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        server.settimeout(1)

        def respond_with_error():
            _request, peer = server.recvfrom(65535)
            error = struct.pack("<HHHH", 8, 0x0007, 3, 2)
            server.sendto(build_datagram([error], sequence_number=2), peer)

        thread = threading.Thread(target=respond_with_error)
        thread.start()
        client = FdxClient("127.0.0.1", server.getsockname()[1])
        try:
            with self.assertRaisesRegex(FdxProtocolError, "group ID is invalid"):
                client.request_data(3, 500)
        finally:
            client.close()
            server.close()
            thread.join(timeout=1)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
