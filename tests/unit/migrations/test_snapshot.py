"""Unit tests for snapshot: models → SchemaState."""

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import msgspec
import pytest

from d2 import db
from d2.migrations.snapshot import models_to_schema_state
from d2.model import TableMeta, field
from d2.model import JsonStruct
from d2.schema import Field, PrimaryKey, Table, View


class TestModelsToSchemaState:
    def test_simple_table_one_column(self):
        class SnapWidget(Table):
            label: Field[str]

        state = models_to_schema_state([SnapWidget])

        assert list(state.tables.keys()) == ["snap_widget"]
        t = state.tables["snap_widget"]
        assert list(t.columns.keys()) == ["label"]
        col = t.columns["label"]
        assert col.type == "TEXT"
        assert col.nullable is False
        assert col.primary_key is False
        assert col.has_sequence_default is False

    def test_bigserial_for_pk_with_db_default(self):
        class SnapOrder(Table):
            id: PrimaryKey[int] = field(default=db.serial())

        state = models_to_schema_state([SnapOrder])
        col = state.tables["snap_order"].columns["id"]
        # Per ADR-0004, state stores BIGINT + has_sequence_default
        assert col.type == "BIGINT"
        assert col.primary_key is True
        assert col.nullable is False
        assert col.has_sequence_default is True

    def test_plain_int_maps_to_bigint(self):
        class SnapCounter(Table):
            n: Field[int]

        col = models_to_schema_state([SnapCounter]).tables["snap_counter"].columns["n"]
        assert col.type == "BIGINT"
        assert col.has_sequence_default is False

    def test_full_type_mapping(self):
        class SnapKitchenSink(Table):
            i: Field[int]
            s: Field[str]
            f: Field[float]
            b: Field[bool]
            dt: Field[datetime]
            d: Field[date]
            dec: Field[Decimal]
            u: Field[UUID]
            j_dict: Field[dict[str, object]]
            j_list: Field[list[object]]
            blob: Field[bytes]

        cols = models_to_schema_state([SnapKitchenSink]).tables["snap_kitchen_sink"].columns
        assert cols["i"].type == "BIGINT"
        assert cols["s"].type == "TEXT"
        assert cols["f"].type == "DOUBLE PRECISION"
        assert cols["b"].type == "BOOLEAN"
        assert cols["dt"].type == "TIMESTAMPTZ"
        assert cols["d"].type == "DATE"
        assert cols["dec"].type == "NUMERIC"
        assert cols["u"].type == "UUID"
        assert cols["j_dict"].type == "JSONB"
        assert cols["j_list"].type == "JSONB"
        assert cols["blob"].type == "BYTEA"

    def test_str_enum_maps_to_text(self):
        class Match(enum.StrEnum):
            EXACT = "exact"
            FUZZY = "fuzzy"

        class Color(str, enum.Enum):
            RED = "red"

        class SnapMapping(Table):
            match: Field[Match]
            color: Field[Color]

        cols = models_to_schema_state([SnapMapping]).tables["snap_mapping"].columns
        assert cols["match"].type == "TEXT"
        assert cols["color"].type == "TEXT"

    def test_int_enum_maps_to_integer(self):
        class Priority(enum.IntEnum):
            LOW = 1
            HIGH = 2

        class SnapTicket(Table):
            priority: Field[Priority]

        col = models_to_schema_state([SnapTicket]).tables["snap_ticket"].columns["priority"]
        assert col.type == "INTEGER"

    def test_optional_str_enum_is_nullable_text(self):
        class Match(enum.StrEnum):
            EXACT = "exact"

        class SnapOptionalEnum(Table):
            match: Field[Match | None]

        col = models_to_schema_state([SnapOptionalEnum]).tables["snap_optional_enum"].columns["match"]
        assert col.type == "TEXT"
        assert col.nullable is True

    def test_plain_enum_raises_with_table_column_context(self):
        class Shape(enum.Enum):
            CIRCLE = object()

        class SnapBadEnum(Table):
            shape: Field[Shape]

        with pytest.raises(TypeError, match=r"snap_bad_enum\.shape: no SQL mapping"):
            models_to_schema_state([SnapBadEnum])

    def test_optional_field_is_nullable(self):
        class SnapMaybe(Table):
            name: Field[str | None]

        col = models_to_schema_state([SnapMaybe]).tables["snap_maybe"].columns["name"]
        assert col.type == "TEXT"
        assert col.nullable is True

    def test_views_are_skipped(self):
        class SnapVisibleThing(View):
            id: Field[int]

        state = models_to_schema_state([SnapVisibleThing])
        assert state.tables == {}


