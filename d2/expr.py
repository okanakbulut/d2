"""Expressions: one typed node for anything that renders as a value.

A column, a function call, a CASE, a constant, a scalar subquery and a
predicate are all an :class:`Expr`. Each knows its Python type and how to
render itself as a pypika term, binding its values as parameters in the order
they appear. Anywhere a value goes -- the select list, VALUES, SET, RETURNING,
ORDER BY, GROUP BY, either side of a comparison -- takes an Expr or a plain
value, and a plain value is bound as a parameter.
"""

import datetime
import decimal
import typing
import types
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast, overload

import msgspec
import pypika.functions
import pypika.terms
from pypika.utils import format_alias_sql

from .dialect import Dialect
from .vector import Precision, Vector

if TYPE_CHECKING:
    from .filter import Filter

T = TypeVar("T")
_U = TypeVar("_U")


# Python type -> the SQL type a value of it is cast to.
_SQL_TYPES: dict[Any, str] = {
    bool: "BOOLEAN",
    int: "BIGINT",
    str: "TEXT",
    float: "DOUBLE PRECISION",
    decimal.Decimal: "NUMERIC",
    datetime.datetime: "TIMESTAMPTZ",
    datetime.date: "DATE",
    datetime.time: "TIME",
    datetime.timedelta: "INTERVAL",
    bytes: "BYTEA",
    dict: "JSONB",
    list: "JSONB",
    Vector: "VECTOR",
}


def sql_type_of(python_type: Any) -> str | None:
    """The SQL type a value of ``python_type`` is cast to, or None when there is no single one."""
    if python_type in _SQL_TYPES:
        return _SQL_TYPES[python_type]
    origin = typing.get_origin(python_type)
    if origin is list:
        (item,) = typing.get_args(python_type) or (None,)
        inner = _SQL_TYPES.get(item)
        return f"{inner}[]" if inner and inner != "JSONB" else None
    if origin is dict:
        return "JSONB"
    if isinstance(python_type, type):
        for base, name in _SQL_TYPES.items():
            if isinstance(base, type) and base is not bool and issubclass(python_type, base):
                return name
    return None


def bind(value: Any, params: list[Any], dialect: Dialect) -> pypika.terms.Term:
    """Bind ``value`` as the next parameter. A timedelta is cast to INTERVAL: Postgres can't infer it.

    A Vector travels as its text.
    """
    if isinstance(value, Vector):
        return VectorValue(value, Precision.FULL).to_term(params, dialect)
    params.append(value)
    term: pypika.terms.Term = pypika.terms.Parameter(dialect.placeholder(len(params)))
    if isinstance(value, datetime.timedelta):
        term = pypika.functions.Cast(term, "INTERVAL")
    return term


def term_of(value: Any, params: list[Any], dialect: Dialect) -> pypika.terms.Term:
    """Render an Expr as itself and anything else as a bound parameter."""
    if isinstance(value, Expr):
        return value.to_term(params, dialect)
    return bind(value, params, dialect)


def type_of(value: Any) -> Any:
    """The Python type an operand contributes: an Expr's own, or a plain value's class."""
    if isinstance(value, Expr):
        return value.python_type
    kind: Any = cast(Any, type(value))
    return kind


