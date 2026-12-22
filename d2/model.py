
import types
import typing
from typing import Any

import msgspec

from .db import DbExpr, ReferentialAction
from .vector import Precision

# Sentinel: "infer schema from module path" — the default when schema is not explicit.
# schema=None means "no schema prefix" (public); schema=INFER means "derive from module".
INFER: Any = object()


class JsonStruct(msgspec.Struct, tag=True, tag_field="type"):
    """Base for a Struct stored as one JSONB column.

    Every subclass is tagged -- by its class name, or by the ``tag=`` it names -- under
    the shared ``type`` field, so a column typed with a union of subclasses reads each
    value back as the member its tag names. The base itself is not a column type.
    """


def is_json_struct(python_type: Any) -> bool:
    """A JsonStruct subclass, or a union made only of them."""
    if isinstance(python_type, typing.TypeAliasType):
        python_type = python_type.__value__
    origin = typing.get_origin(python_type)
    members = typing.get_args(python_type) if origin is typing.Union or origin is types.UnionType else (python_type,)
    return all(isinstance(m, type) and issubclass(m, JsonStruct) and m is not JsonStruct for m in members)


def names_a_struct(python_type: Any) -> bool:
    """Whether any member of the type, or of the alias it is, is a msgspec Struct."""
    if isinstance(python_type, typing.TypeAliasType):
        python_type = python_type.__value__
    origin = typing.get_origin(python_type)
    members = typing.get_args(python_type) if origin is typing.Union or origin is types.UnionType else (python_type,)
    return any(isinstance(m, type) and issubclass(m, msgspec.Struct) for m in members)


class FieldDef(msgspec.Struct, frozen=True):
    default: DbExpr | None = None
    index: bool = False
    unique: bool = False
    name: str | None = None
    nullable: bool = False
    references: type | None = None  # populated by _parse_fields for ForeignKey[Model]
    on_delete: ReferentialAction | None = None
    on_update: ReferentialAction | None = None
    dimensions: int | None = None  # a Vector column's size
    precision: Precision | None = None  # a Vector column's; None is full


def field(
    *,
    default: DbExpr | None = None,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
    name: str | None = None,
    unique: bool = False,
    index: bool = False,
    dimensions: int | None = None,
    precision: Precision | None = None,
) -> Any:
    return FieldDef(
        default=default,
        on_delete=on_delete,
        on_update=on_update,
        name=name,
        unique=unique,
        index=index,
        dimensions=dimensions,
        precision=precision,
    )


class IndexDef(msgspec.Struct, frozen=True):
    columns: tuple[str, ...]
    name: str | None = None
    unique: bool = False
    method: str | None = None
    where: str | None = None  # partial-index predicate (SQL, no leading WHERE)


class TableMeta(msgspec.Struct, frozen=True):
    table: str | None = None
    schema: str | None = INFER  # type: ignore[assignment]  — None = no prefix; default = infer from module
    indexes: tuple[IndexDef, ...] = ()
    extensions: tuple[str, ...] = ()
