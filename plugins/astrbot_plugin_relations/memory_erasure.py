"""Coordinated local erasure for personal state in state.db.

Covers only personal memory/state tables. Global or shared configuration-like
state (life_state, world readings, books, companion pairing/cutoffs) is kept.
All table names are fixed constants; every delete checks sqlite_master first so
older/partial databases do not fail or get new empty tables created.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

# person-keyed tables: (table, column)
PERSON_TABLES = (
    ("emotion", "person_qq"),
    ("contact_preferences", "person"),
)

# scope-keyed tables: (table, column, also_delete_derived 'scope::...' keys)
SCOPE_TABLES = (
    ("short_state", "conversation_id", False),
    ("conversation_focus", "scope", True),
    ("proactive_share_receipts", "scope", False),
    ("unified_deliveries", "scope", False),
)

# Tables that belong to personal memory/state. companion_erased_sources is the
# anti-replay tombstone table: erase_person keeps old-source tombstones, while
# erase_all (full reset) removes them too.
ERASE_ALL_TABLES = (
    "companion_observations",
    "companion_withdrawals",
    "companion_erased_sources",
    "short_state",
    "emotion",
    "conversation_focus",
    "contact_preferences",
    "proactive_share_receipts",
    "unified_deliveries",
)

# Deliberately retained by erase_all: life_state, world_*, books (separate DB),
# companion_pairs/companion_cutoffs (identity binding), world_spoiler_preferences.


def _zero_counts():
    return {name: 0 for name in ERASE_ALL_TABLES}


def _table_exists(conn, table: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone())


def _delete_person(conn, table: str, column: str, person: str) -> int:
    if not _table_exists(conn, table):
        return 0
    return int(conn.execute(
        f"DELETE FROM {table} WHERE {column}=?", (person,)).rowcount or 0)


def _delete_scopes(conn, table: str, column: str, scopes, prefixes,
                   *, derived: bool = False) -> int:
    if not _table_exists(conn, table):
        return 0
    clauses, args = [], []
    for scope in scopes:
        if derived:
            # conversation_focus also stores keys like "<scope>::expression_image".
            clauses.append(f"({column}=? OR substr({column},1,?)=?)")
            args.extend((scope, len(scope) + 2, scope + "::"))
        else:
            clauses.append(f"{column}=?")
            args.append(scope)
    for prefix in prefixes:
        # Prefixes are verified webchat account prefixes (caller-supplied);
        # substr avoids LIKE wildcard issues from '_' in xiaochuang_ accounts.
        clauses.append(f"substr({column},1,?)=?")
        args.extend((len(prefix), prefix))
    if not clauses:
        return 0
    return int(conn.execute(
        f"DELETE FROM {table} WHERE " + " OR ".join(clauses), args).rowcount or 0)


def _delete_all(conn, table: str) -> int:
    if not _table_exists(conn, table):
        return 0
    return int(conn.execute(f"DELETE FROM {table}").rowcount or 0)


def erase_user(state_db, person: str, umo: str, *, companion=None,
               scopes=(), scope_prefixes=()):
    """Erase one person's rows from state.db; keep other people's rows intact.

    person: verified QQ/person key (plain); umo: current private conversation.
    scopes / scope_prefixes: additional exact scopes and verified webchat account
    prefixes (ending with '!') belonging to this person.
    companion: optional CompanionState instance; when omitted and companion
    tables exist, one is created lazily so old-source anti-replay tombstones are
    still written. Missing tables are skipped without creating them.
    Returns per-table deleted counts plus tombstones_added and total.
    """
    person = str(person or "").strip()
    umo = str(umo or "").strip()
    if not person or not umo:
        raise ValueError("person and umo are required for erase_user")
    path = Path(state_db)
    counts = _zero_counts()
    counts["tombstones_added"] = 0

    companion_tables = False
    if path.exists():
        try:
            with closing(sqlite3.connect(str(path))) as probe:
                companion_tables = _table_exists(probe, "companion_observations")
        except sqlite3.Error:
            companion_tables = False

    comp = companion
    if comp is None and companion_tables:
        try:
            try:
                from .companion_state import CompanionState
            except ImportError:
                from companion_state import CompanionState
            comp = CompanionState(path)
        except Exception as exc:
            raise RuntimeError("companion erase unavailable") from exc
    if comp is not None:
        erased = comp.erase_person(person)
        counts["companion_observations"] = int(erased.get("observations", 0))
        counts["companion_withdrawals"] = int(erased.get("withdrawals", 0))
        counts["tombstones_added"] = int(erased.get("tombstones", 0))

    if not path.exists():
        counts["total"] = sum(counts[name] for name in ERASE_ALL_TABLES)
        return counts

    target_scopes = []
    for value in (umo, *(scopes or ())):
        if isinstance(value, str) and value.strip() and value.strip() not in target_scopes:
            target_scopes.append(value.strip())
    prefixes = []
    for value in (scope_prefixes or ()):
        if isinstance(value, str) and value.strip() and value.strip() not in prefixes:
            prefixes.append(value.strip())

    with closing(sqlite3.connect(str(path))) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            for table, column in PERSON_TABLES:
                counts[table] = _delete_person(db, table, column, person)
            for table, column, derived in SCOPE_TABLES:
                counts[table] = _delete_scopes(
                    db, table, column, target_scopes, prefixes, derived=derived)
    counts["total"] = sum(counts[name] for name in ERASE_ALL_TABLES)
    return counts


def erase_all(state_db):
    """Erase all personal memory/state tables in state.db (full reset).

    Retains life_state, world/books data, companion pairing/cutoffs and
    world_spoiler_preferences; removes companion_erased_sources as well.
    Missing tables are skipped. Returns per-table deleted counts and total.
    """
    path = Path(state_db)
    counts = _zero_counts()
    if not path.exists():
        counts["total"] = 0
        return counts
    with closing(sqlite3.connect(str(path))) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            for table in ERASE_ALL_TABLES:
                counts[table] = _delete_all(db, table)
    counts["total"] = sum(counts[name] for name in ERASE_ALL_TABLES)
    return counts
