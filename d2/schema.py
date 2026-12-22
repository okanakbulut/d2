
import re
import types
import typing
from enum import Enum
from typing import Any, ClassVar, Self, TypeVar, cast, overload

import msgspec
import pypika
import pypika.functions
import pypika.queries
import pypika.terms
from pypika.utils import format_alias_sql, format_quotes

from .expr import CosineDistance, Expr, Rows, RowJson, Sorted, VectorValue
from .filter import Filter, AnyFilter
from .model import FieldDef, TableMeta, INFER, is_json_struct
from .dialect import Dialect, PostgresDialect
from .vector import Precision, Vector
if typing.TYPE_CHECKING:
    from .admin import Sequence
from .query import Exists, InsertQuery, UpdateQuery, DeleteQuery, JoinClause, ScalarSubquery


class JsonMode(str, Enum):
    DECODED = "decoded"
    RAW = "raw"


_QUERY_STATE_KEYS: tuple[str, ...] = (
    "__columns__",
    "__filters__",
    "__orderings__",
    "__row_limit__",
    "__row_offset__",
    "__is_distinct__",
    "__distinct_on__",
    "__lock__",
    "__joins__",
    "__group_bys__",
    "__havings__",
    "__alias__",
    "__inner__",
    "__union_left__",
    "__union_right__",
    "__set_op__",
    "__ctes__",
    "__recursive__",
    "__prefetches__",
    "__as_json__",
)

_DEFAULTS: dict[str, Any] = {
    "__columns__": (),
    "__filters__": (),
    "__orderings__": (),
    "__row_limit__": None,
    "__row_offset__": None,
    "__is_distinct__": False,
    "__distinct_on__": (),
    "__lock__": "",
    "__joins__": (),
    "__group_bys__": (),
    "__havings__": (),
    "__alias__": None,
    "__inner__": None,
    "__union_left__": None,
    "__union_right__": None,
    "__set_op__": "",
    "__ctes__": (),
    "__recursive__": False,
    "__prefetches__": (),
    "__as_json__": None,
}


class NamespacedField(pypika.Field):
    """pypika Field that always renders as [alias_or_table].column."""

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        kwargs.pop("with_namespace", None)
        quote_char = kwargs.pop("quote_char", None)

        field_sql = format_quotes(self.name, quote_char)

        if self.table:
            tbl = cast(pypika.Table, self.table)
            ref_name = getattr(tbl, "alias", None) or tbl.get_table_name()
            table_sql = format_quotes(ref_name, quote_char)
            field_sql = f"{table_sql}.{field_sql}"

        field_alias = getattr(self, "alias", None)
        if with_alias:
            return format_alias_sql(field_sql, field_alias, quote_char=quote_char, **kwargs)
        return field_sql

T = TypeVar("T")
_U = TypeVar("_U")  # function-scoped, for the factory staticmethods below


class Field(Expr[T], frozen=True, eq=False):
    """A column proxy: carries a column's identity and builds expressions from it.

    One of these is resident for every column of every entity for the life of
    the process, so the struct layout matters: it drops the per-instance
    ``__dict__``, which was four fifths of the object. ``frozen`` supplies the
    immutability that a ``__setattr__`` guard used to, and ``eq`` is off because
    ``__eq__`` builds a :class:`Filter` rather than comparing.
    """

    column_name: str
    python_type: type[T]  # pyright: ignore[reportIncompatibleMethodOverride]
    field_def: FieldDef
    pika_field: pypika.Field

    @overload
    def __get__(self, obj: None, objtype: type) -> "Field[T]": ...
    @overload
    def __get__(self, obj: object, objtype: type) -> T: ...
    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        return self

    def __eq__(self, other: Any) -> Any:
        if isinstance(other, Field):
            return Filter(field=self, value=other, op="col_eq")
        return Filter(field=self, value=other)

    @property
    def output_name(self) -> str:
        return getattr(self.pika_field, "alias", None) or self.column_name

    def aliased(self, alias: str) -> "Field[T]":
        return Field(
            self.column_name, self.python_type, self.field_def,
            self.pika_field.as_(alias),
        )

    def cosine_distance(self, other: "Vector | Expr[Any]") -> "Expr[float]":
        return CosineDistance(self, _typed(self, other))

    def count(self, distinct: bool = False) -> "Field[int]":
        term = pypika.functions.Count(self.pika_field)
        if distinct:
            term = term.distinct()
        return _AggField.of(int, term)

    def sum(self) -> "Field[T]":
        return _AggField.of(self.python_type, pypika.functions.Sum(self.pika_field))

    def min(self) -> "Field[T]":
        return _AggField.of(self.python_type, pypika.functions.Min(self.pika_field))

    def max(self) -> "Field[T]":
        return _AggField.of(self.python_type, pypika.functions.Max(self.pika_field))

    def avg(self) -> "Field[float]":
        return _AggField.of(float, pypika.functions.Avg(self.pika_field))

    def to_term(self, params: list[Any], dialect: Any) -> Any:
        return self.pika_field

    def sequence(self) -> "Sequence":
        """The sequence behind this serial column."""
        from .admin import Sequence

        return Sequence(self)

    def __hash__(self) -> int:
        return hash(self.column_name)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.column_name!r})"


