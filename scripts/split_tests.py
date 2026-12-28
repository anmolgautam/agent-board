"""Print the test files of one part of a split test run, one per line.

Usage: split_tests.py PART PARTS

Every test file under tests/ lands in exactly one part. Files are balanced by the
seconds recorded in test_timings.json; a file without a record still runs and is
counted as a typical one. Every machine computes the same split from the same checkout.
"""

import json
from pathlib import Path
from statistics import median
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_files() -> list[str]:
    """Return the files pytest collects from tests/ by its default name patterns."""
    found = {*ROOT.glob("tests/**/test_*.py"), *ROOT.glob("tests/**/*_test.py")}
    return sorted(path.relative_to(ROOT).as_posix() for path in found)


def recorded_times() -> dict[str, float]:
    """Return measured seconds by test file. A stale or missing entry only unbalances parts."""
    times: dict[str, float] = json.loads((ROOT / "scripts/test_timings.json").read_text())
    return times


def split(files: list[str], parts: int, times: dict[str, float]) -> list[list[str]]:
    """Give each file, slowest first, to the part with the least time so far."""
    typical = median(times.values()) if times else 1.0
    result: list[list[str]] = [[] for _ in range(parts)]
    totals = [0.0] * parts
    for name in sorted(files, key=lambda name: (-times.get(name, typical), name)):
        lightest = totals.index(min(totals))
        result[lightest].append(name)
        totals[lightest] += times.get(name, typical)
    return [sorted(part) for part in result]


def main(args: list[str]) -> int:
    try:
        part, parts = (int(arg) for arg in args)
    except ValueError:
        print("usage: split_tests.py PART PARTS", file=sys.stderr)
        return 2
    if not 1 <= part <= parts:
        print(f"PART must be from 1 to PARTS, got {part} of {parts}", file=sys.stderr)
        return 2
    chosen = split(test_files(), parts, recorded_times())[part - 1]
    if not chosen:
        # pytest without file names would run the whole suite.
        print(f"part {part} of {parts} has no test files", file=sys.stderr)
        return 1
    print("\n".join(chosen))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
