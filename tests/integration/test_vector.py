# pyright: basic
"""Vector columns against a live PostgreSQL with pgvector; skipped where the server lacks it."""

from typing import Any

import msgspec
import pytest

from d2 import AsyncConnection, Field, Precision, PrimaryKey, Rows, Table, TableMeta, Vector, db, field
from d2.migrations.draft import diff_states
from d2.migrations.snapshot import models_to_schema_state
from d2.migrations.state import SchemaState

pytestmark = pytest.mark.asyncio(loop_scope="session")


class VectorItems(Table):
    __meta__ = TableMeta(table="vector_items", schema="public", extensions=("vector",))
    id: PrimaryKey[int] = field(default=db.serial())
    page: Field[int]
    embedding: Field[Vector] = field(dimensions=2)
    draft: Field[Vector | None] = field(dimensions=2)


class HalfItems(Table):
    __meta__ = TableMeta(table="half_items", schema="public", extensions=("vector",))
    id: PrimaryKey[int] = field(default=db.serial())
    embedding: Field[Vector] = field(dimensions=2, precision=Precision.HALF)


class Half(msgspec.Struct):
    embedding: Vector


class Item(msgspec.Struct):
    embedding: Vector
    draft: Vector | None


class Found(msgspec.Struct):
    id: int
    distance: float


@pytest.fixture
async def conn(pg_conn: Any) -> AsyncConnection:
    if not await pg_conn.fetchval("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"):
        pytest.skip("the server has no pgvector")
    await pg_conn.execute("DROP TABLE IF EXISTS public.vector_items, public.half_items")
    ops, _ = diff_states(SchemaState(), models_to_schema_state([VectorItems, HalfItems]))
    for op in ops:
        await pg_conn.execute(op.to_ddl())
    return AsyncConnection(pg_conn)


async def test_a_vector_comes_back_as_it_was_written(conn: AsyncConnection) -> None:
    await conn.execute(VectorItems.insert(page=1, embedding=Vector([0.1, -1]), draft=None))
    await conn.execute(VectorItems.insert([{"page": 1, "embedding": Vector([1, 2]), "draft": Vector([3, 4])}]))
    q = VectorItems.select(VectorItems.embedding, VectorItems.draft).order_by(VectorItems.id)
    assert await conn.fetch(q, list[Item]) == [
        Item(Vector([0.1, -1]), None),
        Item(Vector([1, 2]), Vector([3, 4])),
    ]
    assert await conn.fetch(q, Item) == Item(Vector([0.1, -1]), None)


async def test_a_vector_of_another_size_is_refused(conn: AsyncConnection) -> None:
    with pytest.raises(Exception, match="expected 2 dimensions, not 3"):
        await conn.execute(VectorItems.insert(page=1, embedding=Vector([1, 2, 3])))


async def test_the_nearest_with_one_of_a_page(conn: AsyncConnection) -> None:
    vectors = [(1, [1, 0]), (1, [1, 0.1]), (2, [1, 1]), (3, [0, 1])]
    await conn.execute(VectorItems.insert([{"page": p, "embedding": Vector(v)} for p, v in vectors]))
    v = VectorItems
    near = v.embedding.cosine_distance(Vector([2, 0]))
    nth = Rows.number().over(partition_by=v.page, order_by=near).aliased("nth")
    ranked = v.select(v.id, near.aliased("distance"), nth).aliased("ranked")
    q = ranked.select(ranked.id, ranked.distance).where(ranked.nth == 1).order_by(ranked.distance).limit(2)
    found = await conn.fetch(q, list[Found])
    assert [f.id for f in found] == [1, 3]
    assert found[0].distance == pytest.approx(0) and found[1].distance == pytest.approx(1 - 2**-0.5)


async def test_half_precision_is_written_changed_read_and_compared(conn: AsyncConnection) -> None:
    h = HalfItems
    await conn.execute(h.insert(embedding=Vector([0, 1])))
    await conn.execute(h.insert([{"embedding": Vector([1, 1])}, {"embedding": Vector([0, 3])}]))
    await conn.execute(h.update(embedding=Vector([1, 0.1])).where(h.id == 3))

    near = h.embedding.cosine_distance(Vector([1, 0]))
    found = await conn.fetch(h.select(h.id, near.aliased("distance")).order_by(near), list[Found])
    assert [f.id for f in found] == [3, 2, 1]
    [last] = await conn.fetch(h.select(h.embedding).where(h.id == 3), list[Half])
    assert list(last.embedding) == pytest.approx([1, 0.1], abs=1e-4)


async def test_the_migration_rolls_back(conn: AsyncConnection, pg_conn: Any) -> None:
    _, reverse = diff_states(SchemaState(), models_to_schema_state([VectorItems, HalfItems]))
    for op in reverse:
        await pg_conn.execute(op.to_ddl())
    assert not await conn.table_exists("public.vector_items")