class TestSnapshotExtensionsAndSchemas:
    def test_extensions_unioned_across_models(self):
        class SnapA(Table):
            __meta__ = TableMeta(extensions=("pgcrypto",))
            x: Field[str]

        class SnapB(Table):
            __meta__ = TableMeta(extensions=("uuid-ossp", "pgcrypto"))
            y: Field[str]

        state = models_to_schema_state([SnapA, SnapB])
        assert state.extensions == {"pgcrypto", "uuid-ossp"}

    def test_schemas_collected_from_meta_excluding_public_and_none(self):
        class SnapAuditEvent(Table):
            __meta__ = TableMeta(schema="audit")
            x: Field[str]

        class SnapReport(Table):
            __meta__ = TableMeta(schema="reporting")
            y: Field[str]

        class SnapPublic(Table):
            __meta__ = TableMeta(schema="public")
            z: Field[str]

        class SnapNoSchema(Table):
            w: Field[str]

        state = models_to_schema_state(
            [SnapAuditEvent, SnapReport, SnapPublic, SnapNoSchema]
        )
        assert state.schemas == {"audit", "reporting"}

    def test_no_extensions_or_schemas_when_unset(self):
        class SnapPlain(Table):
            x: Field[str]

        state = models_to_schema_state([SnapPlain])
        assert state.extensions == set()
        assert state.schemas == set()

    def test_default_schema_stored_as_public_in_table_state(self):
        class SnapDefaultSchema(Table):
            __meta__ = TableMeta(table="snap_default_schema")
            x: Field[str]

        state = models_to_schema_state([SnapDefaultSchema])
        assert state.tables["snap_default_schema"].schema == "public"

    def test_explicit_schema_none_stored_as_none_in_table_state(self):
        class SnapNoSchema(Table):
            __meta__ = TableMeta(table="snap_no_schema", schema=None)
            x: Field[str]

        state = models_to_schema_state([SnapNoSchema])
        assert state.tables["snap_no_schema"].schema is None



class _Circle(JsonStruct):
    radius: float


class _Square(JsonStruct, tag="square"):
    side: float


class _Plain(msgspec.Struct):
    x: int


type _Extra = _Circle | _Square
type _OneStruct = _Circle
type _Amount = Decimal
type _Mixed = _Circle | int
type _Ids = list[int]
type _PlainAlias = _Plain


class TestJsonStructColumns:
    """A JsonStruct, a union of them, or a `type` alias of either is one JSONB column."""

    def test_a_union_of_json_structs_is_jsonb_and_keeps_every_member(self):
        class SnapStructUnion(Table):
            extra: Field[_Circle | _Square]
            maybe: Field[_Circle | _Square | None]

        cols = models_to_schema_state([SnapStructUnion]).tables["snap_struct_union"].columns
        assert (cols["extra"].type, cols["extra"].nullable) == ("JSONB", False)
        assert (cols["maybe"].type, cols["maybe"].nullable) == ("JSONB", True)
        assert SnapStructUnion.extra.python_type == _Circle | _Square
        assert SnapStructUnion.maybe.python_type == _Circle | _Square

    def test_a_single_json_struct_is_jsonb(self):
        class SnapOneStruct(Table):
            extra: Field[_Circle]

        assert models_to_schema_state([SnapOneStruct]).tables["snap_one_struct"].columns["extra"].type == "JSONB"

    def test_a_type_alias_of_json_structs_is_jsonb(self):
        class SnapStructAlias(Table):
            extra: Field[_Extra]
            one: Field[_OneStruct]
            maybe: Field[_Extra | None]

        cols = models_to_schema_state([SnapStructAlias]).tables["snap_struct_alias"].columns
        assert cols["extra"].type == "JSONB"
        assert cols["one"].type == "JSONB"
        assert (cols["maybe"].type, cols["maybe"].nullable) == ("JSONB", True)

    @pytest.mark.parametrize(
        "column",
        [_Amount, _Mixed, _Ids, _PlainAlias, _Plain, JsonStruct],
        ids=["alias-primitive", "alias-mixed", "alias-list", "alias-plain-struct", "plain-struct", "base-itself"],
    )
    def test_anything_but_json_structs_is_refused(self, column: object):
        class SnapBadColumn(Table):
            extra: Field[column]  # pyright: ignore[reportInvalidTypeForm]

        with pytest.raises(TypeError, match="JsonStruct"):
            models_to_schema_state([SnapBadColumn])

    def test_a_union_whose_members_share_a_tag_cannot_be_declared(self):
        class _Twin(JsonStruct, tag="square"):
            other: str

        with pytest.raises(TypeError, match="unique `tag`"):

            class SnapTwinTags(Table):  # pyright: ignore[reportUnusedClass]
                extra: Field[_Square | _Twin]

    def test_a_json_struct_is_tagged_by_its_class_name_unless_it_names_one(self):
        assert msgspec.json.encode(_Circle(1.0)) == b'{"type":"_Circle","radius":1.0}'
        assert msgspec.json.encode(_Square(2.0)) == b'{"type":"square","side":2.0}'
