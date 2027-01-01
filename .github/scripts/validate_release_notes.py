"""Validate a release notes file before a GitHub release is published.

Usage: python3 validate_release_notes.py <notes-file>

The file must be non-empty, valid UTF-8, must not contain em dash or en dash
characters, and must contain exactly these five level-2 sections, in this order,
each with content and no preamble before the first heading: What's new, How to
enable, Known limitations, Fixes, Upgrade notes. Level-1 and extra level-2
headings are rejected. Leftover ``<!-- TEMPLATE:`` guidance comments (on raw
lines) and narrow internal-leak denylist patterns (on visible lines after
comment stripping and link-reference masking) are checked even inside inline
code spans, but not inside fenced code blocks. Uppercase placeholder tokens
(TODO, TBD, FIXME, XXX) are checked only outside both inline code spans and
fenced code blocks. CGI endpoints, hex literals, internal identifiers, and plan
codenames match case-insensitively; FINDINGS, HANDOFF, and placeholder tokens
are case-sensitive uppercase.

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
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
BLOCK_COMMENT_START_RE = re.compile(r"^ {0,3}<!--")
TEMPLATE_COMMENT_RE = re.compile(r"<!--\s*TEMPLATE:", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD|FIXME|XXX)\b")
BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
DENYLIST_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b[a-z0-9_]+\.cgi\b", re.IGNORECASE), "CGI endpoint"),
    (re.compile(r"\b0x[0-9a-f]{2,}\b", re.IGNORECASE), "hex literal"),
    (
        re.compile(
            r"\b(?:vuid|DualAuthentication|ExUser|SendMotoCmd|trans_cmd_string)\b",
            re.IGNORECASE,
        ),
        "internal identifier",
    ),
    (re.compile(r"\.git/findings"), "local notes path"),
    (re.compile(r"\b(?:FINDINGS|HANDOFF)\b"), "internal session artifact"),
    (re.compile(r"\bPlan v[0-9]+\b", re.IGNORECASE), "internal plan codename"),
)

_NO_BLANK_NL = r"\n(?![ \t]*(?:\n|\Z))"
_REF_LABEL = rf"\[(?:\\[^\n]|[^\[\]\\\n]|{_NO_BLANK_NL})+\]"
_REF_DEST = (
    r"(?:<(?:\\[^\n]|[^<>\\\n])*>|"
    r"(?:[^\s()\\\x00-\x1f\x7f]|\\[^\n]|\((?:[^\s()\\\x00-\x1f\x7f]|\\[^\n])*\))+)"
)
_REF_TITLE = (
    rf'(?:"(?:\\[^\n]|[^"\\\n]|{_NO_BLANK_NL})*"'
    rf"|\u0027(?:\\[^\n]|[^\u0027\\\n]|{_NO_BLANK_NL})*\u0027"
    rf"|\((?:\\[^\n]|[^()\\\n]|{_NO_BLANK_NL})*\))"
)
REFERENCE_DEF_RE = re.compile(
    rf"^ {{0,3}}({_REF_LABEL}):[ \t]*(?:\n[ \t]*)?{_REF_DEST}"
    rf"(?:(?:[ \t]+|[ \t]*\n[ \t]*){_REF_TITLE})?[ \t]*(?=\n|\Z)",
    re.M,
)


def normalize(text: str) -> str:
    """Lowercase and fold whitespace, curly apostrophes, and trailing colons."""
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(text.lower().split()).rstrip(":").strip()


def _strip_comments_chunk(text: str, *, allow_unclosed_block: bool = True) -> str:
    """Remove HTML comments outside backslash escapes and inline code spans.

    Preserves line count by keeping only newline characters from removed
    comments so line indices remain aligned with the original document.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            ticks = text[i:j]
            # Code spans cannot cross a blank line.
            end_limit = text.find("\n\n", j)
            if end_limit == -1:
                end_limit = n
            search = j
            closed = -1
            while search < end_limit:
                pos = text.find(ticks, search, end_limit)
                if pos == -1:
                    break
                after = pos + len(ticks)
                if (pos == j or text[pos - 1] != "`") and (
                    after == n or text[after] != "`"
                ):
                    closed = after
                    break
                search = pos + 1
            if closed != -1:
                out.append(text[i:closed])
                i = closed
                continue
            out.append(ticks)
            i = j
            continue
        if text.startswith("<!--", i):
            line_start = text.rfind("\n", 0, i) + 1
            at_block_start = (
                allow_unclosed_block
                and len(text[line_start:i]) <= 3
                and not text[line_start:i].strip(" ")
            )
            if text.startswith("<!-->", i):
                end = i + 5
            elif text.startswith("<!--->", i):
                end = i + 6
            else:
                close_pos = text.find("-->", i + 4)
                if close_pos != -1:
                    end = close_pos + 3
                elif at_block_start:
                    end = n
                else:
                    out.append("<!--")
                    i += 4
                    continue
            out.append("\n" * text.count("\n", i, end))
            i = end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _mask_reference_defs(chunk: str) -> str:
    """Replace CommonMark link reference definitions with line-preserving blanks."""
    def _replace(match: re.Match) -> str:
        label_inner = match.group(1)[1:-1]
        if not label_inner.strip():
            return match.group(0)
        return "\n" * match.group(0).count("\n")

    return REFERENCE_DEF_RE.sub(_replace, chunk)


