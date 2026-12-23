"""Repository hygiene checks: JSON validity, translation parity, HA decoupling."""

from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "okam_local"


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
        """Guard tracked text against local-machine leakage: absolute home
        paths, RFC1918 IPv4 literals, and MAC-shaped strings must not creep
        into docs or code. Generic examples are allowlisted below."""
        # Allowlist approach: before scanning, remove allowlisted tokens as
        # substrings from the text, then scan the remainder. This handles
        # CIDR and pool forms (for example 192.168.20.0/24 and the
        # 192.168.168.2-100 pool text) where the regex matches only the
        # quad portion. Keep this list in sync with reality.
        # 10.201.120.54 is a firmware VERSION string, not an IP address:
        # it names the camera firmware build that protocol support was
        # verified against, so it is allowlisted rather than removed.
        allowlist = [
            "192.168.1.50",  # generic example in strings and docs
            "192.168.20.0/24",  # generic subnet example
            "192.168.20.*",  # generic subnet example
            "192.168.20.50",  # generic subnet example
            "192.168.168.1",  # vendor camera-AP subnet
            "192.168.168.2-100",  # vendor camera-AP DHCP pool text
            "10.201.120.54",  # firmware version string, not an IP (see above)
            "aa:bb:cc:dd:ee:ff",  # documentation placeholder MAC
            "AA:BB:CC:DD:EE:FF",  # documentation placeholder MAC, upper case
        ]
        home_path = re.compile(r"/(?:home|Users)/[\w.\-]+/")
        win_path = re.compile(r"[A-Za-z]:\\Users\\[\w.\-]+\\")
        rfc1918 = re.compile(
            r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
            r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
            r"|192\.168\.\d{1,3}\.\d{1,3})\b"
        )
        mac = re.compile(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}")
        patterns = [
            ("home path", home_path),
            ("windows home path", win_path),
            ("RFC1918 IPv4", rfc1918),
            ("MAC address", mac),
        ]
        hygiene_heading = "## Public-doc hygiene (remote-visible files)"
        tracked_roots = [ROOT / "custom_components", ROOT / "docs", ROOT / ".github"]
        tracked_files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "AGENTS.md"]
        for base in tracked_roots:
            tracked_files.extend(p for p in base.rglob("*") if p.is_file())
        problems: list[str] = []
        for path in tracked_files:
            if path.suffix not in {".md", ".py", ".json", ".yml", ".yaml", ".js"}:
                continue
            text = path.read_text(errors="ignore")
            if path == ROOT / "AGENTS.md":
                # Narrow exemption: the hygiene section must name the
                # forbidden patterns to forbid them, so drop that section
                # (heading to next heading or EOF) before scanning. All
                # other parts of AGENTS.md remain scanned.
                start = text.find(hygiene_heading)
                if start != -1:
                    rest = text[start + len(hygiene_heading) :]
                    nxt = re.search(r"\n## ", rest)
                    end = start + len(hygiene_heading) + (nxt.start() if nxt else len(rest))
                    text = text[:start] + text[end:]
            for token in allowlist:
                text = text.replace(token, "")
            for label, pattern in patterns:
                for match in pattern.finditer(text):
                    problems.append(
                        f"{label} {match.group(0)!r} in {path.relative_to(ROOT)}"
                    )
        self.assertEqual(problems, [], "local references leaked into tracked text:\n" + "\n".join(problems))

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
