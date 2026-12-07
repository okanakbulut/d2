# pyright: basic
"""One query that opens a record and everything its page draws, built entirely from the builder.

The shape is a whole-page read: one row, and every section a JSON sub-select
correlated to it -- grouped grants, counts, ids mined from a JSON document,
joins, an object aggregate, nested arrays, an EXISTS and a self-join over ids
another table's JSON names. Nothing in it is written as SQL.
"""

import typing
from typing import Any

import asyncpg
import msgspec
import pytest

from d2 import AsyncConnection, Case, Field, Json, PrimaryKey, Rows, Table, TableMeta, Value
from tests.integration.conftest import PG_DSN


class CvUsers(Table):
    __meta__ = TableMeta(table="cv_users", schema="public")
    id: PrimaryKey[int]
    name: Field[str]


class CvProjects(Table):
    __meta__ = TableMeta(table="cv_projects", schema="public")
    id: PrimaryKey[int]
    team_id: Field[int]
    owner_id: Field[int]
    number: Field[str]
    name: Field[str]
    data: Field[dict[str, Any]]
    deleted: Field[bool]


class CvTasks(Table):
    __meta__ = TableMeta(table="cv_tasks", schema="public")
    id: PrimaryKey[int]
    project_id: Field[int]
    done: Field[bool]


class CvTags(Table):
    __meta__ = TableMeta(table="cv_tags", schema="public")
    id: PrimaryKey[int]
    project_id: Field[int]
    slot: Field[str]
    value: Field[str]


class CvGrants(Table):
    __meta__ = TableMeta(table="cv_grants", schema="public")
    id: PrimaryKey[int]
    user_id: Field[int]
    project_id: Field[int]
    permission: Field[str]
    scope: Field[int]


class CvChecks(Table):
    __meta__ = TableMeta(table="cv_checks", schema="public")
    id: PrimaryKey[int]
    project_id: Field[int]
    hits: Field[list[dict[str, Any]]]


class CvRules(Table):
    __meta__ = TableMeta(table="cv_rules", schema="public")
    id: PrimaryKey[int]
    team_id: Field[int]
    key: Field[str]


class CvVersions(Table):
    __meta__ = TableMeta(table="cv_versions", schema="public")
    id: PrimaryKey[int]
    rule_id: Field[int]
    n: Field[int]


class Named(msgspec.Struct):
    id: int
    name: str


class Grant(msgspec.Struct):
    permission: str
    scope: int


class Member(msgspec.Struct):
    name: str
    permission: str


class Version(msgspec.Struct):
    n: int


class Rule(msgspec.Struct):
    key: str
    versions: list[Version]


class Project(msgspec.Struct):
    id: int
    number: str


class Page(msgspec.Struct):
    project: Project
    grants: list[Grant]
    open_tasks: int
    users: list[Named]
    members: list[Member]
    labels: dict[str, str] | None
    watching: bool
    rules: list[Rule]
    hidden: list[int]


DDL = [
    "CREATE TABLE public.cv_users (id BIGINT PRIMARY KEY, name TEXT NOT NULL)",
    "CREATE TABLE public.cv_projects (id BIGINT PRIMARY KEY, team_id BIGINT NOT NULL, owner_id BIGINT NOT NULL,"
    " number TEXT NOT NULL, name TEXT NOT NULL, data JSONB NOT NULL, deleted BOOLEAN NOT NULL)",
    "CREATE TABLE public.cv_tasks (id BIGINT PRIMARY KEY, project_id BIGINT NOT NULL, done BOOLEAN NOT NULL)",
    "CREATE TABLE public.cv_tags (id BIGINT PRIMARY KEY, project_id BIGINT NOT NULL, slot TEXT NOT NULL, value TEXT NOT NULL)",
    "CREATE TABLE public.cv_grants (id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, project_id BIGINT NOT NULL,"
    " permission TEXT NOT NULL, scope INT NOT NULL)",
    "CREATE TABLE public.cv_checks (id BIGINT PRIMARY KEY, project_id BIGINT NOT NULL, hits JSONB NOT NULL)",
    "CREATE TABLE public.cv_rules (id BIGINT PRIMARY KEY, team_id BIGINT NOT NULL, key TEXT NOT NULL)",
    "CREATE TABLE public.cv_versions (id BIGINT PRIMARY KEY, rule_id BIGINT NOT NULL, n INT NOT NULL)",
]
TABLES = "public.cv_users, public.cv_projects, public.cv_tasks, public.cv_tags, public.cv_grants, public.cv_checks, public.cv_rules, public.cv_versions"


