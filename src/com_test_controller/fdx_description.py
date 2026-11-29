import math
import struct
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


_FIXED_FIELD_FORMATS = {
    "int8": ("b", 1),
    "uint8": ("B", 1),
    "int16": ("h", 2),
    "uint16": ("H", 2),
    "int32": ("i", 4),
    "uint32": ("I", 4),
    "int64": ("q", 8),
    "uint64": ("Q", 8),
    "float32": ("f", 4),
    "float64": ("d", 8),
}
@dataclass(frozen=True)
class FdxField:
    identifier: str
    field_type: str
    offset: int
    size: int


@dataclass(frozen=True)
class FdxDataGroup:
    group_id: int
    identifier: str
    size: int
    fields: tuple[FdxField, ...]


class FdxDescription:
    def __init__(self, groups):
        self.groups = groups

    @classmethod
    def from_file(cls, path):
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as exc:
            raise ValueError(f"Invalid FDX Description XML: {exc}") from exc

        if _local_name(root.tag) != "canoefdxdescription":
            raise ValueError("FDX Description root element must be canoefdxdescription")

        groups = {}
        for element in _children(root, "datagroup"):
            group_id = _parse_xml_uint(element.get("groupID"), "groupID", 0xFFFF)
            size = _parse_xml_uint(element.get("size"), "datagroup size", 0xFFFF)
            if size == 0:
                raise ValueError(f"FDX datagroup {group_id} size must be positive")
            identifier = _child_text(element, "identifier")
            fields = []
            seen_identifiers = set()
            occupied_ranges = []

            for item in _children(element, "item"):
                field_id = _child_text(item, "identifier")
                if field_id in seen_identifiers:
                    raise ValueError(
                        f"FDX datagroup {group_id} has duplicate item {field_id!r}"
                    )
                seen_identifiers.add(field_id)
                field_type = item.get("type")
                if field_type not in _FIXED_FIELD_FORMATS and field_type != "bytearray":
                    raise ValueError(
                        f"FDX datagroup {group_id} item {field_id!r} has "
                        f"unsupported type {field_type!r}"
                    )
                field_size = _parse_xml_uint(
                    item.get("size"),
                    f"size for {field_id}",
                    0xFFFF,
                )
                offset = _parse_xml_uint(
                    item.get("offset"),
                    f"offset for {field_id}",
                    0xFFFF,
                )
                if field_size == 0:
                    raise ValueError(
                        f"FDX datagroup {group_id} item {field_id!r} size must be positive"
                    )
                if offset + field_size > size:
                    raise ValueError(
                        f"FDX datagroup {group_id} item {field_id!r} exceeds group size"
                    )
                if field_type == "bytearray":
                    if field_size < 4:
                        raise ValueError(
                            f"FDX bytearray item {field_id!r} must include a 4-byte length"
                        )
                elif _FIXED_FIELD_FORMATS[field_type][1] != field_size:
                    raise ValueError(
                        f"FDX datagroup {group_id} item {field_id!r} size does not "
                        f"match type {field_type}"
                    )
                occupied_ranges.append((offset, offset + field_size, field_id))
                fields.append(FdxField(field_id, field_type, offset, field_size))

            occupied_ranges.sort()
            for previous, current in zip(occupied_ranges, occupied_ranges[1:]):
                if current[0] < previous[1]:
                    raise ValueError(
                        f"FDX datagroup {group_id} items {previous[2]!r} and "
                        f"{current[2]!r} overlap"
                    )
            if group_id in groups:
                raise ValueError(f"FDX Description has duplicate groupID {group_id}")
            groups[group_id] = FdxDataGroup(group_id, identifier, size, tuple(fields))

        if not groups:
            raise ValueError("FDX Description contains no datagroups")
        return cls(groups)

    def get_group(self, group_id):
        try:
            return self.groups[group_id]
        except KeyError as exc:
            raise ValueError(f"FDX Description has no datagroup {group_id}") from exc

    def normalize_values(
        self,
        group_id: int,
        values: Mapping[str, object] | None,
        *,
        require_all: bool = False,
    ) -> dict[str, int | float | str]:
        """Validate and normalize values according to the group's field types."""
        group = self.get_group(group_id)
        if not isinstance(values, dict) or not values:
            raise ValueError("FDX field values must be a non-empty object")

        fields_by_id = {field.identifier: field for field in group.fields}
        unknown = set(values) - fields_by_id.keys()
        if unknown:
            raise ValueError(
                f"FDX datagroup {group_id} has no fields: {sorted(unknown)}"
            )
        missing = fields_by_id.keys() - values.keys()
        if require_all and missing:
            raise ValueError(
                f"FDX datagroup {group_id} requires fields: {sorted(missing)}"
            )

        normalized = {}
        for field_id, value in values.items():
            field = fields_by_id[field_id]
            normalized[field_id] = _normalize_field_value(field, value)
        return normalized

    def encode_group(
        self,
        group_id: int,
        values: Mapping[str, object] | None,
        byte_order: str = "little",
    ) -> bytes:
        """Normalize values and encode them into a datagroup payload."""
        normalized = self.normalize_values(group_id, values, require_all=True)
        return self.encode_normalized_group(group_id, normalized, byte_order)

    def encode_normalized_group(
        self,
        group_id: int,
        values: dict[str, int | float | str],
        byte_order: str = "little",
    ) -> bytes:
        """Encode values already returned by normalize_values."""
        endian = _validate_byte_order(byte_order)
        group = self.get_group(group_id)
        fields_by_id = {field.identifier: field for field in group.fields}
        if not isinstance(values, dict) or values.keys() != fields_by_id.keys():
            raise ValueError(
                f"FDX datagroup {group_id} requires normalized values for all fields"
            )
        payload = bytearray(group.size)
        for field in group.fields:
            encoded = _encode_normalized_field(
                field,
                values[field.identifier],
                endian,
            )
            payload[field.offset : field.offset + field.size] = encoded
        return bytes(payload)

    def decode_group(self, group_id, data, byte_order="little"):
        endian = _validate_byte_order(byte_order)
        group = self.get_group(group_id)
        if not isinstance(data, bytes) or len(data) != group.size:
            actual_size = len(data) if isinstance(data, bytes) else "non-bytes"
            raise ValueError(
                f"FDX datagroup {group_id} requires exactly {group.size} bytes, "
                f"received {actual_size}"
            )

        values = {}
        for field in group.fields:
            raw = data[field.offset : field.offset + field.size]
            if field.field_type == "bytearray":
                (array_size,) = struct.unpack(endian + "I", raw[:4])
                if array_size > field.size - 4:
                    raise ValueError(
                        f"FDX bytearray item {field.identifier!r} length exceeds its field"
                    )
                values[field.identifier] = raw[4 : 4 + array_size].hex()
            else:
                field_format = _FIXED_FIELD_FORMATS[field.field_type][0]
                values[field.identifier] = struct.unpack(endian + field_format, raw)[0]
        return values