class Expr(msgspec.Struct, Generic[T], frozen=True, eq=False):
    """Anything that renders as a value. Subclasses carry ``python_type``."""

    if TYPE_CHECKING:
        # Declared for the type checker only: a class-level annotation here would
        # make it a struct field of every subclass, ahead of their own.
        @property
        def python_type(self) -> Any: ...

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        raise NotImplementedError

    @property
    def output_name(self) -> str:
        """The column name this expression comes back under; empty when it has none."""
        return ""

    # -- comparisons ----------------------------------------------------------

    def __eq__(self, other: Any) -> "Filter":  # type: ignore[override]
        from .filter import Filter

        return Filter(field=self, value=other)

    def __ne__(self, other: Any) -> "Filter":  # type: ignore[override]
        from .filter import Filter

        return Filter(field=self, value=other, op="ne")

    def __lt__(self, other: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=other, op="lt")

    def __le__(self, other: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=other, op="lte")

    def __gt__(self, other: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=other, op="gt")

    def __ge__(self, other: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=other, op="gte")

    __hash__ = object.__hash__

    def like(self, pattern: Any, escape: str | None = None) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=pattern, op="like" if escape is None else f"like escape {escape}")

    def ilike(self, pattern: str) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=pattern, op="ilike")

    def isin(self, values: Any) -> "Filter":
        """``= ANY($1)`` for a list (one array parameter), ``= ANY(e)`` for an array expression, ``IN (subquery)``."""
        from .filter import Filter

        return Filter(field=self, value=_members(values), op="in")

    def notin(self, values: Any) -> "Filter":
        """``<> ALL($1)`` for a list, ``<> ALL(e)`` for an array expression, ``NOT IN (subquery)``."""
        from .filter import Filter

        return Filter(field=self, value=_members(values), op="notin")

    def is_distinct_from(self, other: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=other, op="distinct")

    def is_not_distinct_from(self, other: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=other, op="notdistinct")

    def __and__(self, other: "Expr[Any]") -> "Expr[bool]":
        from .filter import CompoundFilter

        return CompoundFilter(left=self, right=other, op="and")

    def __or__(self, other: "Expr[Any]") -> "Expr[bool]":
        from .filter import CompoundFilter

        return CompoundFilter(left=self, right=other, op="or")

    def __invert__(self) -> "Expr[bool]":
        from .filter import Not

        return Not(inner=self)

    def isnull(self) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=None, op="null")

    def isnotnull(self) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=None, op="notnull")

    def between(self, lo: Any, hi: Any) -> "Filter":
        from .filter import Filter

        return Filter(field=self, value=(lo, hi), op="between")

    # -- arithmetic -----------------------------------------------------------

    def __add__(self, other: Any) -> "Expr[T]":
        return Arith(self, "+", other)

    def __sub__(self, other: Any) -> "Expr[T]":
        return Arith(self, "-", other)

    def __mul__(self, other: Any) -> "Expr[T]":
        return Arith(self, "*", other)

    def __truediv__(self, other: Any) -> "Expr[T]":
        return Arith(self, "/", other)

    def __mod__(self, other: Any) -> "Expr[T]":
        """The remainder: ``MOD(self, other)``."""
        return Arith(self, "%", other)

    # -- scalar functions -----------------------------------------------------

    def coalesce(self, *others: Any) -> "Expr[T]":
        """The first of this and ``others`` that is not null."""
        return Func("COALESCE", (self, *others), self.python_type)

    def lower(self) -> "Expr[str]":
        return Func("LOWER", (self,), str)

    def upper(self) -> "Expr[str]":
        return Func("UPPER", (self,), str)

    def length(self) -> "Expr[int]":
        return Func("LENGTH", (self,), int)

    def substr(self, start: Any, length: Any = None) -> "Expr[str]":
        args = (self, start) if length is None else (self, start, length)
        return Func("SUBSTR", args, str)

    def greatest(self, *others: Any) -> "Expr[T]":
        return Func("GREATEST", (self, *others), self.python_type)

    def least(self, *others: Any) -> "Expr[T]":
        return Func("LEAST", (self, *others), self.python_type)

    def concat(self, *others: Any) -> "Expr[str]":
        """This followed by ``others``, joined with ``||``."""
        return Concat((self, *others))

    @overload
    def cast(self, to: type[_U]) -> "Expr[_U]": ...
    @overload
    def cast(self, to: str) -> "Expr[Any]": ...
    def cast(self, to: Any) -> "Expr[Any]":
        """Cast to the SQL type of a Python type (``cast(int)``), or to a named SQL type (``cast("date")``)."""
        if isinstance(to, str):
            return Cast(self, to, type(None))
        name = sql_type_of(to)
        if name is None:
            raise TypeError(f"no SQL type for {to!r}")
        return Cast(self, name, to)

    # -- vectors --------------------------------------------------------------

    def cosine_distance(self, other: "Vector | Expr[Any]") -> "Expr[float]":
        """``e <=> other``: 0 for two vectors of one direction, 1 at a right angle, 2 for opposite ones."""
        return CosineDistance(self, other)

    # -- jsonb ----------------------------------------------------------------

    def __getitem__(self, key: Any) -> "JsonGet":
        """``e->key``: a key of a JSON object, or (an int) an element of a JSON array."""
        return JsonGet(self, key)

    def __iter__(self) -> Any:
        # __getitem__ would otherwise make every expression iterable, forever.
        raise TypeError(f"{type(self).__name__} is not iterable")

    def has_key(self, key: Any) -> "Expr[bool]":
        """``e ? key``."""
        return JsonTest(self, "?", key)

    def contains(self, value: Any) -> "Expr[bool]":
        """``e @> value``."""
        return JsonTest(self, "@>", value)

    def merge(self, other: Any) -> "Expr[T]":
        """``e || other``: the keys of both, ``other``'s winning."""
        return JsonOp(self, "||", other)

    def without(self, key: Any) -> "Expr[T]":
        """``e - key``."""
        return JsonOp(self, "-", key)

    def json_type(self) -> "Expr[str]":
        """``jsonb_typeof(e)``: object, array, string, number, boolean or null."""
        return Func("JSONB_TYPEOF", (self,), str)

    def path_exists(self, path: str, vars: Any = None) -> "Expr[bool]":
        """``jsonb_path_exists(e, path[, vars])``."""
        return BoolFunc("JSONB_PATH_EXISTS", (self, path) if vars is None else (self, path, vars))

    # -- aggregates -----------------------------------------------------------

    def json_agg(
        self, *, order_by: Any = (), distinct: bool = False, filter: Any = None, binary: bool = False
    ) -> "Expr[list[T]]":
        return Agg("JSONB_AGG" if binary else "JSON_AGG", (self,), list[self.python_type], distinct, _sorts(order_by), filter)

    def array_agg(self, *, order_by: Any = (), distinct: bool = False, filter: Any = None) -> "Expr[list[T]]":
        return Agg("ARRAY_AGG", (self,), list[self.python_type], distinct, _sorts(order_by), filter)

    def object_agg(
        self, value: Any, *, order_by: Any = (), filter: Any = None, binary: bool = False
    ) -> "Expr[dict[str, Any]]":
        """``json_object_agg(e, value)``: this as the keys, ``value`` as the values."""
        name = "JSONB_OBJECT_AGG" if binary else "JSON_OBJECT_AGG"
        return Agg(name, (self, value), dict[str, type_of(value)], False, _sorts(order_by), filter)

    def bool_or(self, *, filter: Any = None) -> "Expr[bool]":
        return Agg("BOOL_OR", (self,), bool, False, (), filter)

    def over(self, *, partition_by: Any = (), order_by: Any = ()) -> "Expr[T]":
        """``e OVER (PARTITION BY … ORDER BY …)``: an aggregate or ``Rows.number()`` as a window function."""
        return Windowed(self, _sorts(partition_by), _sorts(order_by))

    # -- set-returning, for FROM ----------------------------------------------

    def elements(self) -> "SetFunction":
        """``jsonb_array_elements(e)``: one row per element, column ``value``."""
        return SetFunction("JSONB_ARRAY_ELEMENTS", (self,), (("value", _element_type(self.python_type)),))

    def elements_text(self) -> "SetFunction":
        """``jsonb_array_elements_text(e)``: one row per element as text, column ``value``."""
        return SetFunction("JSONB_ARRAY_ELEMENTS_TEXT", (self,), (("value", str),))

    def each(self) -> "SetFunction":
        """``jsonb_each(e)``: one row per key, columns ``key`` and ``value``."""
        return SetFunction("JSONB_EACH", (self,), (("key", str), ("value", _value_type(self.python_type))))

    def path_query(self, path: str, vars: Any = None) -> "SetFunction":
        """``jsonb_path_query(e, path[, vars])``: one row per match, column ``value``."""
        args = (self, path) if vars is None else (self, path, vars)
        return SetFunction("JSONB_PATH_QUERY", args, (("value", Any),))

    # -- naming and sorting ---------------------------------------------------

    def aliased(self, alias: str) -> "Expr[T]":
        return Aliased(self, alias)

    def desc(self) -> "Sorted":
        return Sorted(self, True)

    def asc(self) -> "Sorted":
        return Sorted(self, False)