class _AggField(Field[T], frozen=True, eq=False):
    """A Field backed by a pypika aggregate (or scalar) term."""

    @staticmethod
    def of(python_type: type[_U], pika_term: pypika.terms.Term) -> "_AggField[_U]":
        return _AggField("", python_type, FieldDef(), cast(pypika.Field, pika_term))

    def aliased(self, alias: str) -> Field[T]:
        return _AggField.of(self.python_type, self.pika_field.as_(alias))


class _PgBuilder(pypika.queries.QueryBuilder):
    """pypika's builder, with PostgreSQL's ``DISTINCT ON (…)`` and ``FOR UPDATE SKIP LOCKED``."""

    _distinct_on: list[Any] = []
    _lock: str = ""

    def _distinct_sql(self, **kwargs: Any) -> str:
        if self._distinct_on:
            return "DISTINCT ON (" + ",".join(t.get_sql(**kwargs) for t in self._distinct_on) + ") "
        return super()._distinct_sql(**kwargs)

    def _for_update_sql(self, **kwargs: Any) -> str:
        return " " + self._lock if self._lock else ""


class _PgQuery(pypika.Query):
    @classmethod
    def _builder(cls, **kwargs: Any) -> pypika.queries.QueryBuilder:
        return _PgBuilder(**kwargs)


class _RawTerm(pypika.terms.Term):
    """A pypika Term that emits a pre-built SQL string verbatim."""

    def __init__(self, sql: str) -> None:
        super().__init__(alias=None)
        self._sql = sql

    def get_sql(self, **kwargs: Any) -> str:
        return self._sql


class _ExcludedTerm(pypika.terms.Term):
    """Renders as EXCLUDED."column" — EXCLUDED is a keyword, not a quoted table name."""

    def __init__(self, column_name: str) -> None:
        super().__init__(alias=None)
        self._col = column_name

    def get_sql(self, **kwargs: Any) -> str:
        quote_char = kwargs.get("quote_char", None)
        col = format_quotes(self._col, quote_char)
        return f"EXCLUDED.{col}"


def excluded(proxy: "Field[T]") -> "Field[T]":
    """Clone a FieldProxy that renders as EXCLUDED."column" in ON CONFLICT DO UPDATE."""
    return type(proxy)(
        proxy.column_name, proxy.python_type, proxy.field_def,
        cast(pypika.Field, _ExcludedTerm(proxy.column_name)),
    )


class _WasInserted(Expr[bool], frozen=True, eq=False):
    """``xmax = 0``: a row an upsert inserted, not one it updated."""

    table: Any  # pypika.Table

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Any) -> Any:
        return NamespacedField("xmax", table=self.table) == 0


Column = Field  # alias


class PrimaryKey(Field[T], frozen=True, eq=False):
    pass


class Unique(Field[T], frozen=True, eq=False):
    pass


class Index(Field[T], frozen=True, eq=False):
    pass


class ForeignKey(Field[T], frozen=True, eq=False):
    pass


_FIELD_FLAGS: dict[type, dict[str, bool]] = {
    PrimaryKey: {},
    Unique: {"unique": True},
    Index: {"index": True},
    ForeignKey: {},
    Field: {},
}


def _precision(column: Any) -> Precision:
    return column.field_def.precision or Precision.FULL


def _typed(column: Any, value: Any) -> Any:
    """A Vector as a value of ``column``'s precision; anything else as it is."""
    return VectorValue(value, _precision(column)) if isinstance(value, Vector) and isinstance(column, Field) else value


def primary_key_field(model: type) -> "Field[Any] | None":
    """The model's PrimaryKey proxy, or None when it declares no primary key."""
    fields = cast("tuple[Field[Any], ...]", getattr(model, "__fields__", ()))
    return next((f for f in fields if isinstance(f, PrimaryKey)), None)


def _infer_table_name(class_name: str) -> str:
    name = re.sub(r"Model$", "", class_name)
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _infer_schema(module: str) -> str | None:
    parts = module.split(".")
    try:
        idx = parts.index("models")
        return parts[idx - 1] if idx > 0 else None
    except ValueError:
        return None


