import struct
import tempfile
import unittest
from pathlib import Path

from com_test_controller.fdx_description import FdxDescription, load_fdx_description


ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DESCRIPTION = ROOT / "FDX" / "FDXDescription_Easy.xml"


class FdxDescriptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.description = load_fdx_description(SAMPLE_DESCRIPTION)

    def test_encodes_and_decodes_named_system_variable_group(self):
        values = {
            "VarEngineSpeedEntry": 1000,
            "VarEngineStateSwitch": 1,
            "SigFlashLight": 0,
            "SigHeadLight": 1,
        }

        payload = self.description.encode_group(2, values)

        self.assertEqual(payload, bytes.fromhex("e803010001000000"))
        self.assertEqual(self.description.decode_group(2, payload), values)

    def test_encodes_frame_access_bytearrays_with_size_prefix_and_padding(self):
        values = {
            "EngineStateFrame": "6109",
            "LightStateFrame": "05",
        }

        payload = self.description.encode_group(3, values)

        self.assertEqual(
            payload,
            bytes.fromhex("02000000610900000100000005000000"),
        )
        self.assertEqual(
            self.description.decode_group(3, payload),
            values,
        )

    def test_big_endian_uses_protocol_byte_order_for_values_and_array_sizes(self):
        values = {
            "EngineStateFrame": "6109",
            "LightStateFrame": "05",
        }

        payload = self.description.encode_group(3, values, "big")

        self.assertEqual(
            payload,
            bytes.fromhex("00000002610900000000000105000000"),
        )
        self.assertEqual(self.description.decode_group(3, payload, "big"), values)

    def test_rejects_missing_unknown_and_out_of_range_fields(self):
        with self.assertRaisesRegex(ValueError, "requires fields"):
            self.description.encode_group(
                2,
                {
                    "VarEngineSpeedEntry": 1000,
                    "VarEngineStateSwitch": 1,
                    "SigFlashLight": 0,
                },
            )

        with self.assertRaisesRegex(ValueError, "no fields"):
            self.description.encode_group(
                2,
                {
                    "VarEngineSpeedEntry": 1000,
                    "VarEngineStateSwitch": 1,
                    "SigFlashLight": 0,
                    "SigHeadLight": 0,
                    "other": 1,
                },
            )

        with self.assertRaisesRegex(ValueError, "out of range"):
            self.description.encode_group(
                2,
                {
                    "VarEngineSpeedEntry": 40000,
                    "VarEngineStateSwitch": 1,
                    "SigFlashLight": 0,
                    "SigHeadLight": 0,
                },
            )

    def test_rejects_malformed_bytearray_and_wrong_payload_size(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.description.encode_group(
                3,
                {
                    "EngineStateFrame": "010203",
                    "LightStateFrame": "05",
                },
            )

        malformed = bytearray(self.description.encode_group(
            3,
            {
                "EngineStateFrame": "6109",
                "LightStateFrame": "05",
            },
        ))
        struct.pack_into("<I", malformed, 0, 3)
        with self.assertRaisesRegex(ValueError, "length exceeds"):
            self.description.decode_group(3, bytes(malformed))

        with self.assertRaisesRegex(ValueError, "requires exactly"):
            self.description.decode_group(1, b"\x00")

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


if __name__ == "__main__":
    unittest.main()