class Func(Expr[T], frozen=True, eq=False):
    """A scalar SQL function applied to expressions or values."""

    name: str
    args: tuple[Any, ...]
    python_type: Any

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return pypika.terms.Function(self.name, *(term_of(a, params, dialect) for a in self.args))


class Cast(Expr[T], frozen=True, eq=False):
    expr: Expr[Any]
    sql_type: str
    python_type: Any

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return pypika.functions.Cast(self.expr.to_term(params, dialect), self.sql_type)


class Arith(Expr[T], frozen=True, eq=False):
    left: Expr[Any]
    op: str
    right: Any

    @property
    def python_type(self) -> Any:
        return self.left.python_type

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        left = self.left.to_term(params, dialect)
        right = term_of(self.right, params, dialect)
        if self.op == "+":
            return left + right
        if self.op == "-":
            return left - right
        if self.op == "*":
            return left * right
        if self.op == "%":
            return pypika.terms.Function("MOD", left, right)
        return left / right


class _ConcatTerm(pypika.terms.Term):
    def __init__(self, terms: list[Any]) -> None:
        super().__init__(alias=None)
        self.terms = terms

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        sql = "||".join(t.get_sql(**kwargs) for t in self.terms)
        if with_alias:
            return format_alias_sql(sql, self.alias, **kwargs)
        return sql