def _normalize_field_value(field: FdxField, value: object) -> int | float | str:
    if field.field_type == "bytearray":
        if isinstance(value, str):
            try:
                data = bytes.fromhex(value)
            except ValueError as exc:
                raise ValueError(
                    f"FDX bytearray field {field.identifier!r} must be hexadecimal"
                ) from exc
        elif isinstance(value, bytes):
            data = value
        else:
            raise ValueError(
                f"FDX bytearray field {field.identifier!r} must be bytes or hex text"
            )
        if len(data) > field.size - 4:
            raise ValueError(
                f"FDX bytearray field {field.identifier!r} exceeds "
                f"{field.size - 4} data bytes"
            )
        return data.hex()

    if field.field_type.startswith("float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"FDX field {field.identifier!r} must be a number")
        try:
            normalized_value = float(value)
        except OverflowError as exc:
            raise ValueError(
                f"FDX field {field.identifier!r} value is out of range for "
                f"{field.field_type}"
            ) from exc
        if not math.isfinite(normalized_value):
            raise ValueError(f"FDX field {field.identifier!r} must be finite")
        if field.field_type == "float32":
            try:
                normalized_value = struct.unpack(
                    "<f",
                    struct.pack("<f", normalized_value),
                )[0]
            except (OverflowError, struct.error) as exc:
                raise ValueError(
                    f"FDX field {field.identifier!r} value is out of range for "
                    f"{field.field_type}"
                ) from exc
        return normalized_value

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"FDX field {field.identifier!r} must be an integer")
    bit_count = field.size * 8
    if field.field_type.startswith("uint"):
        minimum, maximum = 0, 2**bit_count - 1
    else:
        minimum, maximum = -(2 ** (bit_count - 1)), 2 ** (bit_count - 1) - 1
    if not minimum <= value <= maximum:
        raise ValueError(
            f"FDX field {field.identifier!r} value is out of range for "
            f"{field.field_type}"
        )
    return value


def _encode_normalized_field(
    field: FdxField,
    value: int | float | str,
    endian: str,
) -> bytes:
    if field.field_type == "bytearray":
        if not isinstance(value, str):
            raise ValueError(
                f"Normalized FDX bytearray field {field.identifier!r} must be hex text"
            )
        data = bytes.fromhex(value)
        return struct.pack(endian + "I", len(data)) + data + bytes(
            field.size - 4 - len(data)
        )

    field_format = _FIXED_FIELD_FORMATS[field.field_type][0]
    try:
        return struct.pack(endian + field_format, value)
    except (OverflowError, struct.error) as exc:
        raise ValueError(
            f"FDX field {field.identifier!r} value is out of range for {field.field_type}"
        ) from exc


def _parse_xml_uint(raw_value, field_name, maximum):
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"FDX Description {field_name} must be an integer") from exc
    if not 0 <= value <= maximum:
        raise ValueError(
            f"FDX Description {field_name} must be between 0 and {maximum}"
        )
    return value


def _child_text(element, name):
    for child in element:
        if _local_name(child.tag) == name and child.text and child.text.strip():
            return child.text.strip()
    raise ValueError(f"FDX Description element {name!r} is required")


def _children(element, name):
    return [child for child in element if _local_name(child.tag) == name]


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _validate_byte_order(byte_order):
    if byte_order not in {"little", "big"}:
        raise ValueError("FDX byte_order must be 'little' or 'big'")
    return "<" if byte_order == "little" else ">"


@lru_cache(maxsize=32)
def _load_cached(path):
    return FdxDescription.from_file(path)


def load_fdx_description(path):
    return _load_cached(str(Path(path).resolve()))


def load_endpoint_description(
    endpoint_config: Mapping[str, object],
    location: str,
) -> FdxDescription:
    path = endpoint_config.get("fdx_description")
    if path is None:
        raise ValueError(f"{location}にはfdx_descriptionの設定が必要です")
    return load_fdx_description(path)
