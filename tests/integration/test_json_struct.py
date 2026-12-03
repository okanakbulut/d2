"""A JsonStruct union column round-trips through Postgres: the DDL d2 generates, a write, and a read."""

import typing
from typing import Any

import asyncpg
import msgspec
import pytest

from d2 import AsyncConnection, Field, JsonStruct, PrimaryKey, Table, TableMeta
from d2.migrations.draft import diff_states
from d2.migrations.snapshot import models_to_schema_state
from d2.migrations.state import SchemaState
from tests.integration.conftest import PG_DSN


class Circle(JsonStruct):
    radius: float


class Square(JsonStruct, tag="square"):
    side: float


type Shape = Circle | Square


class JsDrawings(Table):
    __meta__ = TableMeta(table="js_drawings", schema="public")
    id: PrimaryKey[int]
    extra: Field[Shape]
    maybe: Field[Shape | None]


class DrawingRow(msgspec.Struct):
    id: int
    extra: Shape
    maybe: Shape | None


def _encode(value: object) -> str:
    return msgspec.json.encode(value).decode()


@pytest.fixture
async def conn() -> typing.AsyncGenerator[AsyncConnection, None]:
    raw = typing.cast(asyncpg.Connection, await asyncpg.connect(PG_DSN))  # type: ignore[reportUnknownMemberType]
    # Encoding JSONB is the application's codec, as for a dict column.
    await raw.set_type_codec(  # type: ignore[reportUnknownMemberType]
        "jsonb", encoder=_encode, decoder=msgspec.json.decode, schema="pg_catalog"
    )
    await raw.execute("DROP TABLE IF EXISTS public.js_drawings")  # type: ignore[reportUnknownMemberType]
    forward, _ = diff_states(SchemaState(), models_to_schema_state([JsDrawings]))
    for op in forward:
        await raw.execute(op.to_ddl())  # type: ignore[reportUnknownMemberType, reportAttributeAccessIssue]
    yield AsyncConnection(raw)
    await raw.execute("DROP TABLE public.js_drawings")  # type: ignore[reportUnknownMemberType]
    await raw.close()  # type: ignore[reportUnknownMemberType]


@pytest.mark.asyncio(loop_scope="session")
async def test_each_member_is_written_with_its_tag_and_read_back_as_itself(conn: AsyncConnection) -> None:
    await conn.execute(JsDrawings.insert(id=1, extra=Circle(1.5), maybe=None))
    await conn.execute(JsDrawings.insert(id=2, extra=Square(2.0), maybe=Circle(3.0)))

    stored = await conn.raw_fetch("SELECT extra->>'type' AS tag FROM public.js_drawings ORDER BY id")
    assert [r["tag"] for r in stored] == ["Circle", "square"]

    rows = await conn.fetch(
        JsDrawings.select(JsDrawings.id, JsDrawings.extra, JsDrawings.maybe).order_by(JsDrawings.id), list[DrawingRow]
    )
    assert rows == [DrawingRow(1, Circle(1.5), None), DrawingRow(2, Square(2.0), Circle(3.0))]


@pytest.mark.asyncio(loop_scope="session")
async def test_the_generated_column_is_jsonb(conn: AsyncConnection) -> None:
    cols: list[Any] = await conn.raw_fetch(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'js_drawings' ORDER BY ordinal_position"
    )
    assert [(c["column_name"], c["data_type"], c["is_nullable"]) for c in cols] == [
        ("id", "bigint", "NO"),
        ("extra", "jsonb", "NO"),
        ("maybe", "jsonb", "YES"),
    ]