class Concat(Expr[str], frozen=True, eq=False):
    parts: tuple[Any, ...]

    @property
    def python_type(self) -> Any:
        return str

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return _ConcatTerm([term_of(p, params, dialect) for p in self.parts])


class Aliased(Expr[T], frozen=True, eq=False):
    expr: Expr[Any]
    alias: str

    @property
    def python_type(self) -> Any:
        return self.expr.python_type

    @property
    def output_name(self) -> str:
        return self.alias

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        term = self.expr.to_term(params, dialect)
        if isinstance(term, pypika.terms.Criterion):
            # pypika's comparisons drop the quote char before writing their alias.
            return _QuotedAlias(term, self.alias)
        return term.as_(self.alias)


class _QuotedAlias(pypika.terms.Term):
    """A term named ``"alias"``, for the pypika terms that would leave it unquoted."""

    def __init__(self, term: Any, alias: str) -> None:
        super().__init__(alias)
        self.term = term

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        sql: str = self.term.get_sql(**kwargs)
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class Sorted(msgspec.Struct, frozen=True, eq=False):
    """An expression with a sort direction, for ORDER BY."""

    expr: Expr[Any]
    descending: bool = False
    nulls: str = ""  # "", "FIRST" or "LAST"

    def nulls_first(self) -> "Sorted":
        return msgspec.structs.replace(self, nulls="FIRST")

    def nulls_last(self) -> "Sorted":
        return msgspec.structs.replace(self, nulls="LAST")


def sorted_of(o: Any) -> Sorted:
    return o if isinstance(o, Sorted) else Sorted(o)


class _SortTerm(pypika.terms.Term):
    """``e [ASC|DESC] [NULLS FIRST|LAST]``, the way ORDER BY reads it."""

    def __init__(self, term: Any, direction: str, nulls: str) -> None:
        super().__init__(alias=None)
        self.term, self.direction, self.nulls = term, direction, nulls

    def get_sql(self, **kwargs: Any) -> str:
        kwargs.pop("with_alias", None)
        sql = self.term.get_sql(**kwargs)
        if self.direction:
            sql += " " + self.direction
        return sql + (f" NULLS {self.nulls}" if self.nulls else "")


def sort_term(o: Any, params: list[Any], dialect: Dialect, *, explicit_asc: bool = False) -> _SortTerm:
    """An ORDER BY item; a query's ORDER BY spells ASC out, an aggregate's and a window's do not."""
    s = sorted_of(o)
    direction = "DESC" if s.descending else ("ASC" if explicit_asc else "")
    return _SortTerm(s.expr.to_term(params, dialect), direction, s.nulls)


