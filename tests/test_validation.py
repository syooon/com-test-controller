import math

import pytest

from com_test_controller.validation import require_int, require_number


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12, 12.0),
        (1.25, 1.25),
        (0, 0.0),
        (-2.5, -2.5),
    ],
)
def test_require_number_accepts_finite_numbers(value, expected):
    assert require_number(value, "value") == expected


@pytest.mark.parametrize(
    ("value", "bounds"),
    [
        (-1, {"min_value": -1}),
        (5, {"max_value": 5}),
    ],
)
def test_require_number_accepts_inclusive_bounds(value, bounds):
    assert require_number(value, "value", **bounds) == float(value)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        pytest.param(math.nan, "有限の数値", id="nan"),
        pytest.param(math.inf, "有限の数値", id="positive-infinity"),
        pytest.param(-math.inf, "有限の数値", id="negative-infinity"),
        pytest.param(10**400, "floatで表現できる数値", id="integer-overflow"),
    ],
)
def test_require_number_rejects_non_finite_or_unrepresentable_values(
    value, message
):
    with pytest.raises(ValueError, match=f"valueは{message}にしてください"):
        require_number(value, "value")


@pytest.mark.parametrize("value", [None, "", "12", "not a number", True, [], object()])
def test_require_number_rejects_unsupported_input_types(value):
    with pytest.raises(ValueError, match="valueは数値にしてください"):
        require_number(value, "value")


def test_require_number_preserves_default_negative_and_zero_behavior():
    assert require_number(-3, "value") == -3.0
    assert require_number(-3, "value", allow_negative=None) == -3.0
    assert require_number(0, "value") == 0.0


def test_require_number_allow_negative_controls_negative_values():
    assert require_number(-3, "value", allow_negative=True) == -3.0
    assert require_number(0, "value", allow_negative=False) == 0.0

    with pytest.raises(ValueError, match="valueは負の数にできません"):
        require_number(-3, "value", allow_negative=False)


@pytest.mark.parametrize("allow_negative", [0, 1, "yes"])
def test_require_number_requires_boolean_allow_negative(allow_negative):
    with pytest.raises(ValueError, match="allow_negativeはboolまたはNone"):
        require_number(1, "value", allow_negative=allow_negative)


def test_require_number_rejects_zero_when_disallowed():
    with pytest.raises(ValueError, match="valueは0以外にしてください"):
        require_number(0, "value", allow_zero=False)


@pytest.mark.parametrize(
    ("value", "options", "message"),
    [
        (-1, {"min_value": 0}, "valueは0以上にしてください"),
        (11, {"max_value": 10}, "valueは10以下にしてください"),
    ],
)
def test_require_number_rejects_values_outside_bounds(value, options, message):
    with pytest.raises(ValueError, match=message):
        require_number(value, "value", **options)


@pytest.mark.parametrize(
    ("value", "options", "expected"),
    [
        (0, {"min_value": 0, "max_value": 10}, 0),
        (10, {"min_value": 0, "max_value": 10}, 10),
    ],
)
def test_require_int_accepts_integer_bounds(value, options, expected):
    assert require_int(value, "value", **options) == expected


@pytest.mark.parametrize(
    ("value", "options", "message"),
    [
        (-1, {"min_value": 0}, "valueは0以上にしてください"),
        (11, {"max_value": 10}, "valueは10以下にしてください"),
    ],
)
def test_require_int_rejects_values_outside_bounds(value, options, message):
    with pytest.raises(ValueError, match=message):
        require_int(value, "value", **options)


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None])
def test_require_int_rejects_non_integer_values(value):
    with pytest.raises(ValueError, match="valueは整数にしてください"):
        require_int(value, "value")