def _parse_fields(model: type) -> list[tuple[str, type, FieldDef, type[Field[Any]]]]:
    hints = typing.get_type_hints(model, include_extras=True)
    result: list[tuple[str, type, FieldDef, type[Field[Any]]]] = []

    for attr_name, hint in hints.items():
        if attr_name.startswith("_"):
            continue

        origin = typing.get_origin(hint)
        nullable = False
        if origin is not None and isinstance(origin, type) and issubclass(origin, Field):
            args = typing.get_args(hint)
            inner: Any = args[0] if args else type(None)
            inner_origin = typing.get_origin(inner)
            if inner_origin is typing.Union or inner_origin is types.UnionType:
                union_args = [a for a in typing.get_args(inner) if a is not type(None)]
                if len(union_args) != len(typing.get_args(inner)):
                    nullable = True
                kept = cast(Any, typing.Union[*union_args]) if len(union_args) > 1 else None
                if kept is not None and is_json_struct(kept):
                    # A union of JsonStructs is one JSONB column: keep every member.
                    inner = kept
                else:
                    inner = union_args[0] if union_args else type(None)
            if is_json_struct(inner):
                # msgspec refuses a union whose members share a tag only when it first
                # decodes one; ask it now, so the model fails where it is declared.
                msgspec.json.Decoder(inner)
            python_type: type = inner
            field_cls: type[Field[Any]] = cast("type[Field[Any]]", origin)
        elif isinstance(hint, type) and issubclass(hint, Field):
            python_type = type(None)
            field_cls = cast("type[Field[Any]]", hint)
        else:
            continue

        base_flags = _FIELD_FLAGS.get(field_cls, {})
        unique = base_flags.get("unique", False)
        index = base_flags.get("index", False)
        col_name_override: str | None = None
        references: type | None = None

        # PrimaryKey[Table] is not allowed — use a separate id and ForeignKey(unique=True)
        if issubclass(field_cls, PrimaryKey) and hasattr(python_type, "__fields__"):
            raise TypeError(
                f"{field_cls.__name__}[{python_type.__name__}] is not allowed. "
                "Use a separate id: PrimaryKey[int] and a ForeignKey with unique=True instead."
            )

        # ForeignKey[Model] — resolve the referenced model's PK type
        if issubclass(field_cls, ForeignKey) and hasattr(python_type, "__fields__"):
            referenced_model = python_type
            pk_proxy = primary_key_field(referenced_model)
            python_type = pk_proxy.python_type if pk_proxy else int
            references = referenced_model

        class_default = vars(model).get(attr_name)
        fd_default = class_default if isinstance(class_default, FieldDef) else None

        if fd_default is not None:
            col_name_override = fd_default.name
            if fd_default.unique:
                unique = True
            if fd_default.index:
                index = True

        dimensions = fd_default.dimensions if fd_default is not None else None
        precision = fd_default.precision if fd_default is not None else None
        if python_type is Vector and (dimensions is None or dimensions < 1):
            raise TypeError(f"{model.__name__}.{attr_name} is a Vector: say its size with field(dimensions=...), 1 or more")
        if python_type is not Vector and dimensions is not None:
            raise TypeError(f"{model.__name__}.{attr_name} is not a Vector, so it has no dimensions")
        if python_type is not Vector and precision is not None:
            raise TypeError(f"{model.__name__}.{attr_name} is not a Vector, so it has no precision")

        fd = FieldDef(
            default=fd_default.default if fd_default is not None else None,
            unique=unique,
            index=index,
            name=col_name_override,
            nullable=nullable,
            references=references,
            on_delete=fd_default.on_delete if fd_default is not None else None,
            on_update=fd_default.on_update if fd_default is not None else None,
            dimensions=dimensions,
            precision=precision,
        )
        result.append((attr_name, python_type, fd, field_cls))

    return result


def _setup_table(cls: Any) -> None:
    meta: TableMeta | None = getattr(cls, "__meta__", None)
    table_name = (meta.table if meta and meta.table else None) or _infer_table_name(cls.__name__)
    if meta is None or meta.schema is INFER:
        schema_name = _infer_schema(getattr(cls, "__module__", "") or "") or "public"
    elif meta.schema is None:
        schema_name = None
    else:
        schema_name = meta.schema

    pika_table = pypika.Table(table_name, schema=schema_name) if schema_name else pypika.Table(table_name)

    fields = _parse_fields(cls)
    field_proxies: list[Field[Any]] = []

    for attr_name, python_type, fd, field_cls in fields:
        col_name = fd.name if fd.name else attr_name
        proxy = field_cls(col_name, python_type, fd, NamespacedField(col_name, table=pika_table))
        setattr(cls, attr_name, proxy)
        field_proxies.append(proxy)

    cls.__table__ = pika_table
    cls.__fields__ = tuple(field_proxies)

    from .migrations.registry import register
    register(cls)


