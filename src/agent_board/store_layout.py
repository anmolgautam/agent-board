"""Compare the structure of a board file with the one its version must have."""

from collections import Counter
from contextlib import closing
from functools import cache
import re
import sqlite3

from .agent_kinds import tool_slug

# Quoted text and comments are one piece each. SQLite's own white space is a piece too, and is dropped.
_PIECE = re.compile(
    r"""[ \t\n\f\r]+ | --[^\n]* | /\*.*?\*/
      | [xX]?'(?:[^']|'')*' | "(?:[^"]|"")*" | `(?:[^`]|``)*` | \[[^\]]*\]
      | \.?[0-9](?:[eE][+-]|[A-Za-z0-9_.])* | [A-Za-z0-9_$\x80-\U0010ffff]+
      | ->>? | \|\| | << | >> | [<>=!]= | <> | .""",
    re.DOTALL | re.VERBOSE,
)


def _words(sql: str) -> list[str]:
    """Split SQL into words, signs, quoted texts and comments, so that only the space between them is ignored."""
    return [piece for piece in _PIECE.findall(sql) if piece.strip(" \t\n\f\r")]


def _describe(db: sqlite3.Connection, exact: tuple[str, ...]) -> dict[str, object]:
    """Describe the structure of a file, by the name of each object.

    The saved text of a table is compared only for the tables in ``exact``, because a healthy old file has
    other text than a fresh one. For the rest this cannot see what stands only in that text: a changed
    ``CHECK``, a missing ``AUTOINCREMENT``, ``STRICT``, a deferred reference, or a collation that no unique
    index uses. Plain indexes are left out, since they only change speed.
    """
    found: dict[str, object] = {}
    for kind, table in db.execute(
        "SELECT type,name FROM sqlite_schema WHERE type IN ('table','view') AND substr(name,1,7)<>'sqlite_'"
    ).fetchall():
        found[f"{kind} {table}"] = kind
        for name, *facts in db.execute("SELECT name,cid,type,[notnull],dflt_value,pk,hidden FROM pragma_table_xinfo(?)", (table,)):
            found[f"column {table}.{name}"] = facts
        references: dict[int, list[object]] = {}
        for number, *facts in db.execute(
            "SELECT id,seq,[table],[from],[to],on_update,on_delete,[match] FROM pragma_foreign_key_list(?) ORDER BY id,seq", (table,),
        ):
            references.setdefault(number, []).append(tuple(facts))
        found[f"references {table}"] = Counter(map(tuple, references.values()))
        automatic: Counter[object] = Counter()
        for name, origin, partial, text in db.execute(
            """SELECT i.name,i.origin,i.partial,s.sql FROM pragma_index_list(?) AS i
               JOIN sqlite_schema AS s ON s.type='index' AND s.name=i.name WHERE i.[unique]=1""", (table,),
        ).fetchall():
            columns = tuple(tuple(row) for row in db.execute("SELECT seqno,cid,name,[desc],coll,key FROM pragma_index_xinfo(?)", (name,)))
            if name.startswith("sqlite_autoindex_"):
                automatic[origin, columns] += 1
            else:
                # The pragmas say only that a condition exists, so the text of a partial index is compared.
                found[f"index {name}"] = (table, columns, _words(text) if partial else None)
        found[f"unique keys {table}"] = automatic
    for name, table, text in db.execute("SELECT name,tbl_name,sql FROM sqlite_schema WHERE type='trigger'"):
        found[f"trigger {name}"] = (table, _words(text))
    for table in exact:
        row = db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone()
        found[f"text {table}"] = _words(row[0]) if row else None
    return found


@cache
def _expected(statements: tuple[str, ...], exact: tuple[str, ...]) -> dict[str, object]:
    """Describe what these statements build. The answer is kept, so only the first check of a process pays for it."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.create_function("tool_slug", 1, tool_slug, deterministic=True)
        for statement in statements:
            db.execute(statement)
        return _describe(db, exact)


def differences(db: sqlite3.Connection, statements: tuple[str, ...], exact: tuple[str, ...] = ()) -> list[str]:
    """Name every object that differs from what these statements build. The answer never holds a row."""
    found, wanted = _describe(db, exact), _expected(statements, exact)
    return sorted(name for name in found.keys() | wanted.keys() if found.get(name) != wanted.get(name))