class Value(Expr[T], frozen=True, eq=False):
    """A constant, bound as a parameter and cast to its type so the driver knows how to send it."""

    value: T

    @property
    def python_type(self) -> Any:
        kind: Any = cast(Any, type(self.value))
        return kind

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        term = bind(self.value, params, dialect)
        name = sql_type_of(type(self.value))
        if name is None or isinstance(self.value, datetime.timedelta):
            return term
        return pypika.functions.Cast(term, name)


def _members(values: Any) -> Any:
    """A list stays one value (bound as one array); an expression or a query is kept as it is."""
    if isinstance(values, Expr) or hasattr(values, "as_pypika"):
        return cast(Any, values)
    return list(values)


class SelectOne(Expr[int], frozen=True, eq=False):
    """``1`` in a select list, for a query whose rows only need to exist."""

    @property
    def python_type(self) -> Any:
        return int

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return _Keyword("1")


class _Keyword(pypika.terms.Term):
    """A bare SQL keyword that takes no arguments, like CURRENT_DATE."""

    def __init__(self, word: str) -> None:
        super().__init__(alias=None)
        self.word = word

    def get_sql(self, **kwargs: Any) -> str:
        if kwargs.get("with_alias"):
            return format_alias_sql(self.word, self.alias, quote_char=kwargs.get("quote_char"))
        return self.word


class _ClockExpr(Expr[T], frozen=True, eq=False):
    which: str
    python_type: Any

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        if self.which == "today":
            return _Keyword("CURRENT_DATE")
        return pypika.terms.Function("NOW" if self.which == "now" else "CLOCK_TIMESTAMP")


class Clock:
    """The database's clock."""

    @staticmethod
    def now() -> Expr[datetime.datetime]:
        """The time the transaction started."""
        return _ClockExpr("now", datetime.datetime)

    @staticmethod
    def today() -> Expr[datetime.date]:
        return _ClockExpr("today", datetime.date)

    @staticmethod
    def wall() -> Expr[datetime.datetime]:
        """The time now, moving on within the transaction."""
        return _ClockExpr("wall", datetime.datetime)


class CaseExpr(Expr[T], frozen=True, eq=False):
    """``CASE WHEN … THEN … [ELSE …] END``; start one with :data:`Case`."""

    whens: tuple[tuple[Any, Any], ...]
    default: Any = None
    has_default: bool = False

    @property
    def python_type(self) -> Any:
        for _, value in self.whens:
            if value is not None:
                return type_of(value)
        return type_of(self.default)

    def when(self, condition: Any, value: Any) -> "CaseExpr[T]":
        return CaseExpr(self.whens + ((condition, value),), self.default, self.has_default)

    def otherwise(self, value: Any) -> "CaseExpr[T]":
        return CaseExpr(self.whens, value, True)

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        case = pypika.terms.Case()
        for condition, value in self.whens:
            case = case.when(condition.to_term(params, dialect), term_of(value, params, dialect))
        if self.has_default:
            case = case.else_(term_of(self.default, params, dialect))
        return case


class _CaseStart:
    def when(self, condition: Any, value: Any) -> CaseExpr[Any]:
        return CaseExpr(((condition, value),))


Case = _CaseStart()
"""Start a CASE: ``Case.when(cond, value).when(…).otherwise(default)``."""


class _Op(pypika.terms.Term):
    """``left <op> right`` for the operators pypika lacks, bracketing an operand that is itself one."""

    _CHAIN = frozenset({"->", "->>"})

    def __init__(self, left: Any, op: str, right: Any) -> None:
        super().__init__(alias=None)
        self.left, self.op, self.right = left, op, right

    def _operand(self, term: Any, chained: bool, **kwargs: Any) -> str:
        sql: str = term.get_sql(**kwargs)
        return f"({sql})" if isinstance(term, _Op) and not chained else sql

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        chained = self.op in self._CHAIN and isinstance(self.left, _Op) and self.left.op in self._CHAIN
        sql = f"{self._operand(self.left, chained, **kwargs)}{self.op}{self._operand(self.right, False, **kwargs)}"
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class _Test(_Op, pypika.terms.Criterion):
    """An :class:`_Op` that is true or false, so it filters and negates."""


