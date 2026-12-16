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
