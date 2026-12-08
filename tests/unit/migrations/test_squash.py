"""`squash`: one migration building, from nothing, the schema the whole chain builds."""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from d2.migrations.__main__ import cmd_check, cmd_make, cmd_squash
from d2.migrations.replay import load_migration, replay_migrations

MODELS_V1 = """
from d2 import db
from d2.schema import Table, Field, PrimaryKey, Unique
from d2.model import field

class SqOrg(Table):
    id: PrimaryKey[int] = field(default=db.serial())
    slug: Unique[str]
"""

MODELS_V2 = """
from d2 import Table, Field, ForeignKey, PrimaryKey, Unique, db, field
from d2.model import IndexDef, TableMeta

class SqOrg(Table):
    __meta__ = TableMeta(table="sq_org", indexes=(IndexDef(columns=("name",), name="ix_sq_org_name"),))
    id: PrimaryKey[int] = field(default=db.serial())
    slug: Unique[str]
    name: Field[str | None]

class SqUser(Table):
    id: PrimaryKey[int] = field(default=db.serial())
    org_id: ForeignKey[SqOrg] = field(on_delete=db.CASCADE)
    email: Field[str]
"""

DATA = """
from d2.migrations import Migration
from d2.migrations.operations import RunSQL


class Migration(Migration):
    name = "0003_seed_orgs"
    operations = [RunSQL(sql="INSERT INTO sq_org (slug) VALUES ('a')", reverse_sql="DELETE FROM sq_org")]
"""


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Path]:
    """A project whose chain is two generated migrations and a data one."""
    (tmp_path / "pyproject.toml").write_text("[tool.d2]\n")
    (tmp_path / "migrations").mkdir()
    sys.path.insert(0, str(tmp_path))
    try:
        (tmp_path / "models.py").write_text(MODELS_V1)
        cmd_make(cwd=tmp_path)
        (tmp_path / "models.py").write_text(MODELS_V2)
        cmd_make(cwd=tmp_path)
        (tmp_path / "migrations" / "0003_seed_orgs.py").write_text(DATA)
        yield tmp_path
    finally:
        sys.path.remove(str(tmp_path))


def _chain(project: Path) -> list[Path]:
    return sorted((project / "migrations").glob("*.py"))


def test_squash_replaces_every_migration_of_the_chain(project: Path) -> None:
    chain = _chain(project)

    assert cmd_squash(cwd=project) == 0

    squash = load_migration(project / "migrations" / "0004_squash.py")
    assert squash.name == "0004_squash"
    assert squash.replaces == [p.stem for p in chain]
    assert squash.dependencies == []


def test_the_squash_alone_builds_the_schema_the_chain_builds(project: Path) -> None:
    chain = _chain(project)

    cmd_squash(cwd=project)

    assert replay_migrations([project / "migrations" / "0004_squash.py"]) == replay_migrations(chain)


def test_the_squash_builds_its_indexes_in_one_transaction(project: Path) -> None:
    cmd_squash(cwd=project)

    source = (project / "migrations" / "0004_squash.py").read_text()
    assert "ix_sq_org_name" in source
    assert "concurrent=True" not in source
    assert load_migration(project / "migrations" / "0004_squash.py").atomic is True


def test_squash_names_the_data_operations_it_does_not_carry_over(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    cmd_squash(cwd=project)

    out = capsys.readouterr().out
    assert "0003_seed_orgs" in out
    assert "RunSQL" in out
    assert "Wrote" in out


def test_replay_skips_what_a_squash_replaces(project: Path) -> None:
    chain = _chain(project)
    cmd_squash(cwd=project)

    assert replay_migrations(_chain(project)) == replay_migrations(chain)


def test_check_and_make_see_no_drift_while_the_squash_and_its_chain_coexist(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd_squash(cwd=project)
    capsys.readouterr()

    assert cmd_check(cwd=project) == 0
    assert cmd_make(cwd=project) == 0
    assert capsys.readouterr().out == "No changes detected.\n"


def test_squash_of_an_empty_chain_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.d2]\n")
    (tmp_path / "models.py").write_text("")
    (tmp_path / "migrations").mkdir()

    assert cmd_squash(cwd=tmp_path) == 1

    assert capsys.readouterr().out == "No migrations to squash.\n"
    assert list((tmp_path / "migrations").glob("*.py")) == []