class _Bracketed(_Op):
    """An :class:`_Op` in brackets: arithmetic around it binds tighter than an extension's operator."""

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        sql = f"({super().get_sql(**kwargs)})"
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class VectorValue(Expr[Vector], frozen=True, eq=False):
    """A Vector as a value of a column of ``precision``."""

    value: Vector
    precision: Precision

    @property
    def python_type(self) -> Any:
        return Vector

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return pypika.functions.Cast(bind(str(self.value), params, dialect), self.precision.sql_type)


class CosineDistance(Expr[float], frozen=True, eq=False):
    left: Expr[Any]
    right: Any

    @property
    def python_type(self) -> Any:
        return float

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return _Bracketed(self.left.to_term(params, dialect), "<=>", term_of(self.right, params, dialect))


def _key_term(key: Any, params: list[Any], dialect: Dialect) -> Any:
    # A text key is the only reading of an untyped parameter; an index has to say it is one.
    if isinstance(key, int) and not isinstance(key, bool):
        return pypika.functions.Cast(bind(key, params, dialect), "INTEGER")
    return term_of(key, params, dialect)


class JsonGet(Expr[Any], frozen=True, eq=False):
    """``base->key``, or ``base->>key`` once :meth:`text`."""

    base: Expr[Any]
    key: Any
    as_text: bool = False

    @property
    def python_type(self) -> Any:
        return str if self.as_text else object

    def text(self) -> "Expr[str]":
        """The value as text: ``base->>key``."""
        return JsonGet(self.base, self.key, True)

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        base = self.base.to_term(params, dialect)
        return _Op(base, "->>" if self.as_text else "->", _key_term(self.key, params, dialect))


class JsonOp(Expr[T], frozen=True, eq=False):
    left: Expr[Any]
    op: str
    right: Any

    @property
    def python_type(self) -> Any:
        return self.left.python_type

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        left = self.left.to_term(params, dialect)
        return _Op(left, self.op, _key_term(self.right, params, dialect))


class JsonTest(Expr[bool], frozen=True, eq=False):
    left: Expr[Any]
    op: str
    right: Any

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        left = self.left.to_term(params, dialect)
        return _Test(left, self.op, term_of(self.right, params, dialect))


class _FuncTest(pypika.terms.Criterion):
    def __init__(self, function: Any) -> None:
        super().__init__(alias=None)
        self.function = function

    def get_sql(self, **kwargs: Any) -> str:
        kwargs.pop("with_alias", None)
        return self.function.get_sql(**kwargs)


class BoolFunc(Expr[bool], frozen=True, eq=False):
    """A function that answers true or false, so it filters and negates."""

    name: str
    args: tuple[Any, ...]

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return _FuncTest(pypika.terms.Function(self.name, *(term_of(a, params, dialect) for a in self.args)))


def _json_value(value: Any) -> Any:
    # A function that takes any type can't type an untyped parameter: say what it is.
    if isinstance(value, Expr):
        return cast(Expr[Any], value)
    return Value(value)


class _Literal(pypika.terms.Term):
    """A string constant written into the SQL: a JSON key named in code, never a value."""

    def __init__(self, text: str) -> None:
        super().__init__(alias=None)
        self.text = text

    def get_sql(self, **kwargs: Any) -> str:
        return "'" + self.text.replace("'", "''") + "'"


class _Ident(pypika.terms.Term):
    """A quoted name: a table or alias standing for its whole row."""

    def __init__(self, name: str) -> None:
        super().__init__(alias=None)
        self.name = name

    def get_sql(self, **kwargs: Any) -> str:
        quote = kwargs.get("quote_char") or ""
        return f"{quote}{self.name}{quote}"


class JsonBuild(Expr[T], frozen=True, eq=False):
    """``json_build_object(k, v, …)`` / ``json_build_array(…)``; start one with :class:`Json`."""

    name: str
    items: tuple[Any, ...]
    python_type: Any
    keyed: bool = False

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        terms: list[Any] = []
        for i, item in enumerate(self.items):
            if self.keyed and i % 2 == 0 and isinstance(item, str):
                terms.append(_Literal(item))
            else:
                terms.append(_json_value(item).to_term(params, dialect))
        return pypika.terms.Function(self.name, *terms)


