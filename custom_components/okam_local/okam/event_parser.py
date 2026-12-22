"""Multipart event parser for camera HTTP push notifications.

Handles BOTH wire shapes emitted by the same camera firmware depending on
`IsNvrClient()` (flipped transiently when TCP 9001 `get_osd` runs):
  - Cloud arm (`IsNvrClient()==0`): `notice` JSON part (`{"type":"10","action":"41",...}`)
    plus a `file` part.
  - NVR arm (`IsNvrClient()==1`): `x:type`, `x:action`, `x:date`, `x:timeMS`,
    `x:channel`, `x:payload`, `x:file_id`, `key`, `token` parts plus a `file` part.

The `file` part carries raw JPEG bytes (`FF D8`) mislabeled as
`Content-Type: application/gzip`. Never trust `Content-Type` and never retain
or log `token`, `key`, or raw payload contents.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field

ACTION_SYNTHETIC_PROBE = "40"
JPEG_MAGIC = b"\xff\xd8"
MAX_META_PART_BYTES = 16 * 1024
MAX_JPEG_BYTES = 1024 * 1024
_META_PART_NAMES = frozenset({"notice", "x:type", "x:action"})
_NON_IMAGE_PART_NAMES = frozenset({"token", "key"})


def _clean_short_field(value: object, max_len: int = 16) -> str | None:
    """Normalize a short scalar event code (type/action); drop unexpected blobs."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        return None
    if not text or len(text) > max_len:
        return None
    if not all(0x20 <= ord(ch) < 0x7F for ch in text):
        return None
    return text


def is_jpeg_magic(prefix: bytes) -> bool:
    """Return True if the first two bytes match JPEG SOI (`FF D8`)."""
    return prefix.startswith(JPEG_MAGIC)


@dataclass(frozen=True)
class ParsedEvent:
    """Sanitized event summary extracted from a camera multipart POST."""

    arm_mode: str  # "cloud" | "nvr" | "unknown"
    event_type: str | None
    action: str | None
    has_jpeg: bool
    file_size: int
    jpeg_bytes: bytes | None = field(default=None, repr=False)

    @property
    def is_probe(self) -> bool:
        """True for synthetic probe uploads (`action == "40"`)."""
        return self.action == ACTION_SYNTHETIC_PROBE


class EventAccumulator:
    """Incrementally builds a sanitized ParsedEvent from streamed multipart parts."""

    def __init__(self) -> None:
        self._notice_type: str | None = None
        self._notice_action: str | None = None
        self._saw_notice = False
        self._x_type: str | None = None
        self._x_action: str | None = None
        self._saw_nvr_part = False
        self._has_jpeg = False
        self._file_size = 0
        self._jpeg_bytes: bytes | None = None

    @staticmethod
    def needs_content(part_name: str | None) -> bool:
        """Return True if this part's small text body should be buffered for parsing."""
        if not part_name:
            return False
        return part_name.strip().lower() in _META_PART_NAMES

    def add_meta_part(self, part_name: str | None, data: bytes) -> None:
        """Record a metadata part (`notice`, `x:type`, `x:action`)."""
        if not part_name:
            return
        name = part_name.strip().lower()
        if name == "notice":
            self._saw_notice = True
            self._parse_notice(data[:MAX_META_PART_BYTES])
        elif name == "x:type":
            self._saw_nvr_part = True
            self._x_type = _clean_short_field(data[:64].decode("utf-8", "ignore"))
        elif name == "x:action":
            self._saw_nvr_part = True
            self._x_action = _clean_short_field(data[:64].decode("utf-8", "ignore"))
        elif name.startswith("x:"):
            self._saw_nvr_part = True

    def mark_part_seen(self, part_name: str | None) -> None:
        """Record presence of an ignored part (e.g. `x:date`, `token`, `key`)."""
        if not part_name:
            return
        if part_name.strip().lower().startswith("x:"):
            self._saw_nvr_part = True

    def record_file_stats(
        self,
        *,
        prefix: bytes,
        size: int,
        jpeg_bytes: bytes | None = None,
    ) -> None:
        """Record file-part size, JPEG SOI magic detection, and bounded snapshot bytes."""
        if is_jpeg_magic(prefix):
            self._has_jpeg = True
        if size > 0:
            self._file_size += size
        if (
            jpeg_bytes is not None
            and is_jpeg_magic(jpeg_bytes)
            and len(jpeg_bytes) <= MAX_JPEG_BYTES
        ):
            self._jpeg_bytes = jpeg_bytes

    def _parse_notice(self, raw: bytes) -> None:
        try:
            obj = json.loads(raw.decode("utf-8", "ignore"))
        except (ValueError, TypeError):
            return
        if not isinstance(obj, dict):
            return
        self._notice_type = _clean_short_field(obj.get("type"))
        self._notice_action = _clean_short_field(obj.get("action"))

    def build(self) -> ParsedEvent:
        if self._saw_nvr_part:
            arm_mode = "nvr"
            event_type = self._x_type or self._notice_type
            action = self._x_action or self._notice_action
        elif self._saw_notice:
            arm_mode = "cloud"
            event_type = self._notice_type
            action = self._notice_action
        else:
            arm_mode = "unknown"
            event_type = None
            action = None
        return ParsedEvent(
            arm_mode=arm_mode,
            event_type=event_type,
            action=action,
            has_jpeg=self._has_jpeg,
            file_size=self._file_size,
            jpeg_bytes=self._jpeg_bytes,
        )


def parse_event_parts(parts: Iterable[tuple[str, bytes]]) -> ParsedEvent:
    """Parse an iterable of `(part_name, raw_bytes)` into a sanitized ParsedEvent."""
    acc = EventAccumulator()
    for raw_name, raw_data in parts:
        name = (raw_name or "").strip().lower()
        if acc.needs_content(name):
            acc.add_meta_part(name, raw_data[:MAX_META_PART_BYTES])
        elif name == "file":
            retained = (
                raw_data
                if is_jpeg_magic(raw_data) and len(raw_data) <= MAX_JPEG_BYTES
                else None
            )
            acc.record_file_stats(
                prefix=raw_data[:2], size=len(raw_data), jpeg_bytes=retained
            )
        else:
            acc.mark_part_seen(name)
            # Some firmware variants might omit name="file" or vary casing.
            if (
                name not in _NON_IMAGE_PART_NAMES
                and not name.startswith("x:")
                and is_jpeg_magic(raw_data[:2])
            ):
                retained = raw_data if len(raw_data) <= MAX_JPEG_BYTES else None
                acc.record_file_stats(
                    prefix=raw_data[:2], size=len(raw_data), jpeg_bytes=retained
                )
    return acc.build()
