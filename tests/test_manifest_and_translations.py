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
    sample = raw[:4096]
    for width in (4, 2):
        if not sample or len(raw) % width:
            continue
        for endian, offset in (("le", width - 1), ("be", 0)):
            high = sample[offset::width]
            if high.count(0) > len(high) * 0.7:
                decoded = raw.decode(f"utf-{width * 8}-{endian}", errors="replace")
                if "\0" not in decoded and "�" not in decoded:
                    return decoded
    return None if b"\0" in raw else raw.decode(errors="replace")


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
        # Narrow per-file exceptions for synthetic unit-test fixtures and
        # intentional ignore entries in .gitignore.
        per_file_allowlist: dict[str, list[str]] = {
            ".gitignore": ["token.json", "/findings/"],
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
