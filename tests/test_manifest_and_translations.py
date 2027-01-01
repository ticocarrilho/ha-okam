"""Repository hygiene checks: JSON validity, translation parity, HA decoupling."""

from __future__ import annotations

import ast
import codecs
import json
import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "okam_local"


def _tracked_text(path: Path) -> str | None:
    if path.is_symlink():
        return os.readlink(path)
    if not path.is_file():
        return None
    raw = path.read_bytes()
    # UTF-32 LE starts with the UTF-16 LE marker.
    for markers, encoding in (
        ((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE), "utf-32"),
        ((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE), "utf-16"),
        ((codecs.BOM_UTF8,), "utf-8-sig"),
    ):
        if raw.startswith(markers):
            return raw.decode(encoding, errors="replace")
    if not raw:
        return ""

    def windows(data):
        length = len(data)
        size = min(128, length)
        if length <= size:
            yield data
            return
        max_windows = 16
        max_start = length - size
        step = max(size // 2, max_start // (max_windows - 1))
        starts = list(range(0, max_start, step))
        if not starts or starts[-1] != max_start:
            starts.append(max_start)
        for start in starts:
            yield data[start : start + size]

    def _is_common_script(ch: str) -> bool:
        cp = ord(ch)
        return (
            cp <= 0x024F
            or 0x3000 <= cp <= 0x30FF
            or 0x4E00 <= cp <= 0x9FFF
            or 0xAC00 <= cp <= 0xD7AF
            or 0xFF00 <= cp <= 0xFFEF
        )

    def _has_control_noise(data: bytes, *, run_len: int) -> bool:
        if re.search(rf"[\x00-\x08\x0e-\x1f]{{{run_len},}}".encode(), data):
            return True
        return any(
            sum(0 < b < 9 or 13 < b < 32 for b in part) > len(part) * 0.5
            for part in windows(data)
        )

    # Check UTF-8 first with full control-byte guards so binary prefixes or
    # interior binary blocks are rejected rather than returned early.
    try:
        utf8_decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        utf8_decoded = None
    if utf8_decoded is not None and "\0" not in utf8_decoded:
        utf8_ratios = [
            sum(c.isprintable() or c in "\t\r\n" for c in part) / len(part)
            for part in windows(utf8_decoded)
        ]
        if min(utf8_ratios) >= 0.95 and not _has_control_noise(raw, run_len=4):
            return utf8_decoded

    # Short or ASCII-dominant single-byte Latin-1 text (no NUL bytes, all bytes
    # printable Latin-1) must not be misdecoded as BOM-less UTF-16 mojibake.
    if (
        b"\0" not in raw
        and all(b in (9, 10, 13) or 32 <= b <= 126 or b >= 160 for b in raw)
        and sum(b in (9, 10, 13) or 32 <= b <= 126 for b in raw) >= len(raw) * 0.5
    ):
        return raw.decode("latin-1")

    if _has_control_noise(raw, run_len=6):
        return None

    wide_encodings = ("utf-32-le", "utf-32-be", "utf-16-le", "utf-16-be")
    candidates = []
    for priority, encoding in enumerate(wide_encodings):
        try:
            decoded = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\0" in decoded:
            continue
        ratios = [
            sum(c.isprintable() or c in "\t\r\n" for c in part) / len(part)
            for part in windows(decoded)
        ]
        if min(ratios) < 0.95:
            continue
        ascii_count = sum(c.isascii() for c in decoded)
        script_count = sum(_is_common_script(c) for c in decoded)
        # Prefer higher printability, more ASCII, more common-script chars, then
        # deterministic encoding order (never lexicographical string comparison).
        candidates.append(
            (sum(ratios), ascii_count, script_count, -priority, decoded)
        )
    return max(candidates, key=lambda item: item[:4], default=(0, 0, 0, 0, None))[4]


def test_wide_text_windows(tmp_path):
    path = tmp_path / "sample"
    for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        for value in ("漢" * 2200 + "marker", "marker 漢字 " * 500):
            path.write_bytes(value.encode(encoding))
            assert _tracked_text(path) == value
    # BOM-less UTF-16LE CJK-heavy text without ASCII must decode as LE, not BE.
    cjk_le = "你好世界" * 100
    path.write_bytes(cjk_le.encode("utf-16-le"))
    assert _tracked_text(path) == cjk_le
    # Binary prefixes and interior binary blocks must be rejected on UTF-8 and wide paths.
    for sample in (
        bytes(range(1, 32)) * 32 + "marker".encode("utf-16-le"),
        bytes(range(8)) + "marker".encode("utf-16-le"),
        b"\x01\x02\x03\x04\x05\x06" + b"A" * 500,
        b"A" * 300 + bytes(range(1, 32)) * 4 + b"A" * 1000,
    ):
        path.write_bytes(sample)
        assert _tracked_text(path) is None
    # Short Latin-1 text must not turn into UTF-16 mojibake.
    for latin_text in ("résumé", "café au lait", "éa"):
        path.write_bytes(latin_text.encode("latin-1"))
        assert _tracked_text(path) == latin_text


def test_tracked_text_encodings_and_links(tmp_path):
    path = tmp_path / "text"
    for encoding in ("utf-8-sig", "utf-16", "utf-32", "utf-8",
                     "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        path.write_bytes("sample".encode(encoding))
        assert _tracked_text(path) == "sample"
    path.write_bytes(b"binary\0file")
    assert _tracked_text(path) is None
    link = tmp_path / "link"
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert _tracked_text(loop) == str(loop)
    link.symlink_to(path)
    assert _tracked_text(link) == str(path)


class TestRepoHygiene(unittest.TestCase):
    def test_manifest_and_hacs_json_valid(self) -> None:
        manifest = json.loads((COMPONENT / "manifest.json").read_text())
        self.assertEqual(manifest["domain"], "okam_local")
        self.assertTrue(manifest["config_flow"])

        hacs = json.loads((ROOT / "hacs.json").read_text())
        self.assertIn("name", hacs)

    def test_strings_and_en_translations_in_sync(self) -> None:
        strings_raw = (COMPONENT / "strings.json").read_bytes()
        en_raw = (COMPONENT / "translations" / "en.json").read_bytes()
        self.assertEqual(strings_raw, en_raw)
        strings = json.loads(strings_raw)
        en = json.loads(en_raw)
        self.assertEqual(strings, en)

    def test_entity_state_keys_and_options_section_valid(self) -> None:
        """hassfest requires entity.*.*.state keys to match ^[a-z0-9_]+$."""
        strings = json.loads((COMPONENT / "strings.json").read_text())
        key_re = re.compile(r"^[a-z0-9_]+$")
        entity = strings.get("entity", {})
        bad_keys: list[str] = []
        for domain, entities in entity.items():
            for ent_key, ent_def in entities.items():
                for state_key in ent_def.get("state", {}):
                    if not key_re.match(state_key):
                        bad_keys.append(f"entity.{domain}.{ent_key}.state.{state_key}")
        self.assertEqual(bad_keys, [], f"Invalid state translation keys: {bad_keys}")

        # Verify expected options section for OkamOptionsFlow
        adv_name = (
            strings.get("options", {})
            .get("step", {})
            .get("init", {})
            .get("sections", {})
            .get("advanced", {})
            .get("name")
        )
        self.assertIsInstance(adv_name, str)
        self.assertTrue(adv_name.strip())

    def test_no_local_references(self) -> None:
        """Guard all git-tracked text files against local-machine leakage:
        absolute home paths, RFC1918 IPv4 literals, MAC-shaped strings,
        token filenames, and internal notes filenames must not creep into
        the repository. Generic examples and narrow test fixtures are
        allowlisted explicitly."""
        # Global allowlist of generic documentation/UI examples.
        # 10.201.120.54 is a firmware VERSION string, not an IP address.
        allowlist = [
            "192.168.1.50",  # generic example in strings and docs
            "192.168.20.0/24",  # generic subnet example
            "192.168.20.50",  # generic subnet example
            "192.168.168.1",  # vendor camera-AP subnet
            "192.168.168.1/24",  # documented camera-AP network
            "192.168.168.2-100",  # vendor camera-AP DHCP pool text
            "10.201.120.54",  # firmware version string, not an IP
            "aa:bb:cc:dd:ee:ff",  # documentation placeholder MAC
            "AA:BB:CC:DD:EE:FF",  # documentation placeholder MAC, upper case
        ]
        # Narrow per-file exceptions for synthetic unit-test fixtures,
        # intentional ignore entries in .gitignore, and the release-notes
        # validator and its tests, which must name the internal-note patterns
        # they reject.
        per_file_allowlist: dict[str, list[str]] = {
            ".gitignore": ["token.json", "/findings/"],
            ".github/scripts/validate_release_notes.py": [
                ".git/findings",
                "FINDINGS",
                "HANDOFF",
            ],
            "tests/test_fleet_discovery_and_setup.py": [
                "192.168.20.10",
                "192.168.20.11",
                "192.168.20.12",
                "192.168.20.15",
            ],
            "tests/test_pppp_fingerprint.py": [
                "192.168.20.10",
                "192.168.20.11",
            ],
            "tests/test_protocol.py": [
                "10.0.0.0/16",
                "aa-bb-cc-dd-ee-ff",
            ],
            "tests/test_release_workflow.py": [
                ".git/findings",
                "FINDINGS",
                "HANDOFF",
                "findings",
                "handoff",
            ],
        }
        home_path = re.compile(r"/(?:home|Users)/[\w.\-]+/")
        win_path = re.compile(r"[A-Za-z]:\\Users\\[\w.\-]+\\")
        rfc1918 = re.compile(
            r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
            r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
            r"|192\.168\.\d{1,3}\.\d{1,3})(?:[/\-]\d+)?\b"
        )
        mac = re.compile(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}")
        internal_notes = re.compile(
            r"\.git/findings|/findings/|\bFINDINGS\b|\bHANDOFF\b", re.IGNORECASE
        )
        token_file = re.compile(r"\btoken\.json\b", re.IGNORECASE)
        assert internal_notes.search("FiNdInGs") and internal_notes.search("HaNdOfF")
        assert token_file.search("ToKeN.JsOn")
        patterns = [
            ("home path", home_path),
            ("windows home path", win_path),
            ("RFC1918 IPv4", rfc1918),
            ("MAC address", mac),
            ("internal notes ref", internal_notes),
            ("token filename", token_file),
        ]
        hygiene_heading = "## Public-doc hygiene (remote-visible files)"
        names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        problems: list[str] = []
        for name in names.split(b"\0"):
            if not name:
                continue
            path = ROOT / name.decode(errors="surrogateescape")
            text = _tracked_text(path)
            if text is None:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel == "AGENTS.md":
                # Narrow exemption: the hygiene section must name the
                # forbidden patterns to forbid them, so drop that section
                # (heading to next heading or EOF) before scanning.
                start = text.find(hygiene_heading)
                if start != -1:
                    rest = text[start + len(hygiene_heading) :]
                    nxt = re.search(r"\n## ", rest)
                    end = start + len(hygiene_heading) + (nxt.start() if nxt else len(rest))
                    text = text[:start] + text[end:]
            if rel == "tests/test_manifest_and_translations.py":
                # Narrow exemption: drop only this method body so the
                # allowlist and pattern definitions do not self-trigger.
                marker = "    def test_no_local_references("
                start = text.find(marker)
                if start != -1:
                    rest = text[start + len(marker) :]
                    nxt = re.search(r"\n    def ", rest)
                    end = start + len(marker) + (nxt.start() if nxt else len(rest))
                    text = text[:start] + text[end:]
            allowed = set(allowlist).union(per_file_allowlist.get(rel, ()))
            for label, pattern in patterns:
                for match in pattern.finditer(text):
                    if match.group() in allowed:
                        continue
                    problems.append(f"{label} {match.group(0)!r} in {rel}")
        self.assertEqual(
            problems,
            [],
            "local references leaked into tracked text:\n" + "\n".join(problems),
        )

    def test_no_stale_research_section_references(self) -> None:
        """Ban stale ``research.md section <N>`` pointers in tracked docs.

        The research corpus is split into topic files under
        ``docs/protocol/research/`` indexed by ``docs/protocol/research.md``;
        numbered-section references must not silently return.
        """
        pattern = re.compile(r"research\.md[`\s,]+(?:section\s+|§)\d+", re.IGNORECASE)
        tracked_files: list[Path] = []
        docs_dir = ROOT / "docs"
        tracked_files.extend(p for p in docs_dir.rglob("*") if p.is_file())
        tracked_files.extend(ROOT.glob("*.md"))
        problems: list[str] = []
        for path in tracked_files:
            if path.suffix != ".md":
                continue
            text = path.read_text(errors="ignore")
            for match in pattern.finditer(text):
                problems.append(
                    f"{match.group(0)!r} in {path.relative_to(ROOT)}"
                )
        self.assertEqual(
            problems,
            [],
            "stale research.md section references in tracked docs:\n"
            + "\n".join(problems),
        )

    def test_dependabot_config_covers_actions_and_pip(self) -> None:
        text = (ROOT / ".github" / "dependabot.yml").read_text()
        self.assertIn("package-ecosystem: github-actions", text)
        self.assertIn("package-ecosystem: pip", text)

    def test_config_flow_enforces_input_caps(self) -> None:
        """Form fields must stay capped so pasted megabyte strings cannot
        reach the cloud account service or camera config writes."""
        text = (COMPONENT / "config_flow.py").read_text()
        self.assertIn("_limited_text", text)
        self.assertIn("_validate_text_length", text)
        self.assertIn("MAX_PASSWORD_CHARS", text)

    def test_protocol_package_has_no_homeassistant_imports(self) -> None:
        okam_dir = COMPONENT / "okam"
        for py_file in okam_dir.glob("*.py"):
            tree = ast.parse(py_file.read_text(), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith("homeassistant"),
                            f"{py_file.name} imports {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith("homeassistant"),
                        f"{py_file.name} imports from {node.module}",
                    )


if __name__ == "__main__":
    unittest.main()
