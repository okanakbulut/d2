# pyright: basic
"""jsonb access, JSON construction and aggregates against a live PostgreSQL: every parameter resolves and decodes."""

import typing
from typing import Any

import asyncpg
import msgspec
import pytest

from d2 import AsyncConnection, Field, Json, PrimaryKey, Rows, Table, TableMeta
from tests.integration.conftest import PG_DSN


class JsDocs(Table):
    __meta__ = TableMeta(table="js_docs", schema="public")
    id: PrimaryKey[int]
    kind: Field[str]
    data: Field[dict[str, Any]]


class Picked(msgspec.Struct):
    id: int
    region: str | None
    first: Any
    kind: str | None


class DocRow(msgspec.Struct):
    id: int
    kind: str
    data: dict[str, Any]


class Summary(msgspec.Struct):
    ids: list[int]
    by_kind: dict[str, int]
    rows: list[DocRow]
    tagged: int
    any_big: bool


@pytest.fixture
async def conn() -> typing.AsyncGenerator[AsyncConnection, None]:
    raw = typing.cast(asyncpg.Connection, await asyncpg.connect(PG_DSN))  # type: ignore[reportUnknownMemberType]
    encode = lambda v: msgspec.json.encode(v).decode()  # noqa: E731
    await raw.set_type_codec("jsonb", encoder=encode, decoder=msgspec.json.decode, schema="pg_catalog")
    await raw.execute("DROP TABLE IF EXISTS public.js_docs")
    await raw.execute("CREATE TABLE public.js_docs (id BIGINT PRIMARY KEY, kind TEXT NOT NULL, data JSONB NOT NULL)")
    c = AsyncConnection(raw)
    await c.execute(
        JsDocs.insert(
            [
                {"id": 1, "kind": "a", "data": {"region": "High", "tags": ["x", "y"], "n": 5}},
                {"id": 2, "kind": "b", "data": {"tags": ["z"], "role": {"id": 7}}},
            ]
        )
    )
    yield c
    await raw.execute("DROP TABLE public.js_docs")
    await raw.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_access_and_tests(conn: AsyncConnection) -> None:
    q = JsDocs.select(
        JsDocs.id,
        JsDocs.data["region"].text().aliased("region"),
        JsDocs.data["tags"][0].aliased("first"),
        JsDocs.data["n"].json_type().aliased("kind"),
    ).order_by(JsDocs.id)
    rows = await conn.fetch(q, list[Picked])
    assert [(r.id, r.region, r.first, r.kind) for r in rows] == [(1, "High", "x", "number"), (2, None, "z", None)]

    def ids(where: Any) -> Any:
        return conn.fetch(JsDocs.select(JsDocs.id).where(where).order_by(JsDocs.id), list[int])

    assert await conn.fetchval(JsDocs.select(JsDocs.id).where(JsDocs.data.has_key("region"))) == 1
    assert await conn.fetchval(JsDocs.select(JsDocs.id).where(~JsDocs.data.has_key("region"))) == 2
    assert await conn.fetchval(JsDocs.select(JsDocs.id).where(JsDocs.data.contains({"tags": ["z"]}))) == 2
    found = JsDocs.data.path_exists("$.** ? (@.id == $r)", vars=Json.object(r=7, binary=True))
    assert await conn.fetchval(JsDocs.select(JsDocs.id).where(found)) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_merge_and_without(conn: AsyncConnection) -> None:
    await conn.execute(JsDocs.update(data=JsDocs.data.merge(Json.object(n=9, binary=True)).without("tags")).where(JsDocs.id == 1))
    assert await conn.fetchval(JsDocs.select(JsDocs.data).where(JsDocs.id == 1)) == {"region": "High", "n": 9}


@pytest.mark.asyncio(loop_scope="session")
async def test_aggregates_decode_into_a_struct(conn: AsyncConnection) -> None:
    q = JsDocs.select(
        JsDocs.select(JsDocs.id).order_by(JsDocs.id.desc()).as_array().aliased("ids"),
        JsDocs.kind.object_agg(JsDocs.id, binary=True).aliased("by_kind"),
        JsDocs.to_json().json_agg(order_by=JsDocs.id).coalesce([]).aliased("rows"),
        Rows.count(filter=JsDocs.data.has_key("tags")).aliased("tagged"),
        (JsDocs.id > 1).bool_or().aliased("any_big"),
    )
    got = await conn.fetch(q, Summary)
    assert got is not None
    assert (got.ids, got.by_kind, got.tagged, got.any_big) == ([2, 1], {"a": 1, "b": 2}, 2, True)
    assert [(r.id, r.kind) for r in got.rows] == [(1, "a"), (2, "b")]
    assert got.rows[0].data["region"] == "High"


@pytest.mark.asyncio(loop_scope="session")
async def test_built_json(conn: AsyncConnection) -> None:
    q = JsDocs.select(
        Json.object({"id": JsDocs.id, JsDocs.kind: "v", "it's": True}).aliased("o"),
    ).where(JsDocs.id == 1)
    assert await conn.fetchval(q) == {"id": 1, "a": "v", "it's": True}
    arr = JsDocs.select(Json.array(JsDocs.id, "x", binary=True).aliased("a")).where(JsDocs.id == 2)
    assert await conn.fetchval(arr) == [2, "x"]
