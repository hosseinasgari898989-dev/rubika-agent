"""Guard against dependency drift: CI and scheduled workflows must install Python packages only from pinned versions.

Why: an unpinned `fastapi>=0.115,<1` once pulled a brand-new FastAPI + OpenTelemetry pair that broke a scheduled run.
Rules (checked for every workflow under .github/workflows):
  1. every `pip install` that uses a requirements file must also use `-c requirements-lock.txt`;
  2. every other `pip install <package>` must name the package with `==` or use the same constraint file.
requirements-lock.txt itself must contain only exact `name==version` pins.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements-lock.txt"
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
PIP_LINE = re.compile(r"pip3?\s+install\s+(.*)")
SAFE_ONLY = {"--upgrade", "-U", "--quiet", "-q", "--no-cache-dir", "--break-system-packages"}


def pip_commands():
    for path in WORKFLOWS:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = PIP_LINE.search(line.split("#", 1)[0])
            if match:
                yield path.name, number, match.group(1).strip()


class DependencyPinsTest(unittest.TestCase):
    def test_lock_file_has_only_exact_pins(self):
        self.assertTrue(LOCK.exists(), "requirements-lock.txt is missing")
        entries = [l.strip() for l in LOCK.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
        self.assertGreater(len(entries), 5)
        for entry in entries:
            self.assertRegex(entry, r"^[A-Za-z0-9_.\-\[\]]+==[A-Za-z0-9_.!+\-]+$", entry)

    def test_every_workflow_pip_install_is_pinned(self):
        problems = []
        for name, number, args in pip_commands():
            tokens = [t for t in args.split() if t != "\\"]
            if tokens and all(t in SAFE_ONLY or t in ("pip", "setuptools", "wheel") for t in tokens):
                continue  # only upgrading pip itself
            constrained = "-c" in tokens or "--constraint" in tokens or any(t.startswith("--constraint=") for t in tokens)
            if constrained:
                continue
            uses_file = "-r" in tokens or "--requirement" in tokens
            if uses_file:
                problems.append(f"{name}:{number} installs a requirements file without -c requirements-lock.txt")
                continue
            packages = [t for t in tokens if not t.startswith("-") and not t.startswith("$") and not t.startswith("./") and t != "."]
            problems += [f"{name}:{number} package '{p}' is not pinned with ==" for p in packages if "==" not in p]
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
