from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from simmgr import migrations
from simmgr import registry as reg
from simmgr.registry_schema import SCHEMA_VERSION


def test_a_new_database_is_created_at_the_current_version(tmp_path: Path) -> None:
    db = tmp_path / "r.sqlite"
    reg.initialize(db)
    with reg.connect(db) as conn:
        assert migrations.current_version(conn) == SCHEMA_VERSION
        assert reg.row(conn, "SELECT value FROM registry_metadata WHERE key = 'schema_version'")["value"] == str(SCHEMA_VERSION)
    reg.initialize(db)  # idempotent


def test_connect_does_not_create_tables_in_an_empty_file(tmp_path: Path) -> None:
    with reg.connect(tmp_path / "typo.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0


@pytest.mark.parametrize("version", [0, 1, 2])
def test_legacy_flat_registries_are_refused_not_migrated(tmp_path: Path, version: int) -> None:
    db = tmp_path / "old.sqlite"
    raw = sqlite3.connect(db)
    raw.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY)")
    raw.execute(f"PRAGMA user_version = {version}")
    raw.commit()
    raw.close()
    with pytest.raises(migrations.LegacyRegistryError, match="not migrated"):
        reg.connect(db)


def test_a_newer_registry_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "new.sqlite"
    reg.initialize(db)
    raw = sqlite3.connect(db)
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    raw.commit()
    raw.close()
    with pytest.raises(migrations.RegistryVersionError, match="newer"):
        reg.connect(db)


def test_migration_steps_run_in_order_and_stamp_each_version(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "r.sqlite"
    reg.initialize(db)
    calls: list[int] = []

    def step3(conn):
        calls.append(3)
        conn.execute("ALTER TABLE plans ADD COLUMN note3 TEXT")

    def step4(conn):
        calls.append(4)
        conn.execute("ALTER TABLE plans ADD COLUMN note4 TEXT")

    monkeypatch.setattr(migrations, "MIGRATIONS", {3: step3, 4: step4})
    monkeypatch.setattr(migrations, "SCHEMA_VERSION", 5)
    with reg.connect(db) as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(plans)")}
        assert migrations.current_version(conn) == 5
    assert calls == [3, 4] and {"note3", "note4"} <= columns
    with reg.connect(db):  # already current: nothing runs again
        pass
    assert calls == [3, 4]


def test_a_missing_step_is_an_error(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "r.sqlite"
    reg.initialize(db)
    monkeypatch.setattr(migrations, "SCHEMA_VERSION", 4)
    with pytest.raises(migrations.RegistryVersionError, match="no migration from registry schema 3"):
        reg.connect(db)
