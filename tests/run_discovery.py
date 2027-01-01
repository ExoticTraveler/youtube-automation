"""Run each requested discovery pattern and fail if any discovers no tests."""
import sys
import unittest
from pathlib import Path


def main(patterns):
    if not patterns:
        print("Provide at least one unittest discovery pattern.", file=sys.stderr)
        return 2
    tests = Path(__file__).resolve().parent
    ok = True
    for pattern in patterns:
        suite = unittest.TestLoader().discover(str(tests), pattern=pattern)
        if not suite.countTestCases():
            print(f"No tests discovered for {pattern}", file=sys.stderr)
            ok = False
            continue
        ok = unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() and ok
    return int(not ok)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main(sys.argv[1:]))