def _strip_code_spans_chunk(text: str) -> str:
    """Remove inline code spans while preserving line count and word boundaries."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            ticks = text[i:j]
            blank_match = BLANK_LINE_RE.search(text, j)
            end_limit = blank_match.start() if blank_match else n
            search = j
            closed = -1
            while search < end_limit:
                pos = text.find(ticks, search, end_limit)
                if pos == -1:
                    break
                after = pos + len(ticks)
                if (pos == j or text[pos - 1] != "`") and (
                    after == n or text[after] != "`"
                ):
                    closed = after
                    break
                search = pos + 1
            if closed != -1:
                newlines = text.count("\n", i, closed)
                out.append("\n" * newlines if newlines else " ")
                i = closed
                continue
            out.append(ticks)
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_document(
    raw_lines: list[str],
) -> tuple[list[str], list[tuple[int, int, str]], list[bool], list[bool]]:
    """Parse fences, comments, reference definitions, ATX headings, and fence masks."""
    n = len(raw_lines)
    processed = list(raw_lines)
    fenced_code: list[bool] = [False] * n
    fence_delim: list[bool] = [False] * n
    fence_char: str | None = None
    fence_len = 0
    in_block_comment = False

    for index, line in enumerate(raw_lines):
        if fence_char is None:
            if in_block_comment:
                if "-->" in line:
                    in_block_comment = False
                continue
            comment_match = BLOCK_COMMENT_START_RE.match(line)
            if comment_match:
                tail = line[comment_match.start() :]
                if not (
                    tail.startswith("<!-->")
                    or tail.startswith("<!--->")
                    or "-->" in tail[4:]
                ):
                    in_block_comment = True
                continue
            fence_match = FENCE_RE.match(line)
            if fence_match:
                marker, info = fence_match.group(1), fence_match.group(2)
                if marker[0] == "~" or "`" not in info:
                    fence_char = marker[0]
                    fence_len = len(marker)
                    fence_delim[index] = True
                    processed[index] = ""
                    continue
        else:
            fence_match = FENCE_RE.match(line)
            if (
                fence_match
                and fence_match.group(1)[0] == fence_char
                and len(fence_match.group(1)) >= fence_len
                and not fence_match.group(2).strip()
            ):
                fence_char = None
                fence_len = 0
                fence_delim[index] = True
                processed[index] = ""
                continue
            fenced_code[index] = True

    if fence_char is not None:
        raise ValueError("unterminated fenced code block")

    # Strip HTML comments across contiguous non-fenced regions while preserving
    # line indices and tracking lines that start with an HTML comment.
    starts_with_comment: list[bool] = [False] * n
    idx = 0
    while idx < n:
        if fenced_code[idx] or fence_delim[idx]:
            idx += 1
            continue
        start = idx
        while idx < n and not fenced_code[idx] and not fence_delim[idx]:
            if BLOCK_COMMENT_START_RE.match(raw_lines[idx]):
                starts_with_comment[idx] = True
            idx += 1
        chunk = "\n".join(raw_lines[start:idx])
        stripped = _strip_comments_chunk(chunk)
        stripped_lines = stripped.split("\n")
        for offset, line in enumerate(stripped_lines):
            processed[start + offset] = line

    headings: list[tuple[int, int, str]] = []
    heading_positions: set[int] = set()
    empty_heading_re = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+#+)?[ \t]*$")
    for index, line in enumerate(processed):
        if fenced_code[index] or fence_delim[index] or starts_with_comment[index]:
            continue
        if not line.strip():
            continue
        heading_match = ATX_HEADING_RE.match(line)
        if heading_match:
            raw_match = ATX_HEADING_RE.match(raw_lines[index])
            if raw_match:
                level = len(raw_match.group(1))
                title_clean = _strip_comments_chunk(
                    raw_match.group(2), allow_unclosed_block=False
                )
                headings.append((index, level, normalize(title_clean)))
            else:
                level = len(heading_match.group(1))
                headings.append((index, level, normalize(heading_match.group(2))))
            heading_positions.add(index)
            continue
        empty_match = empty_heading_re.match(line)
        if empty_match:
            headings.append((index, len(empty_match.group(1)), ""))
            heading_positions.add(index)

    # Mask link reference definitions in non-fenced, non-heading segments.
    idx = 0
    while idx < n:
        if fenced_code[idx] or fence_delim[idx] or idx in heading_positions:
            idx += 1
            continue
        start = idx
        while (
            idx < n
            and not fenced_code[idx]
            and not fence_delim[idx]
            and idx not in heading_positions
        ):
            idx += 1
        chunk = "\n".join(processed[start:idx])
        masked = _mask_reference_defs(chunk)
        for offset, line in enumerate(masked.split("\n")):
            processed[start + offset] = line

    return processed, headings, fenced_code, fence_delim


def parse_document(
    raw_lines: list[str],
) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Parse fences, comments, reference definitions, and ATX headings."""
    processed, headings, _, _ = _parse_document(raw_lines)
    return processed, headings


