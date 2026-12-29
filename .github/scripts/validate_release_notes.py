"""Validate a release notes file before a GitHub release is published.

Usage: python3 validate_release_notes.py <notes-file>

The file must be non-empty, valid UTF-8, must not contain em dash or en dash
characters, and must contain these five sections, in this order, each with
content: What's new, How to enable, Known limitations, Fixes, Upgrade notes.

Exits 0 when the file passes and non-zero with one message per problem
when it does not.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REQUIRED_SECTIONS = [
    "What's new",
    "How to enable",
    "Known limitations",
    "Fixes",
    "Upgrade notes",
]

# Unicode escapes keep this source free of literal em/en dash characters.
FORBIDDEN_CHARS = {
    "\u2014": "em dash (U+2014)",
    "\u2013": "en dash (U+2013)",
}

ATX_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def normalize(text: str) -> str:
    """Lowercase and fold whitespace, curly apostrophes, and trailing colons."""
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(text.lower().split()).rstrip(":").strip()


def parse_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """Return (line_index, level, normalized_text) for ATX headings outside fences."""
    headings: list[tuple[int, int, str]] = []
    fence_char: str | None = None
    fence_len = 0

    for index, line in enumerate(lines):
        fence_match = FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
            elif (
                marker[0] == fence_char and len(marker) >= fence_len
                and not line[fence_match.end():].strip()
            ):
                fence_char = None
                fence_len = 0
            lines[index] = ""
            continue
        if fence_char is not None:
            continue
        heading_match = ATX_HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            text = normalize(heading_match.group(2))
            headings.append((index, level, text))

    if fence_char is not None:
        raise ValueError("unterminated fenced code block")
    return headings


def validate(text: str) -> list[str]:
    errors: list[str] = []
    if not text.strip():
        return ["release notes file is empty"]

    lines = text.splitlines()
    for lineno, line in enumerate(lines, start=1):
        for char, label in FORBIDDEN_CHARS.items():
            if char in line:
                errors.append(f"line {lineno}: contains a {label}; use a hyphen instead")

    def mask(match: re.Match) -> str:
        return re.sub(r"[^\r\n]", " ", match.group())

    visible = re.sub(r"<!--.*?(?:-->|\Z)", mask, text, flags=re.S)
    reference = re.compile(
        r"^ {0,3}\[[^\]\r\n]+\]:[ \t]*(?:\r?\n[ \t]*)?"
        r'(?:<[^>\r\n]*>|\S+)(?:[ \t]+|[ \t]*\r?\n[ \t]*)?'
        r'(?:"[^"]*"|\u0027[^\u0027]*\u0027|\([^)]*\))?[ \t]*(?=\r?$)', re.M
    )
    lines = reference.sub(mask, visible).splitlines()
    try:
        headings = parse_headings(lines)
    except ValueError as err:
        return [*errors, str(err)]
    heading_positions = {index for index, _, _ in headings}
    required = [normalize(section) for section in REQUIRED_SECTIONS]

    positions: dict[str, tuple[int, int]] = {}
    for section, normalized in zip(REQUIRED_SECTIONS, required, strict=True):
        if sum(heading == normalized for _, _, heading in headings) > 1:
            errors.append(f"duplicate required section heading: {section!r}")
        match = next(
            ((index, level) for index, level, heading in headings if heading == normalized),
            None,
        )
        if match is None:
            errors.append(f"missing required section heading: {section!r}")
        else:
            positions[section] = match

    ordered = [positions[section][0] for section in REQUIRED_SECTIONS if section in positions]
    if ordered != sorted(ordered):
        errors.append(
            "required sections are out of order; expected order: "
            + ", ".join(REQUIRED_SECTIONS)
        )

    for section in REQUIRED_SECTIONS:
        if section not in positions:
            continue
        start_index, section_level = positions[section]
        start = start_index + 1
        following = [
            index
            for index, level, heading in headings
            if index >= start and (level <= section_level or heading in required)
        ]
        end = following[0] if following else len(lines)
        has_content = any(
            line.strip() and idx not in heading_positions
            for idx, line in enumerate(lines[start:end], start=start)
        )
        if not has_content:
            errors.append(f"section {section!r} has no content")

    return errors


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: validate_release_notes.py <notes-file>", file=sys.stderr)
        return 2
    path = Path(argv[0])
    if not path.is_file():
        print(f"error: release notes file not found: {path}", file=sys.stderr)
        return 1
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        print(f"error: release notes file is not valid UTF-8: {exc}", file=sys.stderr)
        return 1
    errors = validate(text)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"OK: {path} passes release notes validation "
        f"(non-empty, no em/en dash, five sections in order with content)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
