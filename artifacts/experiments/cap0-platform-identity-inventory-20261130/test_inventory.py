"""Regression tests for reproducible CAP0 inventory output."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().with_name("inventory.py")
ROOT = SCRIPT.parents[3]


class InventoryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for source in (
            SCRIPT,
            ROOT / "runtime_hooks/core/memory_delivery.py",
            ROOT / "governance_tools/manage_agent_closeout.py",
            ROOT / ".agent/model-routing.md",
        ):
            target = self.root / source.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        self.adapters = self.root / "runtime_hooks/adapters"
        shutil.copytree(ROOT / "runtime_hooks/adapters", self.adapters,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    def inventory(self):
        return subprocess.run(
            [sys.executable, "-I", str(self.root / SCRIPT.relative_to(ROOT))],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cache_and_empty_dirs_do_not_count_as_adapters(self):
        baseline = self.inventory()
        self.assertEqual(baseline.returncode, 0, baseline.stderr)
        self.assertIn("identifiers in the union under this normalization: 11", baseline.stdout)
        cache = self.adapters / "__pycache__"
        cache.mkdir()
        (cache / "cached.pyc").write_bytes(b"test fixture")
        (self.adapters / "empty_dir").mkdir()
        result = self.inventory()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, baseline.stdout)

        added = self.adapters / "new_adapter"
        added.mkdir()
        (added / "pre_task.py").write_text("event = 'pre_task'\n", encoding="utf-8")
        result = self.inventory()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("new_adapter    pre_task", result.stdout)
        self.assertIn("identifiers in the union under this normalization: 12", result.stdout)

    def test_missing_delivery_calls_fail_instead_of_reporting_empty_wiring(self):
        for source in self.adapters.glob("*/*.py"):
            contents = source.read_text(encoding="utf-8")
            if "build_memory_delivery(" in contents:
                source.write_text(contents.replace("build_memory_delivery(", "renamed_delivery("),
                                  encoding="utf-8")
        result = self.inventory()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no direct build_memory_delivery call sites found", result.stdout)
        self.assertNotIn("[7]", result.stdout)


if __name__ == "__main__":
    unittest.main()
