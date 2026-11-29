import time


def milliseconds_to_seconds(milliseconds: int | float) -> float:
    """Convert milliseconds for APIs that require seconds."""
    return milliseconds / 1000


def monotonic_ms() -> float:
    """Return monotonic time in milliseconds."""
    return time.monotonic_ns() / 1_000_000
