# pyright: basic
"""Write shapes against a live PostgreSQL: unnest bulk insert, INSERT ... SELECT, UPDATE ... FROM, DELETE ... USING."""

from typing import Any

import msgspec
import pytest

from d2 import AsyncConnection, With, excluded
from .conftest import Accounts, TxnAccounts


class Upserted(msgspec.Struct):
    email: str
    created: bool


class NameScore(msgspec.Struct):
    name: str
    score: int


@pytest.fixture
async def conn(pg_conn: Any) -> AsyncConnection:
    await pg_conn.execute("""
        CREATE TABLE IF NOT EXISTS public.accounts (
            id    SERIAL PRIMARY KEY,
            name  TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            score INT NOT NULL DEFAULT 0
        )
    """)
    await pg_conn.execute("""
        CREATE TABLE IF NOT EXISTS public.txn_accounts (
            id    SERIAL PRIMARY KEY,
            name  TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE
        )
    """)
    await pg_conn.execute("DELETE FROM public.accounts")
    await pg_conn.execute("DELETE FROM public.txn_accounts")
    return AsyncConnection(pg_conn)


async def scores(conn: AsyncConnection) -> list[tuple[str, int]]:
    rows = await conn.fetch(Accounts.select(Accounts.name, Accounts.score).order_by(Accounts.name), list[NameScore])
    return [(r.name, r.score) for r in rows]


@pytest.mark.asyncio(loop_scope="session")
async def test_bulk_insert_and_upsert_in_one_statement(conn: AsyncConnection) -> None:
    rows = [{"name": "A", "email": "a@x", "score": 1}, {"name": "B", "email": "b@x", "score": 2}]
    await conn.execute(Accounts.insert(rows))
    again = [{"name": "A", "email": "a@x", "score": 5}, {"name": "C", "email": "c@x", "score": 3}]
    await conn.execute(
        Accounts.insert(again)
        .on_conflict(Accounts.email)
        .do_update(score=excluded(Accounts.score))
        .where(Accounts.score.is_distinct_from(excluded(Accounts.score)))
    )
    await conn.execute(Accounts.insert([{"name": "D", "email": "a@x", "score": 9}]).on_conflict().do_nothing())

    assert await scores(conn) == [("A", 5), ("B", 2), ("C", 3)]


@pytest.mark.asyncio(loop_scope="session")
async def test_insert_from_a_query(conn: AsyncConnection) -> None:
    await conn.execute(Accounts.insert([{"name": "A", "email": "a@x", "score": 1}, {"name": "B", "email": "b@x", "score": 7}]))
    await conn.execute(
        TxnAccounts.insert_from(
            Accounts.select(Accounts.name, Accounts.email).where(Accounts.score > 2),
            columns=[TxnAccounts.name, TxnAccounts.email],
        )
    )
    assert await conn.fetchval(TxnAccounts.select(TxnAccounts.name)) == "B"


@pytest.mark.asyncio(loop_scope="session")
async def test_update_from_and_delete_using(conn: AsyncConnection) -> None:
    await conn.execute(Accounts.insert([{"name": "A", "email": "a@x", "score": 1}, {"name": "B", "email": "b@x", "score": 2}]))
    await conn.execute(TxnAccounts.insert(name="Renamed", email="a@x"))

    renamed = await conn.fetchval(
        Accounts.update(name=TxnAccounts.name)
        .from_(TxnAccounts)
        .where(Accounts.email == TxnAccounts.email)
        .returning(Accounts.name.upper())
    )
    assert renamed == "RENAMED"

    await conn.execute(Accounts.delete().using(TxnAccounts).where(Accounts.email == TxnAccounts.email))
    assert await scores(conn) == [("B", 2)]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_write_in_with_feeds_the_main_insert(conn: AsyncConnection) -> None:
    await conn.execute(Accounts.insert(name="Old", email="old@x", score=1))
    gone = Accounts.delete().where(Accounts.score < 5).returning(Accounts.name, Accounts.email).aliased("gone")
    await conn.execute(
        With(gone, query=TxnAccounts.insert_from(gone.select(gone.name, gone.email), columns=[TxnAccounts.name, TxnAccounts.email]))
    )

    assert await scores(conn) == []
    assert await conn.fetchval(TxnAccounts.select(TxnAccounts.email)) == "old@x"


@pytest.mark.asyncio(loop_scope="session")
async def test_was_inserted_tells_an_insert_from_an_update(conn: AsyncConnection) -> None:
    await conn.execute(Accounts.insert(name="A", email="a@x", score=1))
    rows = [{"name": "A", "email": "a@x", "score": 2}, {"name": "B", "email": "b@x", "score": 3}]
    upsert = (
        Accounts.insert(rows)
        .on_conflict(Accounts.email)
        .do_update(score=excluded(Accounts.score))
        .returning(Accounts.email, Accounts.was_inserted().aliased("created"))
    )
    got = await conn.fetch(upsert, list[Upserted])

    assert sorted((r.email, r.created) for r in got) == [("a@x", False), ("b@x", True)]