@pytest.fixture
async def conn() -> typing.AsyncGenerator[AsyncConnection, None]:
    raw = typing.cast(asyncpg.Connection, await asyncpg.connect(PG_DSN))  # type: ignore[reportUnknownMemberType]
    encode = lambda v: msgspec.json.encode(v).decode()  # noqa: E731
    await raw.set_type_codec("jsonb", encoder=encode, decoder=msgspec.json.decode, schema="pg_catalog")
    await raw.execute(f"DROP TABLE IF EXISTS {TABLES}")
    for ddl in DDL:
        await raw.execute(ddl)
    c = AsyncConnection(raw)
    await c.execute(CvUsers.insert([{"id": 1, "name": "ann"}, {"id": 2, "name": "bo"}, {"id": 3, "name": "cy"}]))
    await c.execute(
        CvProjects.insert(
            [
                # The document names user 3 (twice), a fraction and a string: only the whole number 3 is an id.
                {"id": 1, "team_id": 7, "owner_id": 1, "number": "P-1", "name": "one",
                 "data": {"lead": 3, "nested": {"also": [3, 2.5]}, "label": "x"}, "deleted": False},
                {"id": 2, "team_id": 7, "owner_id": 2, "number": "P-2", "name": "two", "data": {}, "deleted": False},
                {"id": 3, "team_id": 8, "owner_id": 2, "number": "P-3", "name": "three", "data": {}, "deleted": False},
            ]
        )
    )
    await c.execute(CvTasks.insert([{"id": 1, "project_id": 1, "done": False}, {"id": 2, "project_id": 1, "done": True}]))
    await c.execute(CvTags.insert([{"id": 1, "project_id": 1, "slot": "region", "value": "high"}]))
    await c.execute(
        CvGrants.insert(
            [
                {"id": 1, "user_id": 2, "project_id": 1, "permission": "edit", "scope": 2},
                {"id": 2, "user_id": 2, "project_id": 1, "permission": "edit", "scope": 1},
                {"id": 3, "user_id": 2, "project_id": 1, "permission": "view", "scope": 3},
            ]
        )
    )
    await c.execute(CvChecks.insert([{"id": 1, "project_id": 1, "hits": [{"project_id": 2}, {"project_id": 3}]}]))
    await c.execute(CvRules.insert([{"id": 1, "team_id": 7, "key": "reminder"}]))
    await c.execute(CvVersions.insert([{"id": 1, "rule_id": 1, "n": 2}, {"id": 2, "rule_id": 1, "n": 1}]))
    yield c
    await raw.execute(f"DROP TABLE {TABLES}")
    await raw.close()


def rows(query: Any, alias: str) -> Any:
    """The rows of ``query`` as a JSON array, ``[]`` for none."""
    x = query.aliased(alias)
    return x.select(x.to_json().json_agg()).as_scalar().coalesce(Json.array())


def page(number: str, reader: int, owner: bool, team: int) -> Any:
    P = CvProjects
    other = CvProjects.aliased("o")
    v = P.data.path_query('strict $.** ? (@.type() == "number" && @ == @.floor() && @ >= 1)').aliased("v")
    numbers = v.select(v.value.cast(int)).distinct().as_array()
    h = CvChecks.hits.elements().aliased("h")
    hit_ids = CvChecks.select(h.value["project_id"].text().cast(int)).cross_join(h).where(CvChecks.project_id == P.id)
    grants = (
        CvGrants.select(CvGrants.permission, CvGrants.scope.min().aliased("scope"))
        .where((CvGrants.user_id == reader) & (CvGrants.project_id == P.id))
        .group_by(CvGrants.permission)
        .order_by(CvGrants.permission)
    )
    versions = CvVersions.select(CvVersions.n).where(CvVersions.rule_id == CvRules.id).order_by(CvVersions.n)
    view = Json.object(
        project=P.to_json(binary=True),
        grants=Case.when(Value(owner), Json.array()).otherwise(rows(grants, "g")),
        open_tasks=CvTasks.select(Rows.count()).where((CvTasks.project_id == P.id) & ~CvTasks.done).as_scalar(),
        users=rows(
            CvUsers.select(CvUsers.id, CvUsers.name)
            .where((CvUsers.id == P.owner_id) | CvUsers.id.isin(numbers))
            .order_by(CvUsers.id),
            "u",
        ),
        members=rows(
            CvGrants.select(CvUsers.name, CvGrants.permission)
            .join(CvUsers, on=CvUsers.id == CvGrants.user_id)
            .where(CvGrants.project_id == P.id)
            .order_by(CvGrants.id),
            "mb",
        ),
        labels=CvTags.select(CvTags.slot.object_agg(CvTags.value)).where(CvTags.project_id == P.id).as_scalar(),
        watching=CvGrants.select(CvGrants.id).where((CvGrants.project_id == P.id) & (CvGrants.user_id == reader)).exists(),
        rules=rows(
            CvRules.select(CvRules.key, rows(versions, "dv").aliased("versions")).where(CvRules.team_id == P.team_id),
            "r",
        ),
        hidden=Case.when(Value(owner), Json.array()).otherwise(
            other.select(other.id.json_agg(order_by=other.id))
            .where(other.id.isin(hit_ids.as_array()) & (other.team_id != team))
            .as_scalar()
            .coalesce(Json.array())
        ),
    )
    return P.select(view.cast(str).aliased("view")).where((P.number == number) & ~P.deleted)


@pytest.mark.asyncio(loop_scope="session")
async def test_a_whole_page_in_one_built_query(conn: AsyncConnection) -> None:
    text = await conn.fetchval(page("P-1", reader=2, owner=False, team=7))
    got = msgspec.json.decode(text, type=Page)

    assert got.project == Project(1, "P-1")
    assert got.grants == [Grant("edit", 1), Grant("view", 3)]
    assert got.open_tasks == 1
    assert got.users == [Named(1, "ann"), Named(3, "cy")]
    assert got.members == [Member("bo", "edit"), Member("bo", "edit"), Member("bo", "view")]
    assert got.labels == {"region": "high"}
    assert got.watching is True
    assert got.rules == [Rule("reminder", [Version(1), Version(2)])]
    assert got.hidden == [3]


@pytest.mark.asyncio(loop_scope="session")
async def test_an_owner_sees_no_grants_and_no_walls(conn: AsyncConnection) -> None:
    text = await conn.fetchval(page("P-2", reader=1, owner=True, team=7))
    got = msgspec.json.decode(text, type=Page)

    assert (got.grants, got.hidden, got.open_tasks, got.labels, got.watching, got.rules[0].key) == ([], [], 0, None, False, "reminder")
    assert got.users == [Named(2, "bo")]
