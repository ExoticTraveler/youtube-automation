"""Run the deterministic matcher suite and reject empty discovery."""
from pathlib import Path
import sys
import unittest

if __name__ == "__main__":
    tests = Path(__file__).resolve().parent
    sys.path.insert(0, str(tests.parent))
    pattern = sys.argv[1] if len(sys.argv) > 1 else "test_broll_match.py"
    suite = unittest.defaultTestLoader.discover(str(tests), pattern=pattern)
    if not suite.countTestCases():
        raise SystemExit(f"No tests discovered for {pattern}")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
