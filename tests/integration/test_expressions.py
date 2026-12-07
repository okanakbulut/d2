# pyright: basic
"""Expressions against a live PostgreSQL: every parameter they bind is one the driver can send."""

import datetime
from typing import Any

import msgspec
import pytest

from d2 import AsyncConnection, Case, Clock, Value
from .conftest import Accounts


class Row(msgspec.Struct):
    email: str
    label: str
    band: str
    flag: bool
    later: datetime.datetime
    today: datetime.date
    initials: str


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
    await pg_conn.execute("DELETE FROM public.accounts")
    return AsyncConnection(pg_conn)


@pytest.mark.asyncio(loop_scope="session")
async def test_expressions_in_the_select_list(conn: AsyncConnection) -> None:
    await conn.execute(Accounts.insert(name="Ada", email="ADA@example.com", score=30))

    q = Accounts.select(
        Accounts.email.lower().aliased("email"),
        Accounts.name.concat(" <", Accounts.email.lower(), ">").aliased("label"),
        Case.when(Accounts.score >= 20, "high").otherwise("low").aliased("band"),
        Value(True).aliased("flag"),
        (Clock.now() + datetime.timedelta(days=1)).aliased("later"),
        Clock.today().aliased("today"),
        Accounts.name.substr(1, 2).upper().aliased("initials"),
    )
    row = await conn.fetch(q, Row)

    assert row is not None
    assert (row.email, row.label, row.band, row.flag, row.initials) == (
        "ada@example.com", "Ada <ada@example.com>", "high", True, "AD"
    )
    assert row.later > datetime.datetime.now(datetime.timezone.utc)


@pytest.mark.asyncio(loop_scope="session")
async def test_expressions_in_writes(conn: AsyncConnection) -> None:
    await conn.execute(
        Accounts.insert(
            name="Bo", email="bo@example.com", score=Accounts.select(Accounts.id.count()).as_scalar()
        )
    )
    await conn.execute(Accounts.update(score=Accounts.score.coalesce(0) + 5, name=Accounts.name.upper()))

    [row] = await conn.fetch(Accounts.select(Accounts.name, Accounts.score), list[NameScore])
    assert (row.name, row.score) == ("BO", 5)
    assert await conn.fetchval(Accounts.where(Accounts.score > 1).count()) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_expressions_in_an_upsert(conn: AsyncConnection) -> None:
    upsert = Accounts.insert(name="Cy", email="cy@example.com", score=2).on_conflict(Accounts.email)
    await conn.execute(upsert.do_update(score=Accounts.score.coalesce(0) + 10))
    await conn.execute(upsert.do_update(score=Accounts.score.coalesce(0) + 10))

    assert await conn.fetchval(Accounts.select(Accounts.score).where(Accounts.email == "cy@example.com")) == 12


@pytest.mark.asyncio(loop_scope="session")
async def test_predicates(conn: AsyncConnection) -> None:
    for name, email, score in [("Ann", "ann@x", 1), ("Bob", "bob@x", 2), ("C_d", "cd@x", 3)]:
        await conn.execute(Accounts.insert(name=name, email=email, score=score))

    def names(q: Any) -> Any:
        return conn.fetch(q.select(Accounts.name).order_by(Accounts.name), list[Name])

    assert [r.name for r in await names(Accounts.where(Accounts.score.isin([1, 3])))] == ["Ann", "C_d"]
    assert [r.name for r in await names(Accounts.where(Accounts.name.notin(["Ann", "Bob"])))] == ["C_d"]
    assert [r.name for r in await names(Accounts.where(Accounts.score.isin([])))] == []
    high = Accounts.select(Accounts.score).where(Accounts.score > 1)
    assert [r.name for r in await names(Accounts.where(Accounts.score.isin(high)))] == ["Bob", "C_d"]
    assert [r.name for r in await names(Accounts.where(Accounts.name.like("C\\_%", escape="\\")))] == ["C_d"]
    assert [r.name for r in await names(Accounts.where(~Accounts.name.is_distinct_from("Bob")))] == ["Bob"]
    assert [r.name for r in await names(Accounts.where(~(Accounts.score == 2) & (Accounts.score < 3)))] == ["Ann"]

    assert await conn.fetchval(Accounts.where(Accounts.email == "bob@x").exists()) is True
    assert await conn.fetchval(Accounts.where(Accounts.email == "nobody").exists()) is False


class Name(msgspec.Struct):
    name: str
