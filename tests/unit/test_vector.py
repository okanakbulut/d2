"""Vector columns: what a model declares, and the SQL its values and distances become."""

import pytest

from d2 import Field, Precision, PrimaryKey, Table, TableMeta, Unnest, Vector, db, field
from d2.migrations.draft import diff_states
from d2.migrations.snapshot import models_to_schema_state
from d2.migrations.state import SchemaState
import msgspec


class Items(Table):
    __meta__ = TableMeta(table="items", schema="public", extensions=("vector",))
    id: PrimaryKey[int] = field(default=db.serial())
    embedding: Field[Vector] = field(dimensions=3)
    draft: Field[Vector | None] = field(dimensions=3)


class Halves(Table):
    __meta__ = TableMeta(table="halves", schema="public", extensions=("vector",))
    id: PrimaryKey[int] = field(default=db.serial())
    embedding: Field[Vector] = field(dimensions=2, precision=Precision.HALF)


class TestVector:
    def test_it_holds_floats_and_reads_back_what_it_writes(self):
        v = Vector([1, 0.5, 0.1])
        assert list(v)[:2] == [1.0, 0.5] and len(v) == 3
        assert str(v) == "[1,0.5,0.100000001]"
        assert Vector.parse(str(v)) == v
        assert hash(Vector.parse("[1,2]")) == hash(Vector([1, 2]))
        assert repr(Vector([1])) == "Vector([1])"

    def test_it_is_equal_to_a_vector_only(self):
        assert Vector([1]) != [1.0]


class TestColumn:
    def test_the_column_has_its_dimensions(self):
        columns = models_to_schema_state([Items]).tables["items"].columns
        assert columns["embedding"].type == "VECTOR(3)" and not columns["embedding"].nullable
        assert columns["draft"].type == "VECTOR(3)" and columns["draft"].nullable

    def test_half_precision_is_pgvectors_halfvec(self):
        assert models_to_schema_state([Halves]).tables["halves"].columns["embedding"].type == "HALFVEC(2)"

    def test_full_precision_is_the_default_and_can_be_said(self):
        class Full(Table):
            embedding: Field[Vector] = field(dimensions=2, precision=Precision.FULL)

        assert models_to_schema_state([Full]).tables["full"].columns["embedding"].type == "VECTOR(2)"

    def test_only_a_vector_has_a_precision(self):
        with pytest.raises(TypeError, match=r"name.*precision"):
            class Precise(Table):
                name: Field[str] = field(precision=Precision.HALF)

    def test_the_migration_creates_the_extension_before_the_table(self):
        ops, _ = diff_states(SchemaState(), models_to_schema_state([Items]))
        names = [type(op).__name__ for op in ops]
        assert names.index("CreateExtension") < names.index("CreateTable")

    def test_a_vector_needs_its_dimensions(self):
        with pytest.raises(TypeError, match=r"embedding.*dimensions"):
            class Bare(Table):
                embedding: Field[Vector]

    @pytest.mark.parametrize("n", [0, -1])
    def test_dimensions_are_at_least_one(self, n: int):
        with pytest.raises(TypeError, match=r"embedding.*dimensions"):
            class Empty(Table):
                embedding: Field[Vector] = field(dimensions=n)

    def test_only_a_vector_has_dimensions(self):
        with pytest.raises(TypeError, match=r"name.*dimensions"):
            class Wrong(Table):
                name: Field[str] = field(dimensions=3)


class TestSql:
    def test_one_row(self):
        sql, params = Items.insert(embedding=Vector([1, 2, 3])).build()
        assert sql == 'INSERT INTO "public"."items" ("embedding") VALUES (CAST($1 AS VECTOR))'
        assert params == ("[1,2,3]",)

    def test_many_rows_are_one_array_with_its_nulls(self):
        rows = [{"embedding": Vector([1, 2, 3]), "draft": None}, {"embedding": Vector([4, 5, 6]), "draft": Vector([7, 8, 9])}]
        sql, params = Items.insert(rows).build()
        assert sql.endswith("SELECT * FROM unnest(CAST($1 AS VECTOR[]),CAST($2 AS VECTOR[]))")
        assert params == (["[1,2,3]", "[4,5,6]"], [None, "[7,8,9]"])

    def test_update(self):
        sql, _ = Items.update(embedding=Vector([1, 2, 3])).build()
        assert sql == 'UPDATE "public"."items" SET "embedding"=CAST($1 AS VECTOR)'

    def test_a_half_precision_columns_values_are_halfvecs(self):
        v = Vector([1, 0])
        assert "VALUES (CAST($1 AS HALFVEC))" in Halves.insert(embedding=v).build()[0]
        assert "unnest(CAST($1 AS HALFVEC[]))" in Halves.insert([{"embedding": v}]).build()[0]
        assert '"embedding"=CAST($1 AS HALFVEC)' in Halves.update(embedding=v).build()[0]
        near = Halves.embedding.cosine_distance(v)
        sql, params = Halves.select(near.aliased("d")).build()
        assert '("halves"."embedding"<=>CAST($1 AS HALFVEC)) "d"' in sql and params == ("[1,0]",)

    def test_a_subquerys_column_keeps_its_precision(self):
        inner = Halves.select(Halves.id, Halves.embedding).aliased("i")
        assert "AS HALFVEC)" in inner.select(inner.embedding.cosine_distance(Vector([1, 0])).aliased("d")).build()[0]

    def test_unnest(self):
        class Row(msgspec.Struct):
            embedding: Vector

        rows = Unnest(Row, [Row(Vector([1]))]).aliased("r")
        sql, params = Items.select(rows.embedding).cross_join(rows).build()
        assert "UNNEST(CAST($1 AS VECTOR[]))" in sql and params == (["[1]"],)

    def test_cosine_distance_selects_orders_and_filters(self):
        near = Items.embedding.cosine_distance(Vector([1, 0, 0]))
        sql, params = Items.select(near.aliased("d")).where(near < 0.5).order_by(near).limit(2).build()
        term = '("items"."embedding"<=>CAST(${} AS VECTOR))'
        assert sql == (
            f'SELECT {term.format(1)} "d" FROM "public"."items" WHERE {term.format(2)}<$3 '
            f"ORDER BY {term.format(4)} ASC LIMIT 2"
        )
        assert params == ("[1,0,0]", "[1,0,0]", 0.5, "[1,0,0]")

    def test_cosine_distance_stays_whole_in_arithmetic(self):
        sql, _ = Items.select((Items.embedding.cosine_distance(Items.draft) * 2).aliased("d")).build()
        assert '("items"."embedding"<=>"items"."draft")*$1' in sql
