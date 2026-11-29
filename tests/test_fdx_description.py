import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_encode_group_normalizes_values_once(self):
        values = {
            "InputCount": 1,
            "InputEnabled": 1,
            "InputKind": 3,
            "InputToken": 4,
        }
        normalize_values = self.description.normalize_values

        with patch.object(
            self.description,
            "normalize_values",
            wraps=normalize_values,
        ) as normalize:
            self.description.encode_group(101, values)

        normalize.assert_called_once_with(101, values, require_all=True)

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

    def test_normalizes_numeric_boundaries_without_mutating_input(self):
        values = {
            "Signed8": -128,
            "Unsigned16": 65535,
            "Signed32": -(2**31),
            "Signed64": -(2**63),
            "SingleValue": 0.1,
            "DoubleValue": 2,
            "Unsigned64": 2**64 - 1,
        }
        original_values = values.copy()

        normalized = self.description.normalize_values(301, values, require_all=True)

        self.assertEqual(values, original_values)
        self.assertEqual(
            normalized,
            {
                **values,
                "SingleValue": 0.10000000149011612,
                "DoubleValue": 2.0,
            },
        )
        self.assertEqual(
            self.description.encode_group(301, values),
            bytes.fromhex(
                "80ffff000000800000000000000080cdcccc3d"
                "0000000000000040ffffffffffffffff"
            ),
        )
        self.assertEqual(
            self.description.encode_group(301, values, "big"),
            bytes.fromhex(
                "80ffff8000000080000000000000003dcccccd"
                "4000000000000000ffffffffffffffff"
            ),
        )

    def test_normalization_is_idempotent_for_canonical_values(self):
        values = {"PayloadAlpha": bytes.fromhex("A1B2")}
        original_values = values.copy()

        normalized = self.description.normalize_values(201, values)

        self.assertEqual(values, original_values)
        self.assertEqual(normalized, {"PayloadAlpha": "a1b2"})
        self.assertEqual(self.description.normalize_values(201, normalized), normalized)

    def test_rejects_invalid_numeric_types_and_ranges_during_normalization(self):
        invalid_values = (
            (301, {"Signed8": -129}, "out of range"),
            (301, {"Unsigned16": 65536}, "out of range"),
            (301, {"Unsigned64": 2**64}, "out of range"),
            (301, {"Signed8": True}, "must be an integer"),
            (301, {"SingleValue": True}, "must be a number"),
            (301, {"SingleValue": 3.5e38}, "out of range"),
            (301, {"DoubleValue": float("inf")}, "must be finite"),
            (301, {"DoubleValue": float("nan")}, "must be finite"),
        )

        for group_id, values, message in invalid_values:
            with self.subTest(values=values):
                with self.assertRaisesRegex(ValueError, message):
                    self.description.normalize_values(group_id, values)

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
