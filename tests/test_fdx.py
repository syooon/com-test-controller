import socket
import struct
import threading
import unittest

from com_test_controller.fdx import (
    FDX_SIGNATURE,
    FdxClient,
    FdxDataExchange,
    FdxProtocolError,
    build_data_exchange,
    build_data_request,
    build_start_measurement,
    build_stop_measurement,
    parse_datagram,
)


class FdxPacketTests(unittest.TestCase):
    def test_build_and_parse_data_exchange(self):
        packet = build_data_exchange(2, b"\x10\x20\xff", sequence_number=7)

        self.assertEqual(packet[:8], struct.pack("<Q", FDX_SIGNATURE))
        self.assertEqual(
            parse_datagram(packet),
            [FdxDataExchange(group_id=2, data=b"\x10\x20\xff")],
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

    def test_data_exchange_respects_maximum_udp_payload_size(self):
        max_data_size = 65507 - 16 - 8
        packet = build_data_exchange(
            1,
            b"\x00" * max_data_size,
            sequence_number=1,
        )

        self.assertEqual(len(packet), 65507)
        with self.assertRaisesRegex(ValueError, "maximum UDP payload size"):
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

    def test_request_data_returns_requested_group(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        server.settimeout(1)

        def respond_to_request():
            request, peer = server.recvfrom(65535)
            self.assertEqual(request[16:], struct.pack("<HHH", 6, 0x0006, 3))
            server.sendto(
                build_data_exchange(3, b"\x99\x88", sequence_number=2),
                peer,
            )

        thread = threading.Thread(target=respond_to_request)
        thread.start()
        client = FdxClient("127.0.0.1", server.getsockname()[1])
        try:
            self.assertEqual(client.request_data(3, 0.5), b"\x99\x88")
        finally:
            client.close()
            server.close()
            thread.join(timeout=1)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
