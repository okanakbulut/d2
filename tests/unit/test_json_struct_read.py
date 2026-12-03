"""Reading a JsonStruct column back through AsyncConnection: the tag picks the member."""

from typing import Any

import msgspec
import pytest

from d2 import AsyncConnection, Field, JsonStruct, PrimaryKey, Table, TableMeta


class Circle(JsonStruct):
    radius: float


class Square(JsonStruct, tag="square"):
    side: float


type Shape = Circle | Square


class ReadDrawings(Table):
    __meta__ = TableMeta(table="read_drawings", schema="public")
    id: PrimaryKey[int]
    extra: Field[Shape]


class DrawingRow(msgspec.Struct):
    id: int
    extra: Shape


class _Driver:
    """The asyncpg calls AsyncConnection makes, answering with rows whose jsonb is already decoded."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def set_type_codec(self, *_: Any, **__: Any) -> None:
        return None

    async def fetch(self, *_: Any) -> list[dict[str, Any]]:
        return self.rows

    async def fetchrow(self, *_: Any) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None


async def test_each_row_reads_back_as_the_member_its_tag_names():
    conn = AsyncConnection(
        _Driver(
            [
                {"id": 1, "extra": {"type": "Circle", "radius": 1.5}},
                {"id": 2, "extra": {"type": "square", "side": 2.0}},
            ]
        )
    )
    rows = await conn.fetch(ReadDrawings.select(ReadDrawings.id, ReadDrawings.extra), list[DrawingRow])
    assert rows == [DrawingRow(1, Circle(1.5)), DrawingRow(2, Square(2.0))]


async def test_a_stored_value_its_member_no_longer_accepts_is_refused():
    conn = AsyncConnection(_Driver([{"id": 1, "extra": {"type": "Circle"}}]))
    with pytest.raises(msgspec.ValidationError, match="radius"):
        await conn.fetch(ReadDrawings.select(ReadDrawings.id, ReadDrawings.extra), DrawingRow)


async def test_an_unknown_tag_is_refused():
    conn = AsyncConnection(_Driver([{"id": 1, "extra": {"type": "Triangle"}}]))
    with pytest.raises(msgspec.ValidationError, match="Triangle"):
        await conn.fetch(ReadDrawings.select(ReadDrawings.id, ReadDrawings.extra), DrawingRow)
