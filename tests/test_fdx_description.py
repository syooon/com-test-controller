import struct
import tempfile
import unittest
from pathlib import Path

from com_test_controller.fdx_description import FdxDescription, load_fdx_description


FIXTURE_DESCRIPTION = (
    Path(__file__).resolve().parent / "fixtures" / "fdx-description-test.xml"
)


class FdxDescriptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.description = load_fdx_description(FIXTURE_DESCRIPTION)

    def test_reads_group_and_field_metadata(self):
        group = self.description.get_group(101)

        self.assertEqual(group.identifier, "TestInputGroup")
        self.assertEqual(group.size, 8)
        self.assertEqual(
            [field.identifier for field in group.fields],
            ["InputCount", "InputEnabled", "InputKind", "InputToken"],
        )

    def test_encodes_and_decodes_named_scalar_fields(self):
        values = {
            "InputCount": -321,
            "InputEnabled": 1,
            "InputKind": 3,
            "InputToken": 305419896,
        }

        payload = self.description.encode_group(101, values)

        self.assertEqual(payload, bytes.fromhex("bffe010378563412"))
        self.assertEqual(self.description.decode_group(101, payload), values)

    def test_encodes_bytearrays_with_size_prefix_and_padding(self):
        values = {
            "PayloadAlpha": "a1b2",
            "PayloadBeta": "c3",
        }

        payload = self.description.encode_group(201, values)

        self.assertEqual(
            payload,
            bytes.fromhex("02000000a1b2000001000000c3000000"),
        )
        self.assertEqual(
            self.description.decode_group(201, payload),
            values,
        )

    def test_big_endian_uses_protocol_byte_order_for_values_and_array_sizes(self):
        values = {
            "PayloadAlpha": "a1b2",
            "PayloadBeta": "c3",
        }

        payload = self.description.encode_group(201, values, "big")

        self.assertEqual(
            payload,
            bytes.fromhex("00000002a1b2000000000001c3000000"),
        )
        self.assertEqual(self.description.decode_group(201, payload, "big"), values)

    def test_rejects_missing_unknown_and_out_of_range_fields(self):
        with self.assertRaisesRegex(ValueError, "requires fields"):
            self.description.encode_group(
                101,
                {
                    "InputCount": 321,
                    "InputEnabled": 1,
                    "InputKind": 3,
                },
            )

        with self.assertRaisesRegex(ValueError, "no fields"):
            self.description.encode_group(
                101,
                {
                    "InputCount": 321,
                    "InputEnabled": 1,
                    "InputKind": 3,
                    "InputToken": 305419896,
                    "other": 1,
                },
            )

        with self.assertRaisesRegex(ValueError, "out of range"):
            self.description.encode_group(
                101,
                {
                    "InputCount": 40000,
                    "InputEnabled": 1,
                    "InputKind": 3,
                    "InputToken": 305419896,
                },
            )

    def test_rejects_malformed_bytearray_and_wrong_payload_size(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.description.encode_group(
                201,
                {
                    "PayloadAlpha": "0102030405",
                    "PayloadBeta": "c3",
                },
            )

        malformed = bytearray(
            self.description.encode_group(
                201,
                {
                    "PayloadAlpha": "a1b2",
                    "PayloadBeta": "c3",
                },
            )
        )
        struct.pack_into("<I", malformed, 0, 5)
        with self.assertRaisesRegex(ValueError, "length exceeds"):
            self.description.decode_group(201, bytes(malformed))

        with self.assertRaisesRegex(ValueError, "requires exactly"):
            self.description.decode_group(102, b"\x00")

    def test_rejects_malformed_description_xml(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "empty.xml"
            path.write_text("<canoefdxdescription", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid FDX Description XML"):
                FdxDescription.from_file(path)

            path.write_text(
                '<canoefdxdescription version="1.0" />',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "no datagroups"):
                FdxDescription.from_file(path)

    def test_missing_description_file_raises_file_not_found_error(self):
        missing_path = FIXTURE_DESCRIPTION.parent / "missing-description.xml"

        with self.assertRaisesRegex(FileNotFoundError, str(missing_path)):
            FdxDescription.from_file(missing_path)


if __name__ == "__main__":
    unittest.main()
