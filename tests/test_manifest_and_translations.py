"""Repository hygiene checks: JSON validity, translation parity, HA decoupling."""

from __future__ import annotations

import ast
import json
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
        strings = json.loads((COMPONENT / "strings.json").read_text())
        en = json.loads((COMPONENT / "translations" / "en.json").read_text())
        self.assertEqual(strings, en)

    def test_no_stale_references(self) -> None:
        """Guard against AI/human drift: renamed domains, removed files,
        placeholder handles must not creep back into tracked text files."""
        stale = [
            "OKAM_EYE4_PROTOCOL",
            "your-github-handle",
            "custom_components/okam/",  # pre-rename domain path
        ]
        tracked_roots = [ROOT / "custom_components", ROOT / "docs", ROOT / ".github"]
        tracked_files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "AGENTS.md"]
        for base in tracked_roots:
            tracked_files.extend(p for p in base.rglob("*") if p.is_file())
        for path in tracked_files:
            if path.suffix not in {".md", ".py", ".json", ".yml", ".yaml"}:
                continue
            text = path.read_text(errors="ignore")
            for needle in stale:
                self.assertNotIn(
                    needle,
                    text,
                    f"stale reference {needle!r} in {path.relative_to(ROOT)}",
                )

    def test_dependabot_config_covers_actions_and_pip(self) -> None:
        text = (ROOT / ".github" / "dependabot.yml").read_text()
        self.assertIn("package-ecosystem: github-actions", text)
        self.assertIn("package-ecosystem: pip", text)

    def test_security_policy_present(self) -> None:
        text = (ROOT / "SECURITY.md").read_text()
        self.assertIn("private\nvulnerability reporting", text)
        self.assertIn("Never paste camera passwords", text)

    def test_config_flow_text_no_stale_rtsp_hint(self) -> None:
        """The old RTSP hint was vague and duplicated with different wording
        per screen - it must not creep back into either strings file."""
        for path in (
            COMPONENT / "strings.json",
            COMPONENT / "translations" / "en.json",
        ):
            text = path.read_text()
            self.assertNotIn("auto-detect", text, f"stale hint in {path.name}")
            self.assertNotIn(
                "or use 888888 if it has none", text, f"stale hint in {path.name}"
            )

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
