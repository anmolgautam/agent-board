"""Print "true" if a change touches only documentation that no test reads, else "false".

Usage: ci_docs_only.py BASE HEAD

CI skips the tests and builds for such a change. Many Markdown files are read by the
tests or shipped in the package (README.md, CHANGELOG.md, docs/guide.md, the skill),
so only the paths below count as documentation. Anything else, and any change the
script cannot list, counts as code, because running tests by mistake costs only time.
"""

from fnmatch import fnmatchcase
import subprocess
import sys


DOCS_ONLY = ("docs/*", "CONTRIBUTING.md", "SECURITY.md", ".github/ISSUE_TEMPLATE/*", ".github/CODEOWNERS")
# Tests read these, so a change to one runs the tests even though DOCS_ONLY matches it.
READ_BY_TESTS = ("docs/guide.md",)


def is_docs(path: str) -> bool:
    if path in READ_BY_TESTS:
        return False
    return any(fnmatchcase(path, pattern) for pattern in DOCS_ONLY)


def changed_files(base: str, head: str) -> list[str]:
    # Three dots: what HEAD changed since it left BASE, not what BASE gained since.
    output = subprocess.check_output(["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"], text=True)
    return output.splitlines()


def main(args: list[str]) -> int:
    if len(args) != 2:
        print("usage: ci_docs_only.py BASE HEAD", file=sys.stderr)
        return 2
    try:
        files = changed_files(*args)
    except subprocess.CalledProcessError:
        print("false")
        return 0
    for path in files:
        print(("docs " if is_docs(path) else "code ") + path, file=sys.stderr)
    print("true" if files and all(is_docs(path) for path in files) else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
