import contextlib
import json
import typing
from collections.abc import AsyncGenerator, Callable
from typing import Any, TypeVar, overload

import msgspec

from .dialect import Dialect, PostgresDialect
from .driver import Driver
from .vector import Vector

T = TypeVar("T")

AnyQuery = Any


class AsyncConnection:
    def __init__(self, conn: Any, dialect: Dialect = PostgresDialect()) -> None:
        self._conn = conn
        self._dialect = dialect
        self._json_codec_registered = False

    async def _ensure_json_codec(self) -> None:
        if not self._json_codec_registered:
            await self._conn.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
            self._json_codec_registered = True

    @overload
    async def fetch(self, qb: AnyQuery, result_type: type[list[T]]) -> list[T]: ...
    @overload
    async def fetch(self, qb: AnyQuery, result_type: type[T]) -> T | None: ...

    async def fetch(self, qb: AnyQuery, result_type: Any) -> Any:
        await self._ensure_json_codec()
        sql, params = qb.build(self._dialect)
        if getattr(qb, '__as_json__', None) is not None:
            val = await self._conn.fetchval(sql, *params)
            if val is None:
                return None
            data = json.loads(val) if isinstance(val, str) else val
            return msgspec.convert(data, result_type)
        if typing.get_origin(result_type) is list:
            item_type = typing.get_args(result_type)[0]
            rows = await self._conn.fetch(sql, *params)
            return [msgspec.convert(dict(row), item_type, dec_hook=_read) for row in rows]
        row = await self._conn.fetchrow(sql, *params)
        if row is None:
            return None
        return msgspec.convert(dict(row), result_type, dec_hook=_read)

    async def fetchval(self, qb: AnyQuery) -> Any:
        await self._ensure_json_codec()
        sql, params = qb.build(self._dialect)
        val = await self._conn.fetchval(sql, *params)
        if getattr(qb, '__as_json__', None) is not None and isinstance(val, dict):
            return json.dumps(val)
        return val

    async def execute(self, qb: AnyQuery) -> Any:
        sql, params = qb.build(self._dialect)
        return await self._conn.execute(sql, *params)

    def transaction(self) -> Any:
        return self._conn.transaction()

    async def close(self) -> None:
        await self._conn.close()

    # -- session --------------------------------------------------------------

    async def notify(self, channel: str, payload: str = "") -> None:
        """``pg_notify``: wake whoever :meth:`listen` s on ``channel`` -- at commit, inside a transaction."""
        await self._conn.execute("SELECT PG_NOTIFY($1,$2)", channel, payload)

    @contextlib.asynccontextmanager
    async def listen(self, channel: str, callback: Callable[[str], object]) -> AsyncGenerator[None]:
        """Call ``callback(payload)`` for each notification on ``channel`` until the block ends.

        A listening connection should do nothing else: hold one apart from the pool.
        """

        def received(_conn: Any, _pid: int, _channel: str, payload: str) -> None:
            callback(payload)

        await self._conn.add_listener(channel, received)
        try:
            yield
        finally:
            await self._conn.remove_listener(channel, received)

    async def advisory_xact_lock(self, key: str | int) -> None:
        """Wait for, then hold until the transaction ends, the lock named ``key`` (a string is hashed)."""
        if isinstance(key, str):
            await self._conn.execute("SELECT PG_ADVISORY_XACT_LOCK(HASHTEXT($1))", key)
        else:
            await self._conn.execute("SELECT PG_ADVISORY_XACT_LOCK($1::BIGINT)", key)

    async def setting(self, name: str) -> str:
        """A run-time setting's current value, as ``SHOW`` reads it."""
        return await self._conn.fetchval("SELECT CURRENT_SETTING($1)", name)

    async def transaction_id(self) -> int | None:
        """This transaction's id, or None before it has written anything."""
        return await self._conn.fetchval("SELECT PG_CURRENT_XACT_ID_IF_ASSIGNED()::TEXT::BIGINT")

    async def table_exists(self, name: str) -> bool:
        """Whether ``name`` (``schema.table``, or a name the search path finds) is a table or view."""
        return await self._conn.fetchval("SELECT TO_REGCLASS($1) IS NOT NULL", name)

    async def tables(self, *, exclude_schemas: tuple[str, ...] = ("pg_catalog", "information_schema")) -> list[str]:
        """Every table as ``schema.table``, outside ``exclude_schemas``."""
        rows = await self._conn.fetch(
            "SELECT schemaname||'.'||tablename AS name FROM pg_tables "
            "WHERE NOT (schemaname = ANY($1::TEXT[])) ORDER BY 1",
            list(exclude_schemas),
        )
        return [r["name"] for r in rows]

    async def next_value(self, column: Any) -> int:
        """Take the next value of the serial ``column``'s sequence."""
        return await self._conn.fetchval("SELECT NEXTVAL(PG_GET_SERIAL_SEQUENCE($1, $2))", *_serial(column))

    async def restart_after_max(self, column: Any) -> None:
        """Make the serial ``column``'s sequence hand out the value past the highest its table holds next."""
        table, name = _serial(column)
        await self._conn.execute(
            f'SELECT SETVAL(PG_GET_SERIAL_SEQUENCE($1, $2), COALESCE(MAX("{name}"), 0) + 1, FALSE) FROM {table}',
            table,
            name,
        )

    async def raw_execute(self, sql: str, *args: Any) -> Any:
        return await self._conn.execute(sql, *args)

    async def raw_fetch(self, sql: str, *args: Any) -> list[Any]:
        rows: Any = await self._conn.fetch(sql, *args)
        return list(rows)

    def raw_transaction(self) -> Any:
        return self._conn.transaction()


def _read(kind: type[Any], value: Any) -> Any:
    """A type msgspec does not know, from what the driver gave; msgspec refuses one that is still not of it."""
    return Vector.parse(value) if kind is Vector and isinstance(value, str) else value


def _serial(column: Any) -> tuple[str, str]:
    """The quoted table of a column proxy (``"schema"."table"``) and the column's name."""
    table = column.pika_field.table
    schema = getattr(table, "_schema", None)
    quoted = f'"{table._table_name}"'
    return (f'"{schema._name}".{quoted}' if schema else quoted), column.column_name


class AsyncpgDriver:
    """Implements Driver over a raw asyncpg connection.

    execute() uses asyncpg.fetch so it returns rows for SELECT and an empty
    list for DDL/DML — the migration runner ignores the return for non-SELECT.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def execute(self, query: str, *args: Any) -> list[Any]:
        rows: Any = await self._conn.fetch(query, *args)
        return list(rows)

    def transaction(self) -> Any:
        return self._conn.transaction()


_: type[Driver] = AsyncpgDriver  # static assert AsyncpgDriver satisfies Driver
