import math


def require_str(
    value: object,
    name: str,
    *,
    allow_empty: bool = True,
    allow_newline: bool = True,
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name}は文字列にしてください")
    if not allow_empty and value == "":
        raise ValueError(f"{name}は空でない文字列にしてください")
    if not allow_newline and ("\n" in value or "\r" in value):
        raise ValueError(f"{name}に改行を含めることはできません")
    return value


def require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name}はboolにしてください")
    return value


def require_int(
    value: object,
    name: str,
    *,
    min_value: int | float | None = None,
    max_value: int | float | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}は整数にしてください")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name}は{min_value}以上にしてください")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name}は{max_value}以下にしてください")
    return value


def require_number(
    value: object,
    name: str,
    *,
    allow_zero: bool = True,
    allow_negative: bool | None = None,
    min_value: int | float | None = None,
    max_value: int | float | None = None,
) -> float:
    """Return a finite int or float as float; negatives are allowed by default."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}は数値にしてください")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name}はfloatで表現できる数値にしてください") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name}は有限の数値にしてください")
    if allow_negative is not None and not isinstance(allow_negative, bool):
        raise ValueError("allow_negativeはboolまたはNoneにしてください")
    if allow_negative is False and number < 0:
        raise ValueError(f"{name}は負の数にできません")
    if not allow_zero and number == 0:
        raise ValueError(f"{name}は0以外にしてください")
    if min_value is not None and number < min_value:
        raise ValueError(f"{name}は{min_value}以上にしてください")
    if max_value is not None and number > max_value:
        raise ValueError(f"{name}は{max_value}以下にしてください")
    return number