def validate(text: str) -> list[str]:
    errors: list[str] = []
    if not text.strip():
        return ["release notes file is empty"]

    raw_lines = text.splitlines()
    for lineno, line in enumerate(raw_lines, start=1):
        for char, label in FORBIDDEN_CHARS.items():
            if char in line:
                errors.append(f"line {lineno}: contains a {label}; use a hyphen instead")

    try:
        lines, headings, fenced_code, fence_delim = _parse_document(raw_lines)
    except ValueError as err:
        return [*errors, str(err)]
    heading_positions = {index for index, _, _ in headings}
    required = [normalize(section) for section in REQUIRED_SECTIONS]
    required_set = set(required)
    normalized_to_section = dict(zip(required, REQUIRED_SECTIONS, strict=True))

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

    for index, level, heading in headings:
        lineno = index + 1
        if level == 1:
            errors.append(
                f"line {lineno}: level-1 heading is not allowed; "
                "use the five required level-2 headings only"
            )
        if level == 2 and heading not in required_set:
            errors.append(
                f"line {lineno}: unexpected level-2 heading: {heading!r}; "
                "only the five required sections are allowed"
            )
        if level != 2 and heading in required_set:
            display = normalized_to_section[heading]
            errors.append(
                f"line {lineno}: required section heading {display!r} must be "
                f"level 2 (##), found level {level}"
            )

    first_section = REQUIRED_SECTIONS[0]
    if first_section in positions and positions[first_section][1] == 2:
        first_index = positions[first_section][0]
        for index, line in enumerate(lines[:first_index]):
            if line.strip():
                errors.append(
                    f"line {index + 1}: content is not allowed before "
                    f"the {first_section!r} heading"
                )
                break

    for index, raw_line in enumerate(raw_lines):
        if fenced_code[index] or fence_delim[index]:
            continue
        if TEMPLATE_COMMENT_RE.search(raw_line):
            errors.append(
                f"line {index + 1}: leftover template comment found; "
                "remove all <!-- TEMPLATE: ... --> guidance lines"
            )

    idx = 0
    while idx < len(lines):
        if fenced_code[idx] or fence_delim[idx]:
            idx += 1
            continue
        start = idx
        while idx < len(lines) and not fenced_code[idx] and not fence_delim[idx]:
            idx += 1
        raw_chunk = "\n".join(lines[start:idx])
        placeholder_chunk = _strip_code_spans_chunk(raw_chunk)
        for offset, (denylist_line, placeholder_line) in enumerate(
            zip(raw_chunk.split("\n"), placeholder_chunk.split("\n"), strict=True)
        ):
            lineno = start + offset + 1
            if placeholder_line.strip():
                for match in PLACEHOLDER_RE.finditer(placeholder_line):
                    errors.append(
                        f"line {lineno}: contains placeholder token {match.group(0)!r}; "
                        "replace or remove it before releasing"
                    )
            if denylist_line.strip():
                for pattern, label in DENYLIST_PATTERNS:
                    for match in pattern.finditer(denylist_line):
                        errors.append(
                            f"line {lineno}: contains {label} {match.group(0)!r}; "
                            "describe user-visible behavior instead"
                        )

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
