# pyright: basic
"""A squashed migration runs on an empty database and is adopted by one that applied what it replaces."""

from pathlib import Path
from typing import Any

import pytest

from d2 import AsyncpgDriver
from d2.migrations.runner import MigrationRunner


def _create(name: str, table: str) -> str:
    return f'''
from d2.migrations import Migration
from d2.migrations.operations import CreateTable, ColumnDef


class Migration(Migration):
    name = "{name}"
    operations = [
        CreateTable(
            table="{table}",
            schema="public",
            columns={{"id": ColumnDef(type="BIGSERIAL", nullable=False, primary_key=True)}},
        ),
    ]
'''


SQUASH = '''
from d2.migrations import Migration
from d2.migrations.operations import CreateTable, ColumnDef


class Migration(Migration):
    name = "0003_squash"
    replaces = ["0001_first", "0002_second"]
    operations = [
        CreateTable(
            table="d2_sq_first",
            schema="public",
            columns={"id": ColumnDef(type="BIGSERIAL", nullable=False, primary_key=True)},
        ),
        CreateTable(
            table="d2_sq_second",
            schema="public",
            columns={"id": ColumnDef(type="BIGSERIAL", nullable=False, primary_key=True)},
        ),
    ]
'''


async def _clean(pg_conn: Any) -> None:
    await pg_conn.execute("DROP TABLE IF EXISTS public.d2_sq_first, public.d2_sq_second, public.d2_migrations")


def _old_chain(path: Path) -> None:
    (path / "0001_first.py").write_text(_create("0001_first", "d2_sq_first"))
    (path / "0002_second.py").write_text(_create("0002_second", "d2_sq_second"))


async def _tables(pg_conn: Any) -> set[str]:
    rows = await pg_conn.fetch(
        "SELECT table_name FROM information_schema.tables WHERE table_name IN ('d2_sq_first', 'd2_sq_second')"
    )
    return {r["table_name"] for r in rows}


@pytest.mark.asyncio(loop_scope="session")
async def test_an_empty_database_runs_the_squash_and_not_what_it_replaces(pg_conn: Any, tmp_path: Path) -> None:
    await _clean(pg_conn)
    _old_chain(tmp_path)
    (tmp_path / "0003_squash.py").write_text(SQUASH)
    runner = MigrationRunner(conn=AsyncpgDriver(pg_conn), migrations_dir=str(tmp_path))

    assert await runner.pending() == ["0003_squash"]
    assert await runner.apply() == ["0003_squash"]

    assert await runner.applied() == ["0003_squash"]
    assert await _tables(pg_conn) == {"d2_sq_first", "d2_sq_second"}


@pytest.mark.asyncio(loop_scope="session")
async def test_a_database_that_applied_everything_replaced_adopts_the_squash_without_running_it(
    pg_conn: Any, tmp_path: Path
) -> None:
    await _clean(pg_conn)
    _old_chain(tmp_path)
    runner = MigrationRunner(conn=AsyncpgDriver(pg_conn), migrations_dir=str(tmp_path))
    await runner.apply()
    (tmp_path / "0003_squash.py").write_text(SQUASH)

    assert await runner.apply() == ["0003_squash"]

    assert await runner.applied() == ["0003_squash"]
    assert await runner.pending() == []


@pytest.mark.asyncio(loop_scope="session")
async def test_a_database_that_applied_part_of_what_is_replaced_is_refused(pg_conn: Any, tmp_path: Path) -> None:
    await _clean(pg_conn)
    (tmp_path / "0001_first.py").write_text(_create("0001_first", "d2_sq_first"))
    runner = MigrationRunner(conn=AsyncpgDriver(pg_conn), migrations_dir=str(tmp_path))
    await runner.apply()
    (tmp_path / "0003_squash.py").write_text(SQUASH)

    with pytest.raises(RuntimeError, match="0002_second"):
        await runner.apply()

    assert await runner.applied() == ["0001_first"]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_squash_whose_replaced_files_are_gone_still_adopts(pg_conn: Any, tmp_path: Path) -> None:
    await _clean(pg_conn)
    _old_chain(tmp_path)
    runner = MigrationRunner(conn=AsyncpgDriver(pg_conn), migrations_dir=str(tmp_path))
    await runner.apply()
    (tmp_path / "0001_first.py").unlink()
    (tmp_path / "0002_second.py").unlink()
    (tmp_path / "0003_squash.py").write_text(SQUASH)

    assert await runner.apply() == ["0003_squash"]
    assert await runner.applied() == ["0003_squash"]
