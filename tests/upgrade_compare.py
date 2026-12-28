"""Compare a board file with the backup its upgrade made, or show why the upgrade refused a file.

    python tests/upgrade_compare.py BACKUP UPGRADED
    python tests/upgrade_compare.py --layout FILE

The first form compares every row of every table in the backup: each old column by name, and ``rowid``.
It prints table names, row counts and "same" or "different". The second form prints the names of the
objects whose structure differs from a healthy file. Neither ever prints a row or a value, neither
writes to a board file, and both exit with 1 when they find a difference.
"""

import argparse
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src")]

from agent_board import store_layout, store_migrate, store_schema
from agent_board.errors import MigrationFailed

# The version whose layout the upgrade checks before it rebuilds the wake target table.
_CHECKED = 18


@dataclass(frozen=True, slots=True)
class Table:
    """The result for one table. A count is None where the file has no such table."""

    name: str
    before: int | None
    after: int | None
    same: bool


def _open(path: Path) -> sqlite3.Connection:
    """Open for reading only. A file with no live journal is opened alone, so no sidecar appears beside it."""
    journal = path.with_name(path.name + "-wal")
    mode = "mode=ro" if journal.exists() and journal.stat().st_size else "immutable=1"
    db = sqlite3.connect(f"{path.resolve().as_uri()}?{mode}", uri=True)
    # Text stays as raw bytes and is marked, so broken UTF-8 compares and a blob never equals a text.
    db.text_factory = lambda raw: ("text", raw)
    return db


def _names(db: sqlite3.Connection) -> set[str]:
    return {name.decode() for _, name in (row[0] for row in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND (substr(name,1,7)<>'sqlite_' OR name='sqlite_sequence')"
    ))}


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _columns(db: sqlite3.Connection, table: str) -> list[str]:
    return [row[0][1].decode() for row in db.execute("SELECT name FROM pragma_table_xinfo(?)", (table,))]


def _rows(db: sqlite3.Connection, table: str, columns: Sequence[str]) -> Iterator[list[object]]:
    names = ",".join(map(_quoted, columns))
    # SQLite writes its own counters again when they change, so their hidden order means nothing.
    key, order = ("0", _quoted("name")) if table == "sqlite_sequence" else ("rowid", "rowid")
    for row in db.execute(f"SELECT {key},{names} FROM {_quoted(table)} ORDER BY {order}"):
        # Python holds that 1 equals 1.0. The stored type is part of the value here.
        yield [(type(value), value) for value in row]


def _count(db: sqlite3.Connection, table: str) -> int:
    return int(db.execute(f"SELECT count(*) FROM {_quoted(table)}").fetchone()[0])


def compare(backup: Path, upgraded: Path) -> list[Table]:
    """Compare every table of the backup, and list the tables that only the upgraded file has."""
    with closing(_open(backup)) as old, closing(_open(upgraded)) as new:
        before, after = _names(old), _names(new)
        result = []
        for name in sorted(before | after):
            counts = (_count(old, name) if name in before else None, _count(new, name) if name in after else None)
            same = name not in before
            if name in before and name in after:
                columns = _columns(old, name)
                same = set(columns) <= set(_columns(new, name)) and all(
                    left == right for left, right in zip_longest(_rows(old, name, columns), _rows(new, name, columns))
                )
            result.append(Table(name, *counts, same))
        return result


def layout(path: Path) -> list[str]:
    """Name every object that differs from a healthy file, after the steps an older file runs first."""
    with closing(_open(path)) as source, closing(sqlite3.connect(":memory:")) as db:
        source.text_factory = str
        version = source.execute("PRAGMA user_version").fetchone()[0]
        if version >= store_schema.SCHEMA_VERSION:
            return store_layout.differences(source, store_schema.SCHEMA)
        source.backup(db)
        for step in range(version, _CHECKED):
            store_migrate._STEPS[step](db, 0.0)
        return store_layout.differences(db, store_schema.SCHEMA_V18)


def main(arguments: Sequence[str]) -> int:
    """Run one of the two forms and answer 0 when nothing differs."""
    parser = argparse.ArgumentParser(description="Compare an upgraded board file with its backup, or check a file's layout.")
    parser.add_argument("--layout", action="store_true", help="name the objects of FILE that differ from a healthy file")
    parser.add_argument("files", nargs="+", type=Path, metavar="FILE")
    options = parser.parse_args(arguments)
    if len(options.files) != (1 if options.layout else 2):
        parser.error("give one FILE with --layout, or BACKUP and UPGRADED")
    if options.layout:
        try:
            differences = layout(options.files[0])
        except (MigrationFailed, sqlite3.Error, KeyError) as error:
            # The text of a database error can quote a value.
            print(f"an earlier step refused this file: {getattr(error, 'details', {}).get('stage', type(error).__name__)}")
            return 1
        print("\n".join(differences) or "same layout")
        return int(bool(differences))
    tables = compare(*options.files)
    for table in tables:
        before, after = ("-" if count is None else count for count in (table.before, table.after))
        verdict = "new" if table.before is None else "same" if table.same else "different"
        print(f"{table.name}\t{before}\t{after}\t{verdict}")
    return int(not all(table.same for table in tables))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
