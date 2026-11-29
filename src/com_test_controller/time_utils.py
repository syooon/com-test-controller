def milliseconds_to_seconds(milliseconds: int | float) -> float:
    """Convert milliseconds for APIs that require seconds."""
    return milliseconds / 1000
