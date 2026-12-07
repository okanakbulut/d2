from typing import Any

import pypika.terms
from pypika.enums import Boolean

from .expr import Expr, term_of


class _Infix(pypika.terms.Criterion):
    """``left <op> right``, for operators pypika has no criterion for."""

    def __init__(self, left: Any, op: str, right: Any) -> None:
        super().__init__(alias=None)
        self.left, self.op, self.right = left, op, right

    def get_sql(self, **kwargs: Any) -> str:
        return f"{self.left.get_sql(**kwargs)}{self.op}{self.right.get_sql(**kwargs)}"


class Filter(Expr[bool], frozen=True, eq=False):
    """A predicate: ``field <op> value``. Either side may be an expression."""

    field: Expr[Any]
    value: Any
    op: str = "eq"

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Any) -> pypika.terms.Criterion:
        col = self.field.to_term(params, dialect)
        op = self.op

        if op == "null":
            return col.isnull()
        if op == "notnull":
            return col.isnotnull()
        if op == "between":
            lo, hi = self.value
            return col.between(term_of(lo, params, dialect), term_of(hi, params, dialect))
        if op in ("in", "notin"):
            return self._membership(col, params, dialect)

        value = self._value_term(params, dialect)
        if op in ("eq", "col_eq"):
            return col == value
        if op == "ne":
            return col != value
        if op == "lt":
            return col < value
        if op == "lte":
            return col <= value
        if op == "gt":
            return col > value
        if op == "gte":
            return col >= value
        if op == "like":
            return col.like(value)
        if op.startswith("like escape "):
            escape = op.removeprefix("like escape ").replace("'", "''")
            return _Infix(col, " LIKE ", _Infix(value, " ESCAPE ", pypika.terms.ValueWrapper(escape)))
        if op == "ilike":
            return col.ilike(value)
        if op == "distinct":
            return _Infix(col, " IS DISTINCT FROM ", value)
        if op == "notdistinct":
            return _Infix(col, " IS NOT DISTINCT FROM ", value)
        raise ValueError(f"unknown filter op: {op!r}")

    def _membership(self, col: Any, params: list[Any], dialect: Any) -> pypika.terms.Criterion:
        value: Any = self.value
        if getattr(value, "__union_left__", None) is not None:
            from .expr import SqlItem

            sub: Any = SqlItem(f"({value._build_set_op(params, dialect)})")
            return _Infix(col, " IN " if self.op == "in" else " NOT IN ", sub)
        if hasattr(value, "as_pypika"):
            sub = value.as_pypika(params, dialect)
            return col.isin(sub) if self.op == "in" else col.notin(sub)
        array = self._value_term(params, dialect)
        if self.op == "in":
            return col == pypika.terms.Function("ANY", array)
        return col != pypika.terms.Function("ALL", array)

    def _value_term(self, params: list[Any], dialect: Any) -> Any:
        value: Any = self.value
        if isinstance(value, Expr):
            return value.to_term(params, dialect)
        params.append(value)
        return pypika.terms.Parameter(dialect.placeholder(len(params)))


class CompoundFilter(Expr[bool], frozen=True, eq=False):
    """``left AND right`` / ``left OR right`` over any two boolean expressions."""

    left: Expr[Any]
    right: Expr[Any]
    op: str  # "and" | "or"

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Any) -> pypika.terms.Criterion:
        left = self.left.to_term(params, dialect)
        right = self.right.to_term(params, dialect)
        return pypika.terms.ComplexCriterion(Boolean.and_ if self.op == "and" else Boolean.or_, left, right)


class Not(Expr[bool], frozen=True, eq=False):
    """``NOT inner``."""

    inner: Expr[Any]

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Any) -> pypika.terms.Criterion:
        return pypika.terms.Not(self.inner.to_term(params, dialect))


AnyFilter = Expr[bool]
