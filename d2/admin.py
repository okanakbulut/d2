"""What is not a query over a table: a column's sequence, and the server's databases."""

from typing import Any, cast

import msgspec

from .dialect import Dialect, PostgresDialect


def quote_ident(name: str) -> str:
    """``name`` as a quoted identifier: any name is safe, a double quote inside it is doubled."""
    return '"' + name.replace('"', '""') + '"'


class Statement(msgspec.Struct, frozen=True):
    """A fixed statement and its parameters, run by a connection like any built query."""

    sql: str
    params: tuple[Any, ...] = ()

    def build(self, dialect: Dialect = PostgresDialect()) -> tuple[str, tuple[Any, ...]]:
        return self.sql, self.params


class Sequence(msgspec.Struct, frozen=True):
    """The sequence behind a serial column: :meth:`Field.sequence`."""

    field: Any

    def _args(self) -> tuple[str, str]:
        table = self.field.pika_field.table
        return table.get_sql(quote_char='"'), self.field.column_name

    def next(self) -> Statement:
        """``nextval``: the value the column's next default would take, taken now."""
        return Statement("SELECT NEXTVAL(PG_GET_SERIAL_SEQUENCE($1,$2))", self._args())

    def reset_to_max(self) -> Statement:
        """Move the sequence past the largest value in the column, so new rows never collide with seeded ones."""
        table, _ = self._args()
        column = self.field.pika_field.get_sql(quote_char='"', with_namespace=True)
        return Statement(
            f"SELECT SETVAL(PG_GET_SERIAL_SEQUENCE($1,$2),COALESCE(MAX({column}),0)+1,false) FROM {table}",
            self._args(),
        )


class Server:
    """The database server behind ``dsn``: create, copy, list and drop databases.

    Each call opens its own connection to ``dsn`` -- a database other than the
    one being created or dropped.
    """

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    async def _run(self, sql: str, *args: Any) -> list[Any]:
        import asyncpg

        conn = cast(Any, await asyncpg.connect(self.dsn))  # pyright: ignore[reportUnknownMemberType]
        try:
            return list(await conn.fetch(sql, *args))
        finally:
            await conn.close()

    async def create_database(self, name: str, *, template: str | None = None) -> None:
        """``CREATE DATABASE``, as a copy of ``template`` when one is given."""
        sql = f"CREATE DATABASE {quote_ident(name)}"
        if template is not None:
            sql += f" TEMPLATE {quote_ident(template)}"
        await self._run(sql)

    async def drop_database(self, name: str, *, force: bool = False) -> None:
        """``DROP DATABASE IF EXISTS``; ``force`` ends the sessions still connected to it."""
        await self._run(f"DROP DATABASE IF EXISTS {quote_ident(name)}" + (" WITH (FORCE)" if force else ""))

    async def databases(self, *, prefix: str = "") -> list[str]:
        """The names of the databases that start with ``prefix``, templates left out."""
        rows = await self._run(
            "SELECT datname FROM pg_database WHERE NOT datistemplate AND STARTS_WITH(datname,$1) ORDER BY datname",
            prefix,
        )
        return [r["datname"] for r in rows]

    async def terminate(self, database: str) -> None:
        """End every other session connected to ``database``."""
        await self._run(
            "SELECT PG_TERMINATE_BACKEND(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>PG_BACKEND_PID()",
            database,
        )