class Json:
    """Build JSON in the database."""

    @staticmethod
    def object(pairs: "typing.Mapping[Any, Any] | None" = None, /, *, binary: bool = False, **values: Any) -> Expr[dict[str, Any]]:
        """``json_build_object``: keys from ``values``' names, or from ``pairs``, where a key may be an expression."""
        items: list[Any] = []
        for key, value in {**(pairs or {}), **values}.items():
            items += (key, value)
        return JsonBuild("JSONB_BUILD_OBJECT" if binary else "JSON_BUILD_OBJECT", tuple(items), dict, True)

    @staticmethod
    def array(*items: Any, binary: bool = False) -> Expr[list[Any]]:
        return JsonBuild("JSONB_BUILD_ARRAY" if binary else "JSON_BUILD_ARRAY", items, list)


class RowJson(Expr[T], frozen=True, eq=False):
    """``to_json(alias)``: a whole row as one JSON object."""

    name: str
    binary: bool
    python_type: Any

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return pypika.terms.Function("TO_JSONB" if self.binary else "TO_JSON", _Ident(self.name))


def _sorts(order_by: Any) -> tuple[Any, ...]:
    if isinstance(order_by, (tuple, list)):
        return tuple(cast(Any, order_by))
    return (order_by,)


class _AggTerm(pypika.terms.Criterion):
    """``NAME([DISTINCT] args [ORDER BY …]) [FILTER (WHERE …)]``."""

    def __init__(self, name: str, args: list[Any], distinct: bool, orderings: list[Any], where: Any) -> None:
        super().__init__(alias=None)
        self.name, self.args, self.distinct, self.orderings, self.where = name, args, distinct, orderings, where

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        inner = ",".join(a.get_sql(**kwargs) for a in self.args)
        if self.distinct:
            inner = "DISTINCT " + inner
        if self.orderings:
            inner += " ORDER BY " + ",".join(t.get_sql(**kwargs) for t in self.orderings)
        sql = f"{self.name}({inner})"
        if self.where is not None:
            sql += f" FILTER (WHERE {self.where.get_sql(**kwargs)})"
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class _StarExpr(Expr[Any], frozen=True, eq=False):
    @property
    def python_type(self) -> Any:
        return object

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        return pypika.terms.Star()


class Agg(Expr[T], frozen=True, eq=False):
    """An aggregate, ordered, distinct or filtered."""

    name: str
    args: tuple[Any, ...]
    python_type: Any
    distinct: bool = False
    order_by: tuple[Any, ...] = ()
    where: Any = None

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        args = [term_of(a, params, dialect) for a in self.args]
        orderings = [sort_term(o, params, dialect) for o in self.order_by]
        where = self.where.to_term(params, dialect) if self.where is not None else None
        return _AggTerm(self.name, args, self.distinct, orderings, where)


class Rows:
    """Aggregates over the rows themselves."""

    @staticmethod
    def count(*, filter: Any = None) -> Expr[int]:
        """``COUNT(*)``, or ``COUNT(*) FILTER (WHERE filter)``."""
        return Agg("COUNT", (_StarExpr(),), int, where=filter)

    @staticmethod
    def number() -> Expr[int]:
        """``ROW_NUMBER()``, for :meth:`Expr.over`."""
        return Agg("ROW_NUMBER", (), int)


def _element_type(python_type: Any) -> Any:
    if typing.get_origin(python_type) is list:
        (item,) = typing.get_args(python_type) or (Any,)
        return item
    return Any


def _value_type(python_type: Any) -> Any:
    if typing.get_origin(python_type) is dict:
        args = typing.get_args(python_type)
        return args[1] if len(args) == 2 else Any
    return Any


