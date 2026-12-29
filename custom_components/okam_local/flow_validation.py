"""Shared input limits for setup and recovery."""

MAX_HOST_CHARS = 253
MAX_NAME_CHARS = 64


def _validate_text_length(
    value: str, max_chars: int, *, allow_empty: bool = False
) -> bool:
    """Runtime length and control-character guard (schemas are UI hints)."""
    if not value:
        return allow_empty
    return len(value) <= max_chars and all(
        ord(ch) >= 0x20 and ord(ch) != 0x7F for ch in value
    )
