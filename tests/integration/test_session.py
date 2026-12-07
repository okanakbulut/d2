# pyright: basic
"""Session and server calls against a live PostgreSQL: notify/listen, advisory locks, settings, sequences, databases."""

import asyncio
import typing
import uuid

import asyncpg
import pytest

from d2 import AsyncConnection, Field, PrimaryKey, Server, Table, TableMeta, db, field
from tests.integration.conftest import PG_DSN


class SqItems(Table):
    __meta__ = TableMeta(table="sq_items", schema="public")
    id: PrimaryKey[int] = field(default=db.serial())
    name: Field[str]


async def connect() -> AsyncConnection:
    return AsyncConnection(typing.cast(asyncpg.Connection, await asyncpg.connect(PG_DSN)))  # type: ignore[reportUnknownMemberType]


@pytest.fixture
async def conn() -> typing.AsyncGenerator[AsyncConnection, None]:
    c = await connect()
    yield c
    await c.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_notify_reaches_a_listener(conn: AsyncConnection) -> None:
    listener = await connect()
    got: asyncio.Queue[str] = asyncio.Queue()
    try:
        async with listener.listen("d2_test", lambda payload: got.put_nowait(payload)):
            await conn.notify("d2_test", "hello")
            assert await asyncio.wait_for(got.get(), 5) == "hello"
        await conn.notify("d2_test", "late")
        await asyncio.sleep(0.2)
        assert got.empty()
    finally:
        await listener.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_advisory_lock_holds_until_the_transaction_ends(conn: AsyncConnection) -> None:
    other = await connect()

    async def take() -> None:
        async with other.transaction():
            await other.advisory_xact_lock("d2-key")

    try:
        async with conn.transaction():
            await conn.advisory_xact_lock("d2-key")
            waiting = asyncio.create_task(take())
            await asyncio.sleep(0.2)
            assert not waiting.done()
        await asyncio.wait_for(waiting, 5)
    finally:
        await other.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_setting_transaction_id_and_tables(conn: AsyncConnection) -> None:
    assert await conn.setting("server_encoding") == "UTF8"
    assert await conn.transaction_id() is None
    await conn.raw_execute("CREATE TABLE IF NOT EXISTS public.sq_items (id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL)")
    try:
        async with conn.transaction():
            await conn.execute(SqItems.insert(name="x"))
            assert isinstance(await conn.transaction_id(), int)
        assert await conn.table_exists("public.sq_items")
        assert not await conn.table_exists("public.no_such_table")
        assert "public.sq_items" in await conn.tables()
        assert not any(t.startswith("pg_catalog.") for t in await conn.tables())
    finally:
        await conn.raw_execute("DROP TABLE public.sq_items")


@pytest.mark.asyncio(loop_scope="session")
async def test_sequence_next_and_reset(conn: AsyncConnection) -> None:
    await conn.raw_execute("DROP TABLE IF EXISTS public.sq_items")
    await conn.raw_execute("CREATE TABLE public.sq_items (id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL)")
    try:
        assert await conn.fetchval(SqItems.id.sequence().next()) == 1
        await conn.execute(SqItems.insert([{"id": 40, "name": "a"}, {"id": 41, "name": "b"}]))
        await conn.execute(SqItems.id.sequence().reset_to_max())
        assert await conn.fetchval(SqItems.insert(name="c").returning(SqItems.id)) == 42
    finally:
        await conn.raw_execute("DROP TABLE public.sq_items")


async def _alive(c: asyncpg.Connection) -> bool:
    try:
        await c.fetchval("SELECT 1")
        return True
    except (asyncpg.PostgresError, asyncpg.InterfaceError, ConnectionError):
        return False


@pytest.mark.asyncio(loop_scope="session")
async def test_server_creates_lists_and_drops_databases() -> None:
    server = Server(PG_DSN)
    name = f"d2_t_{uuid.uuid4().hex[:8]}"
    copy = name + "_copy"
    await server.create_database(name)
    try:
        await server.create_database(copy, template=name)
        assert set(await server.databases(prefix=name)) == {name, copy}
        holder = await asyncpg.connect(PG_DSN.rsplit("/", 1)[0] + "/" + copy)  # force= ends this session
        await server.drop_database(copy, force=True)
        assert await server.databases(prefix=copy) == []
        assert holder.is_closed() or not await _alive(holder)
    finally:
        await server.drop_database(copy, force=True)
        await server.drop_database(name)
    assert await server.databases(prefix=name) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_server_quotes_names() -> None:
    server = Server(PG_DSN)
    name = 'd2 "odd" name'
    await server.create_database(name)
    try:
        assert await server.databases(prefix='d2 "odd"') == [name]
    finally:
        await server.drop_database(name)