class D2Meta(type):
    def __new__(
        mcs,
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> "D2Meta":
        view_query = kwargs.pop("query", None)
        cls = super().__new__(mcs, name, bases, namespace, **kwargs)
        if "__table__" not in namespace and any(isinstance(b, D2Meta) for b in bases):
            _setup_table(cls)
            if view_query is not None:
                _validate_view_columns(cls, view_query)
                setattr(cls, "__view_query__", view_query)
        return cls


def _validate_view_columns(cls: type, query: Any) -> None:
    """Cross-validate that View body annotations match the query's columns."""
    query_cols = getattr(query, "__columns__", ()) or ()
    body_fields = [
        (f.column_name, f.python_type) for f in getattr(cls, "__fields__", ())
    ]
    for idx, body in enumerate(body_fields):
        if idx >= len(query_cols):
            raise TypeError(
                f"View {cls.__name__!r}: column {body[0]!r} is not present in the query"
            )
        qcol = query_cols[idx]
        qname = qcol.output_name
        qtype = qcol.python_type
        if body[0] != qname:
            raise TypeError(
                f"View {cls.__name__!r}: column {body[0]!r} at position {idx} "
                f"does not match query column {qname!r}"
            )
        if body[1] is not qtype:
            raise TypeError(
                f"View {cls.__name__!r}: column {body[0]!r} has type "
                f"{body[1].__name__!r} but query column has type {qtype.__name__!r}"
            )
    if len(body_fields) != len(query_cols):
        extra = query_cols[len(body_fields)]
        ename = extra.output_name
        raise TypeError(
            f"View {cls.__name__!r}: query column {ename!r} is not declared on the View body"
        )


class Entity(metaclass=D2Meta):
    """Base for all d2-managed database objects. Do not use directly — subclass Table or View."""

    __table__: ClassVar[pypika.Table]
    __fields__: ClassVar[tuple[Field[Any], ...]]

    # Query state defaults — inherited by all subclasses and overridden per-clone
    __columns__: ClassVar[tuple[Field[Any], ...]] = ()
    __filters__: ClassVar[tuple[Filter, ...]] = ()
    __orderings__: ClassVar[tuple[Sorted, ...]] = ()
    __row_limit__: ClassVar[int | None] = None
    __row_offset__: ClassVar[int | None] = None
    __is_distinct__: ClassVar[bool] = False
    __distinct_on__: ClassVar[tuple[Expr[Any], ...]] = ()
    __lock__: ClassVar[str] = ""
    __joins__: ClassVar[tuple[JoinClause, ...]] = ()
    __group_bys__: ClassVar[tuple[Field[Any], ...]] = ()
    __havings__: ClassVar[tuple[AnyFilter, ...]] = ()
    __alias__: ClassVar[str | None] = None
    __inner__: ClassVar[Any] = None
    __union_left__: ClassVar[Any] = None
    __union_right__: ClassVar[Any] = None
    __set_op__: ClassVar[str] = ""
    __ctes__: ClassVar[tuple[Any, ...]] = ()
    __recursive__: ClassVar[bool] = False
    __prefetches__: ClassVar[tuple[Any, ...]] = ()
    __as_json__: ClassVar[JsonMode | None] = None

    @classmethod
    def clone(cls) -> type[Self]:
        """Create a shallow copy of this entity type, copying all query state."""
        ns: dict[str, Any] = {
            "__table__": cls.__table__,
            "__fields__": cls.__fields__,
        }
        for key in _QUERY_STATE_KEYS:
            ns[key] = getattr(cls, key, _DEFAULTS[key])
        for attr, val in vars(cls).items():
            if isinstance(val, Field):
                ns[attr] = val
        return cast(type[Self], D2Meta(cls.__name__, (cls,), ns))

    @classmethod
    def aliased(cls, alias: str) -> type[typing.Any]:
        """Return this table under another name, for a self-join.

        Naming a *query* is :meth:`Query.aliased`, which is a different job: it
        turns a query into a relation. That used to be this method's other half,
        reached when the entity carried query state -- but a query is no longer
        a subclass of its entity, so nothing arrives here with columns on it.
        """
        alias_table = pypika.Table(alias)
        ns: dict[str, Any] = {"__table__": alias_table, "__fields__": ()}
        for key in _QUERY_STATE_KEYS:
            ns[key] = _DEFAULTS[key]
        ns["__alias__"] = alias
        ns["__inner__"] = None

        orig_table = cls.__table__
        real_name: str = getattr(orig_table, "_table_name", "")
        schema_obj: Any = getattr(orig_table, "_schema", None)
        pika_table = pypika.Table(real_name, schema=schema_obj).as_(alias)
        ns["__table__"] = pika_table
        new_fields: list[Field[Any]] = []
        for attr, val in vars(cls).items():
            if isinstance(val, Field):
                fval = cast(Field[Any], val)
                new_pika = NamespacedField(fval.column_name, table=pika_table)
                new_proxy: Field[Any] = type(fval)(fval.column_name, fval.python_type, fval.field_def, new_pika)
                ns[attr] = new_proxy
                new_fields.append(new_proxy)
        ns["__fields__"] = tuple(new_fields)

        return cast(type[Self], D2Meta(cls.__name__, (cls,), ns))


class Query(msgspec.Struct, frozen=True):
    """A query under construction: which entity, and what has been said about it.

    Query state used to live in eighteen dunders on a *subclass* of the entity,
    so every builder step called ``Entity.clone()`` and built a whole new Python
    class through :class:`D2Meta`. Three quarters of a step's cost was
    ``type.__new__`` alone, and because ``clone()`` passed ``bases=(cls,)`` each
    step subclassed the one before it -- the MRO grew with the chain, so the
    eighth ``.where()`` on a twenty-field table cost half again what the first
    one did.

    Holding the state beside the entity rather than on a copy of it makes a step
    one ``msgspec.structs.replace``: about fifty times cheaper, and flat in the
    length of the chain. The entity is carried by reference, so the ``Field``
    proxies that used to be re-copied on every step never move at all.

    The dunder spellings survive as read-only properties, because an aliased
    relation is still a class (see :meth:`aliased`) and the same call sites read
    both -- a join target, a CTE body, a prefetch child. Inside this class the
    plain field is used; the properties are for everyone else.
    """

    entity: Any
    columns: tuple[Expr[Any], ...] = ()
    filters: tuple[AnyFilter, ...] = ()
    orderings: tuple[Sorted, ...] = ()
    row_limit: int | None = None
    row_offset: int | None = None
    is_distinct: bool = False
    distinct_exprs: tuple[Expr[Any], ...] = ()
    lock: str = ""  # "", "FOR UPDATE" or "FOR UPDATE SKIP LOCKED"
    joins: tuple[JoinClause, ...] = ()
    group_bys: tuple[Expr[Any], ...] = ()
    havings: tuple[AnyFilter, ...] = ()
    alias: str | None = None
    inner: Any = None
    union_left: Any = None
    union_right: Any = None
    set_op: str = ""
    ctes: tuple[Any, ...] = ()
    recursive: bool = False
    prefetches: tuple[Any, ...] = ()
    as_json: JsonMode | None = None

    # -- the dunder spellings, for call sites that also see alias classes -----

    @property
    def __table__(self) -> pypika.Table:
        return cast(pypika.Table, self.entity.__table__)

    @property
    def __fields__(self) -> tuple[Any, ...]:
        # A set operation reports the columns of its left arm: that is what
        # `aliased()` remaps when a union is given a name.
        if self.union_left is not None:
            return self.union_left.__columns__ or self.union_left.__fields__
        return self.columns or cast(tuple[Any, ...], self.entity.__fields__)

    @property
    def __columns__(self) -> tuple[Expr[Any], ...]:
        return self.columns

    @property
    def __alias__(self) -> str | None:
        return self.alias

    @property
    def __inner__(self) -> Any:
        return self.inner

    @property
    def __union_left__(self) -> Any:
        return self.union_left

    @property
    def __union_right__(self) -> Any:
        return self.union_right

    @property
    def __set_op__(self) -> str:
        return self.set_op

    @property
    def __row_limit__(self) -> int | None:
        return self.row_limit

    @property
    def __row_offset__(self) -> int | None:
        return self.row_offset

    @property
    def __as_json__(self) -> JsonMode | None:
        return self.as_json

    @property
    def __filters__(self) -> tuple[AnyFilter, ...]:
        return self.filters

    @property
    def __orderings__(self) -> tuple[Sorted, ...]:
        return self.orderings

    @property
    def __joins__(self) -> tuple[JoinClause, ...]:
        return self.joins

    @property
    def __group_bys__(self) -> tuple[Expr[Any], ...]:
        return self.group_bys

    @property
    def __havings__(self) -> tuple[AnyFilter, ...]:
        return self.havings

    @property
    def __is_distinct__(self) -> bool:
        return self.is_distinct

    @property
    def __distinct_on__(self) -> tuple[Expr[Any], ...]:
        return self.distinct_exprs

    @property
    def __lock__(self) -> str:
        return self.lock

    @property
    def __ctes__(self) -> tuple[Any, ...]:
        return self.ctes

    @property
    def __recursive__(self) -> bool:
        return self.recursive

    @property
    def __prefetches__(self) -> tuple[Any, ...]:
        return self.prefetches

    # -- builder --------------------------------------------------------------

    def select(self, *proxies: Expr[Any]) -> "Query":
        return msgspec.structs.replace(self, columns=proxies)

    def count(self) -> "Query":
        """Count the rows this query would return: ``SELECT COUNT(*)``."""
        return msgspec.structs.replace(self, columns=(Rows.count(),))

    def select_all(self) -> "Query":
        return msgspec.structs.replace(self, columns=self.entity.__fields__)

    def where(self, filter: AnyFilter) -> "Query":
        return msgspec.structs.replace(self, filters=self.filters + (filter,))

    def order_by(self, *fields: Expr[Any] | Sorted, desc: bool = False) -> "Query":
        orderings = tuple(f if isinstance(f, Sorted) else Sorted(f, desc) for f in fields)
        return msgspec.structs.replace(self, orderings=self.orderings + orderings)

    def limit(self, n: int) -> "Query":
        return msgspec.structs.replace(self, row_limit=n)

    def offset(self, n: int) -> "Query":
        return msgspec.structs.replace(self, row_offset=n)

    def distinct(self) -> "Query":
        return msgspec.structs.replace(self, is_distinct=True)

    def distinct_on(self, *exprs: Expr[Any]) -> "Query":
        """``SELECT DISTINCT ON (…)``: the first row of each group, by this query's ORDER BY."""
        return msgspec.structs.replace(self, distinct_exprs=self.distinct_exprs + exprs)

    def for_update(self, *, skip_locked: bool = False) -> "Query":
        """Lock the rows read: ``FOR UPDATE``, or ``FOR UPDATE SKIP LOCKED`` to pass over locked ones."""
        return msgspec.structs.replace(self, lock="FOR UPDATE SKIP LOCKED" if skip_locked else "FOR UPDATE")

    def _join(self, other: Any, on: AnyFilter | None, kind: str, lateral: bool) -> "Query":
        if on is None and kind != "cross" and not lateral:
            raise TypeError(f"a {kind} join needs `on=`; only a lateral join may leave it out (ON TRUE)")
        table = other if getattr(other, "__inner__", None) is not None else other.__table__
        return msgspec.structs.replace(self, joins=self.joins + (JoinClause(table, on, kind, lateral),))

    def join(self, other: Any, *, on: AnyFilter | None = None, lateral: bool = False) -> "Query":
        return self._join(other, on, "inner", lateral)

    def left_join(self, other: Any, *, on: AnyFilter | None = None, lateral: bool = False) -> "Query":
        return self._join(other, on, "left", lateral)

    def right_join(self, other: Any, *, on: AnyFilter | None = None, lateral: bool = False) -> "Query":
        return self._join(other, on, "right", lateral)

    def cross_join(self, other: Any, *, lateral: bool = False) -> "Query":
        return self._join(other, None, "cross", lateral)

    def group_by(self, *proxies: Expr[Any]) -> "Query":
        return msgspec.structs.replace(self, group_bys=self.group_bys + proxies)

    def having(self, criterion: AnyFilter) -> "Query":
        return msgspec.structs.replace(self, havings=self.havings + (criterion,))

    def prefetch(self, *children: Any) -> "Query":
        return msgspec.structs.replace(self, prefetches=self.prefetches + children)

    def json(self, *, raw: bool = False) -> "Query":
        return msgspec.structs.replace(self, as_json=JsonMode.RAW if raw else JsonMode.DECODED)

    def as_scalar(self) -> "ScalarSubquery":
        """This query as a value: its one column of its one row."""
        from .query import ScalarSubquery

        return ScalarSubquery(inner=self)

    def as_array(self) -> "Expr[list[Any]]":
        """This query's one column as an array: ``ARRAY(subquery)``."""
        from .query import ArraySubquery

        return ArraySubquery(inner=self)

    def exists(self) -> "Exists":
        """Whether this query returns any row: ``EXISTS (subquery)``."""
        from .query import Exists

        return Exists(inner=self)

    def _set_op(self, other: Any, op: str) -> "Query":
        # Everything else resets: the operands carry their own state, and what
        # is said after the operator (ORDER BY, LIMIT) applies to the result.
        return Query(entity=self.entity, union_left=self, union_right=other, set_op=op)

    def union(self, other: Any, *, all: bool = False) -> "Query":
        return self._set_op(other, "UNION ALL" if all else "UNION")

    def intersect(self, other: Any) -> "Query":
        return self._set_op(other, "INTERSECT")

    def exclude(self, other: Any) -> "Query":
        return self._set_op(other, "EXCEPT")

    def aliased(self, alias: str) -> type[Any]:
        """Name this query so it can be joined to, or used as a CTE.

        A class rather than another :class:`Query`, because the result is a
        *relation* and not a query under construction: callers reach through it
        for columns (``sub.total``), and a join target is detected by being a
        type. Naming a query happens once per query, so the class construction
        this costs is not on the builder's hot path.
        """
        return relation(self.entity, alias, self, self.__fields__)

    # -- rendering ------------------------------------------------------------

    def as_pypika(self, params: list[Any], dialect: Dialect, cte_names: frozenset[str] = frozenset()) -> Any:
        pika_cols: list[Any] = []
        for child in self.prefetches:
            alias: str = child.__alias__
            inner: Any = child.__inner__
            inner_pika = inner.as_pypika(params, dialect, cte_names)
            inner_sql = inner_pika.get_sql(quote_char='"')
            if inner.__row_limit__ == 1:
                prefetch_sql = f"(SELECT row_to_json(t) FROM ({inner_sql}) t) AS \"{alias}\""
            else:
                prefetch_sql = f"(SELECT COALESCE(json_agg(t),'[]'::json) FROM ({inner_sql}) t) AS \"{alias}\""
            pika_cols.append(_RawTerm(prefetch_sql))
        from .expr import SetFunction, SqlItem, sort_term

        distinct_on = [e.to_term(params, dialect) for e in self.distinct_exprs]
        pika_cols = [col.to_term(params, dialect) for col in self.columns] + pika_cols
        source: Any = self.entity.__table__
        if isinstance(self.inner, SetFunction) and self.alias is not None:
            source = SqlItem(self.inner.from_sql(self.alias, params, dialect))
        elif isinstance(self.inner, Query) and self.alias is not None and self.alias not in cte_names:
            body = (
                self.inner._build_set_op(params, dialect)
                if self.inner.union_left is not None
                else self.inner.as_pypika(params, dialect, cte_names).get_sql(quote_char='"')
            )
            source = SqlItem(f'({body}) "{self.alias}"')
        q = _PgQuery.from_(source).select(*pika_cols)
        q._distinct_on = distinct_on  # pyright: ignore[reportAttributeAccessIssue]
        q._lock = self.lock  # pyright: ignore[reportAttributeAccessIssue]
        if self.is_distinct:
            q = q.distinct()
        if self.lock:
            q = q.for_update()
        for jc in self.joins:
            q = jc.apply_to(q, params, dialect, cte_names)
        # Parameters are numbered as they are rendered, so render in the order SQL reads.
        for f in self.filters:
            q = q.where(f.to_term(params, dialect))
        for gb in self.group_bys:
            q = q.groupby(gb.to_term(params, dialect))
        for h in self.havings:
            q = q.having(h.to_term(params, dialect))
        for o in self.orderings:
            q = q.orderby(sort_term(o, params, dialect, explicit_asc=True))
        if self.row_limit is not None:
            q = q.limit(self.row_limit)
        if self.row_offset is not None:
            q = q.offset(self.row_offset)
        return q

    def _build_set_op(self, params: list[Any], dialect: Dialect) -> str:
        def operand(q: Any) -> str:
            # An operand that is itself a set operation renders as one, not as an empty select.
            if getattr(q, "__union_left__", None) is not None:
                return q._build_set_op(params, dialect)
            return q.as_pypika(params, dialect).get_sql(quote_char='"')

        left_sql = operand(self.union_left)
        right_sql = operand(self.union_right)
        sql = f"({left_sql}) {self.set_op} ({right_sql})"
        if self.orderings:
            parts: list[str] = []
            for o in self.orderings:
                direction = "DESC" if o.descending else "ASC"
                parts.append(f'"{o.expr.output_name}" {direction}' + (f" NULLS {o.nulls}" if o.nulls else ""))
            sql += " ORDER BY " + ", ".join(parts)
        if self.row_limit is not None:
            sql += f" LIMIT {self.row_limit}"
        if self.row_offset is not None:
            sql += f" OFFSET {self.row_offset}"
        return sql

    def build(self, dialect: Dialect = PostgresDialect()) -> tuple[str, tuple[Any, ...]]:
        if self.ctes:
            return self._build_with(dialect)
        params: list[Any] = []
        if self.as_json is not None and self.alias is not None and self.inner is not None:
            # .aliased("x").json(): wrap inner query in json_build_object(alias, json_agg(...))
            inner = self.inner
            if getattr(inner, "__union_left__", None) is not None:
                inner_sql = inner._build_set_op(params, dialect)
            else:
                inner_sql = inner.as_pypika(params, dialect).get_sql(quote_char='"')
            cast_to = "::text" if self.as_json is JsonMode.RAW else ""
            sql = (
                f"SELECT json_build_object('{self.alias}',COALESCE(json_agg(t),'[]'::json))"
                f"{cast_to} FROM ({inner_sql}) t"
            )
            return sql, tuple(params)
        if self.union_left is not None:
            sql = self._build_set_op(params, dialect)
        else:
            sql = self.as_pypika(params, dialect).get_sql(quote_char='"')
        if self.as_json is not None:
            cast_to = "::text" if self.as_json is JsonMode.RAW else ""
            sql = f"SELECT row_to_json(t){cast_to} FROM ({sql}) t"
        return sql, tuple(params)

    def _build_with(self, dialect: Dialect = PostgresDialect()) -> tuple[str, tuple[Any, ...]]:
        params: list[Any] = []
        prefix, cte_names = render_ctes(self.ctes, self.recursive, params, dialect)
        main_sql = self.as_pypika(params, dialect, cte_names).get_sql(quote_char='"')
        return prefix + main_sql, tuple(params)


def relation(entity: Any, alias: str, inner: Any, columns: tuple[Any, ...]) -> type[Any]:
    """A named relation over ``inner`` -- a query, or a write's RETURNING -- whose columns are ``columns``."""
    alias_table = pypika.Table(alias)
    ns: dict[str, Any] = {"__table__": alias_table, "__fields__": ()}
    for key in _QUERY_STATE_KEYS:
        ns[key] = _DEFAULTS[key]
    ns["__alias__"] = alias
    ns["__inner__"] = inner

    new_fields: list[Field[Any]] = []
    for col in columns:
        name: str = col.output_name
        if not name:
            continue
        pika = NamespacedField(name, table=alias_table)
        proxy = Field(name, col.python_type, getattr(col, "field_def", None) or FieldDef(), pika)
        ns[name] = proxy
        new_fields.append(proxy)
    ns["__fields__"] = tuple(new_fields)
    return cast(type[Any], D2Meta(entity.__name__, (entity,), ns))


def render_ctes(ctes: tuple[Any, ...], recursive: bool, params: list[Any], dialect: Dialect) -> tuple[str, frozenset[str]]:
    """``WITH "a" AS (...), ...`` and the CTE names it binds; ``""`` when there are none."""
    from .query import WriteQuery

    cte_names = frozenset(v.__alias__ for v in ctes)
    if not ctes:
        return "", cte_names
    cte_parts: list[str] = []
    for view in ctes:
        inner = view.__inner__
        union_left = getattr(inner, "__union_left__", None)
        if isinstance(inner, WriteQuery):
            body_sql = inner.render(params, dialect, cte_names)
        elif union_left is not None:
            left_sql = union_left.as_pypika(params, dialect, cte_names).get_sql(quote_char='"')
            right_sql = inner.__union_right__.as_pypika(params, dialect, cte_names).get_sql(quote_char='"')
            union_kw = inner.__set_op__ or "UNION"
            body_sql = f"{left_sql} {union_kw} {right_sql}"
        else:
            body_sql = inner.as_pypika(params, dialect, cte_names).get_sql(quote_char='"')
        cte_parts.append(f'"{view.__alias__}" AS ({body_sql})')
    prefix = "WITH RECURSIVE " if recursive else "WITH "
    return prefix + ", ".join(cte_parts) + " ", cte_names


class Selectable(Entity):
    """Mixin that adds SELECT and query-building capability. Inherit via Table or View.

    Each method here only *starts* a query -- it hands the entity to a
    :class:`Query` and lets that carry the chain from there.
    """

    @classmethod
    def _query(cls) -> Query:
        # `aliased()` hands back a class carrying __alias__/__inner__, and the
        # builder may be picked up again from there -- `.aliased("x").json()` is
        # one query, not two -- so a query started on one keeps them.
        return Query(entity=cls, alias=cls.__alias__, inner=cls.__inner__)

    @classmethod
    def select(cls, *proxies: Expr[Any]) -> Query:
        return cls._query().select(*proxies)

    @classmethod
    def select_all(cls) -> Query:
        return cls._query().select_all()

    @classmethod
    def where(cls, filter: AnyFilter) -> Query:
        return cls._query().where(filter)

    @classmethod
    def order_by(cls, *fields: Expr[Any] | Sorted, desc: bool = False) -> Query:
        return cls._query().order_by(*fields, desc=desc)

    @classmethod
    def limit(cls, n: int) -> Query:
        return cls._query().limit(n)

    @classmethod
    def offset(cls, n: int) -> Query:
        return cls._query().offset(n)

    @classmethod
    def distinct(cls) -> Query:
        return cls._query().distinct()

    @classmethod
    def distinct_on(cls, *exprs: Expr[Any]) -> Query:
        return cls._query().distinct_on(*exprs)

    @classmethod
    def for_update(cls, *, skip_locked: bool = False) -> Query:
        return cls._query().for_update(skip_locked=skip_locked)

    @classmethod
    def join(cls, other: Any, *, on: AnyFilter | None = None, lateral: bool = False) -> Query:
        return cls._query().join(other, on=on, lateral=lateral)

    @classmethod
    def left_join(cls, other: Any, *, on: AnyFilter | None = None, lateral: bool = False) -> Query:
        return cls._query().left_join(other, on=on, lateral=lateral)

    @classmethod
    def right_join(cls, other: Any, *, on: AnyFilter | None = None, lateral: bool = False) -> Query:
        return cls._query().right_join(other, on=on, lateral=lateral)

    @classmethod
    def cross_join(cls, other: Any, *, lateral: bool = False) -> Query:
        return cls._query().cross_join(other, lateral=lateral)

    @classmethod
    def group_by(cls, *proxies: Expr[Any]) -> Query:
        return cls._query().group_by(*proxies)

    @classmethod
    def having(cls, criterion: AnyFilter) -> Query:
        return cls._query().having(criterion)

    @classmethod
    def union(cls, other: Any, *, all: bool = False) -> Query:
        return cls._query().union(other, all=all)

    @classmethod
    def intersect(cls, other: Any) -> Query:
        return cls._query().intersect(other)

    @classmethod
    def exclude(cls, other: Any) -> Query:
        return cls._query().exclude(other)

    @classmethod
    def prefetch(cls, *children: Any) -> Query:
        return cls._query().prefetch(*children)

    @classmethod
    def json(cls, *, raw: bool = False) -> Query:
        return cls._query().json(raw=raw)

    @classmethod
    def to_json(cls, *, binary: bool = False) -> Expr[Self]:
        """This relation's whole row as one JSON object: ``to_json("alias")``."""
        tbl = cls.__table__
        name = getattr(tbl, "alias", None) or tbl.get_table_name()
        entity = next((c for c in cls.__mro__ if "__alias__" not in vars(c)), cls)
        return RowJson(name, binary, entity)

    @classmethod
    def as_scalar(cls) -> "ScalarSubquery":
        return cls._query().as_scalar()

    @classmethod
    def as_pypika(cls, params: list[Any], dialect: Dialect, cte_names: frozenset[str] = frozenset()) -> Any:
        return cls._query().as_pypika(params, dialect, cte_names)

    @classmethod
    def build(cls, dialect: Dialect = PostgresDialect()) -> tuple[str, tuple[Any, ...]]:
        return cls._query().build(dialect)


class Writable(Entity):
    """Mixin that adds INSERT/UPDATE/DELETE capability. Inherit via Table, not directly."""

    @classmethod
    def insert(cls, rows: "list[dict[str, Any]] | None" = None, **kwargs: Any) -> InsertQuery:
        from .migrations.snapshot import sql_type_for
        from .query import InsertQuery
        # Removed keyword args fall into **kwargs and would become bogus columns;
        # reject the old parameter explicitly so stale callers fail loudly.
        if "exclude_defaults" in kwargs:
            raise TypeError(
                "exclude_defaults was removed; insert() now sends exactly the columns you pass"
            )
        if rows is not None:
            if not rows:
                raise ValueError("insert requires at least one row")
            first_cols = set(rows[0].keys())
            if any(set(r.keys()) != first_cols for r in rows[1:]):
                raise ValueError("all rows must have a consistent set of columns")
            types = tuple(
                _precision(getattr(cls, col)).sql_type if getattr(cls, col).python_type is Vector
                else sql_type_for(getattr(cls, col).python_type)
                for col in rows[0]
            )
            return InsertQuery(source=cls.__table__, rows=tuple(dict(r) for r in rows), column_types=types, is_many=True, entity=cls)
        row = {col: _typed(getattr(cls, col, None), value) for col, value in kwargs.items()}
        return InsertQuery(source=cls.__table__, rows=(row,), is_many=False, entity=cls)

    @classmethod
    def insert_from(cls, query: Any, columns: "list[Field[Any]] | None" = None) -> InsertQuery:
        """``INSERT INTO this (columns) SELECT ...``; the columns default to the query's output names."""
        from .query import InsertQuery

        names = tuple(c.column_name for c in columns) if columns is not None else tuple(
            c.output_name for c in query.__columns__
        )
        return InsertQuery(source=cls.__table__, select=query, columns=names, entity=cls)

    @classmethod
    def update(cls, **assignments: Any) -> UpdateQuery:
        from .query import UpdateQuery
        col_assignments = tuple(
            (getattr(cls, attr).column_name, _typed(getattr(cls, attr), value))
            for attr, value in assignments.items()
        )
        return UpdateQuery(source=cls.__table__, assignments=col_assignments, entity=cls)

    @classmethod
    def delete(cls) -> DeleteQuery:
        from .query import DeleteQuery
        return DeleteQuery(source=cls.__table__, entity=cls)

    @classmethod
    def was_inserted(cls) -> Expr[bool]:
        """In an upsert's RETURNING: true for a row the insert made, false for one the conflict updated."""
        return _WasInserted(table=cls.__table__)


class Table(Selectable, Writable):
    """Readable and writable database table."""


class View(Selectable):
    """Read-only database view or table."""

    # Populated by ``D2Meta.__new__`` when ``query=`` is supplied.
    __view_query__: ClassVar[Any] = None
