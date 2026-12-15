"""Bridge processes must start with what they need: the Go flag and the Python path."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class BridgeLaunchTests(unittest.TestCase):
    def test_go_bridges_ignore_foreign_tables_of_the_shared_database(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp) / "runtime"
            result = subprocess.run(
                [sys.executable, str(ROOT / "install.py"), "--runtime", str(runtime), "prepare",
                 "--host", "localhost", "--port", "19082", "--project", "mltest2"],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((runtime / "state" / "unified" / "processes.json").read_text())
        manifest = manifest.get("bridges", manifest)
        go = {name: spec for name, spec in manifest.items() if spec["argv"][0].startswith("/usr/local/bin/")}
        self.assertGreaterEqual(len(go), 9)
        for name, spec in go.items():
            self.assertIn("--ignore-foreign-tables", spec["argv"], name)

    def test_python_bridges_keep_pythonpath_in_their_environment(self):
        source = (ROOT / "services" / "bridges" / "manager.py").read_text(encoding="utf-8")
        match = re.search(r'env = \{k: os\.environ\[k\] for k in \(([^)]*)\)', source)
        self.assertIsNotNone(match)
        self.assertIn('"PYTHONPATH"', match.group(1))
        dockerfile = (ROOT / "services" / "bridges" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("ENV PYTHONPATH=/opt/bridges", dockerfile)
        for module in ("storage.py", "sql_storage.py", "pg_schema.py"):
            self.assertRegex(dockerfile, r"COPY bridges/[^\n]*" + re.escape(module))


if __name__ == "__main__":
    unittest.main()
