def require_str(value, name, *, allow_empty=True, allow_newline=True):
    if not isinstance(value, str):
        raise ValueError(f"{name}は文字列にしてください")
    if not allow_empty and value == "":
        raise ValueError(f"{name}は空でない文字列にしてください")
    if not allow_newline and ("\n" in value or "\r" in value):
        raise ValueError(f"{name}に改行を含めることはできません")
    return value


def require_bool(value, name):
    if not isinstance(value, bool):
        raise ValueError(f"{name}はboolにしてください")
    return value


def require_int(value, name, *, min_value=None, max_value=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}は整数にしてください")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name}は{min_value}以上にしてください")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name}は{max_value}以下にしてください")
    return value


def require_number(
    value,
    name,
    *,
    allow_zero=True,
    allow_negative=None,
    min_value=None,
    max_value=None,
):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}は数値にしてください")
    value = float(value)
    if allow_negative is not None:
        raise ValueError("allow_negativeはこの実装では使用できません")
    if not allow_zero and value == 0:
        raise ValueError(f"{name}は0以外にしてください")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name}は{min_value}以上にしてください")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name}は{max_value}以下にしてください")
    return value
