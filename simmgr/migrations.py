"""The one migration module: how a registry gets to the current schema version.

* A new, empty database is created at :data:`~simmgr.registry_schema.SCHEMA_VERSION`.
* A database already at the current version is left alone.
* A database at an older version is upgraded step by step through :data:`MIGRATIONS`, a
  table of ``from_version -> function(conn)``; each function performs one step and the
  runner records the new version. There is no step yet: schema 3 is the first version of
  the graph registry.
* Schemas 1 and 2 (the flat ``runs`` / ``param_sets`` registry) are not migrated: the
  rewrite deliberately keeps no backwards compatibility, and a flat run has no sensible
  content address. Opening one raises :class:`LegacyRegistryError` instead of guessing.
* A database newer than this code is refused.

``PRAGMA user_version`` is the authority; ``registry_metadata.schema_version`` mirrors it
for readers that cannot run pragmas.
"""

from __future__ import annotations

import sqlite3
from typing import Callable

from .registry_schema import SCHEMA_SQL, SCHEMA_VERSION


class RegistryVersionError(RuntimeError):
    """The registry's schema version cannot be used by this code."""


class LegacyRegistryError(RegistryVersionError):
    """The registry predates schema 3 and is not migrated."""


Migration = Callable[[sqlite3.Connection], None]

MIGRATIONS: dict[int, Migration] = {}
"""``{from_version: step}``; each step brings the database from ``from_version`` to ``from_version + 1``."""

FIRST_GRAPH_VERSION = 3


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _has_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone() is not None


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    _stamp(conn, SCHEMA_VERSION)


def ensure_current(conn: sqlite3.Connection, create: bool = False) -> int:
    """Bring ``conn``'s database to the current schema; return the version found on entry.

    An empty database is created only when ``create`` is true (the init path); otherwise it is
    left empty so a path typo does not produce a silently empty registry.
    """
    version = current_version(conn)
    if version == 0 and not _has_tables(conn):
        if create:
            create_schema(conn)
        return 0
    if version == 0 or version < FIRST_GRAPH_VERSION:
        raise LegacyRegistryError(
            f"this registry is schema {version or 'legacy'}, which predates the node graph (schema "
            f"{FIRST_GRAPH_VERSION}) and is not migrated; initialize a new project registry"
        )
    if version > SCHEMA_VERSION:
        raise RegistryVersionError(f"registry schema {version} is newer than this simmgr ({SCHEMA_VERSION})")
    found = version
    while version < SCHEMA_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise RegistryVersionError(f"no migration from registry schema {version}")
        step(conn)
        version += 1
        _stamp(conn, version)
    return found


def _stamp(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(f"PRAGMA user_version = {int(version)}")
    conn.execute(
        "INSERT INTO registry_metadata(key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(version),),
    )
    conn.commit()