class _WindowTerm(pypika.terms.Term):
    """``fn OVER ([PARTITION BY …] [ORDER BY …])``."""

    def __init__(self, fn: Any, partition: list[Any], orderings: list[Any]) -> None:
        super().__init__(alias=None)
        self.fn, self.partition, self.orderings = fn, partition, orderings

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        parts: list[str] = []
        if self.partition:
            parts.append("PARTITION BY " + ",".join(t.get_sql(**kwargs) for t in self.partition))
        if self.orderings:
            parts.append("ORDER BY " + ",".join(t.get_sql(**kwargs) for t in self.orderings))
        sql = f"{self.fn.get_sql(**kwargs)} OVER ({' '.join(parts)})"
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class Windowed(Expr[T], frozen=True, eq=False):
    """A window function: an aggregate or ``ROW_NUMBER()`` over a partition."""

    fn: Expr[T]
    partition_by: tuple[Any, ...]
    order_by: tuple[Any, ...]

    @property
    def python_type(self) -> Any:
        return self.fn.python_type

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        fn = self.fn.to_term(params, dialect)
        partition = [term_of(p, params, dialect) for p in self.partition_by]
        return _WindowTerm(fn, partition, [sort_term(o, params, dialect) for o in self.order_by])


class SqlItem(pypika.terms.Term):
    """A rendered FROM item -- ``[LATERAL] source "alias"[("col", …)]`` -- for FROM and JOIN alike."""

    def __init__(self, sql: str) -> None:
        super().__init__(alias=None)
        self.sql = sql

    def get_sql(self, **kwargs: Any) -> str:
        return self.sql


class SetFunction(msgspec.Struct, frozen=True):
    """A function that returns rows, named with :meth:`aliased` to select from or join to."""

    name: str
    args: tuple[Any, ...]
    columns: tuple[tuple[str, Any], ...]

    def aliased(self, alias: str) -> Any:
        from .schema import Selectable, relation

        cols = tuple(_Column(name, python_type) for name, python_type in self.columns)
        return relation(Selectable, alias, self, cols)

    def from_sql(self, alias: str, params: list[Any], dialect: Dialect) -> str:
        args = ",".join(term_of(a, params, dialect).get_sql(quote_char='"') for a in self.args)
        names = ",".join(f'"{name}"' for name, _ in self.columns)
        return f'{self.name}({args}) "{alias}"({names})'


class _Column(msgspec.Struct, frozen=True):
    output_name: str
    python_type: Any


class TypedArray(Expr[Any], frozen=True, eq=False):
    """A list bound as one array parameter, cast to ``sql_type[]`` so PostgreSQL knows its type."""

    values: list[Any]
    sql_type: str

    @property
    def python_type(self) -> Any:
        return list

    def to_term(self, params: list[Any], dialect: Dialect) -> Any:
        if self.sql_type == "JSONB":
            # As JSON text: a driver reads a list inside the list as another array dimension, not one JSON array.
            text = [None if v is None else msgspec.json.encode(v).decode() for v in self.values]
            return pypika.functions.Cast(pypika.functions.Cast(bind(text, params, dialect), "TEXT[]"), "JSONB[]")
        values = self.values
        if self.sql_type in {p.sql_type for p in Precision}:
            values = [None if v is None else str(v) for v in values]
        return pypika.functions.Cast(bind(values, params, dialect), f"{self.sql_type}[]")


def _non_null(python_type: Any) -> Any:
    """``T`` of ``T | None``: a null is any column's value, not its type."""
    if typing.get_origin(python_type) not in (typing.Union, types.UnionType):
        return python_type
    members: list[Any] = [m for m in typing.get_args(python_type) if m is not type(None)]
    return members[0] if len(members) == 1 else cast(Any, typing.Union).__getitem__(tuple(members))


def Unnest(row_type: type[Any], rows: "typing.Sequence[Any]") -> SetFunction:
    """``unnest($1::t[], $2::u[], …)``: ``rows`` as a relation, one typed array per field of ``row_type``.

    The columns and their types come from the Struct, so an empty list still has them.
    """
    from .migrations.snapshot import sql_type_for

    fields = msgspec.structs.fields(row_type)
    args = tuple(TypedArray([getattr(r, f.name) for r in rows], sql_type_for(_non_null(f.type))) for f in fields)
    return SetFunction("UNNEST", args, tuple((f.name, f.type) for f in fields))
