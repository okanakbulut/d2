# pyright: basic
"""Query clauses against a live PostgreSQL: lateral joins, set-returning sources, DISTINCT ON, NULLS, row locks, windows."""

import typing
from typing import Any

import asyncpg
import msgspec
import pytest

from d2 import AsyncConnection, Field, PrimaryKey, Rows, Table, TableMeta, Unnest
from tests.integration.conftest import PG_DSN


class ClUsers(Table):
    __meta__ = TableMeta(table="cl_users", schema="public")
    id: PrimaryKey[int]
    name: Field[str]


class ClPosts(Table):
    __meta__ = TableMeta(table="cl_posts", schema="public")
    id: PrimaryKey[int]
    user_id: Field[int]
    title: Field[str]
    score: Field[int | None]


class ClDocs(Table):
    __meta__ = TableMeta(table="cl_docs", schema="public")
    id: PrimaryKey[int]
    data: Field[dict[str, Any]]


class Pair(msgspec.Struct):
    id: int
    name: str


class IdTitle(msgspec.Struct):
    id: int
    title: str | None


class IdValue(msgspec.Struct):
    id: int
    value: str


class Ranked(msgspec.Struct):
    id: int
    rn: int


async def connect() -> asyncpg.Connection:
    raw = typing.cast(asyncpg.Connection, await asyncpg.connect(PG_DSN))  # type: ignore[reportUnknownMemberType]
    encode = lambda v: msgspec.json.encode(v).decode()  # noqa: E731
    await raw.set_type_codec("jsonb", encoder=encode, decoder=msgspec.json.decode, schema="pg_catalog")
    return raw


@pytest.fixture
async def conn() -> typing.AsyncGenerator[AsyncConnection, None]:
    raw = await connect()
    await raw.execute("DROP TABLE IF EXISTS public.cl_users, public.cl_posts, public.cl_docs")
    await raw.execute("CREATE TABLE public.cl_users (id BIGINT PRIMARY KEY, name TEXT NOT NULL)")
    await raw.execute(
        "CREATE TABLE public.cl_posts (id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, title TEXT NOT NULL, score INT)"
    )
    await raw.execute("CREATE TABLE public.cl_docs (id BIGINT PRIMARY KEY, data JSONB NOT NULL)")
    c = AsyncConnection(raw)
    await c.execute(ClUsers.insert([{"id": 1, "name": "a"}, {"id": 2, "name": "b"}, {"id": 3, "name": "c"}]))
    await c.execute(
        ClPosts.insert(
            [
                {"id": 10, "user_id": 1, "title": "first", "score": 5},
                {"id": 11, "user_id": 1, "title": "second", "score": None},
                {"id": 12, "user_id": 2, "title": "only", "score": 1},
            ]
        )
    )
    await c.execute(ClDocs.insert([{"id": 1, "data": {"tags": ["x", "y"]}}, {"id": 2, "data": {"tags": ["z"]}}]))
    yield c
    await raw.execute("DROP TABLE public.cl_users, public.cl_posts, public.cl_docs")
    await raw.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_left_join_lateral_takes_each_users_latest_post(conn: AsyncConnection) -> None:
    last = (
        ClPosts.select(ClPosts.title)
        .where(ClUsers.id == ClPosts.user_id)
        .order_by(ClPosts.id.desc())
        .limit(1)
        .aliased("last")
    )
    q = ClUsers.select(ClUsers.id, last.title).left_join(last, lateral=True).order_by(ClUsers.id)
    rows = await conn.fetch(q, list[IdTitle])
    assert [(r.id, r.title) for r in rows] == [(1, "second"), (2, "only"), (3, None)]


@pytest.mark.asyncio(loop_scope="session")
async def test_elements_cross_joined_to_its_row(conn: AsyncConnection) -> None:
    e = ClDocs.data["tags"].elements_text().aliased("e")
    q = ClDocs.select(ClDocs.id, e.value).cross_join(e).order_by(ClDocs.id, e.value)
    rows = await conn.fetch(q, list[IdValue])
    assert [(r.id, r.value) for r in rows] == [(1, "x"), (1, "y"), (2, "z")]


@pytest.mark.asyncio(loop_scope="session")
async def test_unnest_joins_and_inserts(conn: AsyncConnection) -> None:
    t = Unnest(Pair, [Pair(2, "B"), Pair(4, "d")]).aliased("t")
    renamed = await conn.fetch(
        ClUsers.select(ClUsers.id, t.name.aliased("title")).join(t, on=ClUsers.id == t.id), list[IdTitle]
    )
    assert [(r.id, r.title) for r in renamed] == [(2, "B")]

    new = Unnest(Pair, [Pair(5, "e"), Pair(6, "f")]).aliased("n")
    await conn.execute(ClUsers.insert_from(new.select(new.id, new.name), columns=[ClUsers.id, ClUsers.name]))
    assert await conn.fetchval(ClUsers.select(Rows.count())) == 5

    none = Unnest(Pair, []).aliased("t")
    assert await conn.fetch(none.select(none.id, none.name), list[Pair]) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_distinct_on_with_nulls_last(conn: AsyncConnection) -> None:
    q = (
        ClPosts.select(ClPosts.user_id.aliased("id"), ClPosts.title)
        .distinct_on(ClPosts.user_id)
        .order_by(ClPosts.user_id, ClPosts.score.desc().nulls_last())
    )
    rows = await conn.fetch(q, list[IdTitle])
    assert [(r.id, r.title) for r in rows] == [(1, "first"), (2, "only")]


@pytest.mark.asyncio(loop_scope="session")
async def test_row_number_over_a_partition(conn: AsyncConnection) -> None:
    rn = Rows.number().over(partition_by=ClPosts.user_id, order_by=ClPosts.id.desc()).aliased("rn")
    rows = await conn.fetch(ClPosts.select(ClPosts.id, rn).order_by(ClPosts.id), list[Ranked])
    assert [(r.id, r.rn) for r in rows] == [(10, 2), (11, 1), (12, 1)]


@pytest.mark.asyncio(loop_scope="session")
async def test_skip_locked_passes_over_a_locked_row(conn: AsyncConnection) -> None:
    other = await connect()
    try:
        async with other.transaction():
            await other.execute("SELECT 1 FROM public.cl_users WHERE id = 1 FOR UPDATE")
            async with conn.transaction():
                q = ClUsers.select(ClUsers.id).order_by(ClUsers.id).limit(1).for_update(skip_locked=True)
                assert await conn.fetchval(q) == 2
    finally:
        await other.close()
