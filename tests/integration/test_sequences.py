# pyright: basic
"""Integration tests for a serial column's sequence: taking its next value, and moving it past the table's rows."""

from typing import Any

import pytest

from d2 import AsyncConnection
from .conftest import TxnAccounts


async def _fresh(pg_conn: Any) -> None:
    await pg_conn.execute("DROP TABLE IF EXISTS public.txn_accounts")
    await pg_conn.execute(
        "CREATE TABLE public.txn_accounts (id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE)"
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_next_value_takes_the_columns_sequence(pg_conn: Any) -> None:
    await _fresh(pg_conn)
    conn = AsyncConnection(pg_conn)

    assert [await conn.next_value(TxnAccounts.id), await conn.next_value(TxnAccounts.id)] == [1, 2]

    await pg_conn.execute("DROP TABLE public.txn_accounts")


@pytest.mark.asyncio(loop_scope="session")
async def test_restart_after_max_hands_out_the_id_past_the_highest_row(pg_conn: Any) -> None:
    await _fresh(pg_conn)
    conn = AsyncConnection(pg_conn)
    await conn.execute(TxnAccounts.insert(id=41, name="Ada", email="ada@seq.com"))

    await conn.restart_after_max(TxnAccounts.id)

    assert await conn.next_value(TxnAccounts.id) == 42
    await pg_conn.execute("DROP TABLE public.txn_accounts")


@pytest.mark.asyncio(loop_scope="session")
async def test_restart_after_max_of_an_empty_table_starts_at_one(pg_conn: Any) -> None:
    await _fresh(pg_conn)
    conn = AsyncConnection(pg_conn)
    await conn.next_value(TxnAccounts.id)

    await conn.restart_after_max(TxnAccounts.id)

    assert await conn.next_value(TxnAccounts.id) == 1
    await pg_conn.execute("DROP TABLE public.txn_accounts")
