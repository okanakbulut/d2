
from typing import TYPE_CHECKING, Any, cast

import msgspec

import pypika
import pypika.enums
import pypika.terms
from pypika.utils import format_alias_sql

from .dialect import Dialect, PostgresDialect
from .expr import Expr, TypedArray, term_of

if TYPE_CHECKING:
    from .filter import AnyFilter
    from .schema import Field as D2Field, Selectable

_Q = '"'  # identifier quote


class WriteQuery(msgspec.Struct, frozen=True, kw_only=True):
    """What every write shares: it renders into a shared parameter list, so it can sit in a ``WITH``, or carry one."""

    entity: Any = None  # the table class written to
    ctes: tuple[Any, ...] = ()
    recursive: bool = False

    def render(self, params: list[Any], dialect: Dialect, cte_names: frozenset[str]) -> str:
        raise NotImplementedError

    def build(self, dialect: Dialect = PostgresDialect()) -> tuple[str, tuple[Any, ...]]:
        from .schema import render_ctes

        params: list[Any] = []
        prefix, cte_names = render_ctes(self.ctes, self.recursive, params, dialect)
        return prefix + self.render(params, dialect, cte_names), tuple(params)

    def aliased(self, alias: str) -> type[Any]:
        """Name this write, to use as a CTE: its RETURNING columns are the relation's columns."""
        from .schema import relation

        return relation(self.entity, alias, self, cast(Any, self).returning_fields)


class ConflictBuilder(WriteQuery, frozen=True):
    """``ON CONFLICT [(targets)] DO NOTHING | DO UPDATE SET ... [WHERE ...]``, produced by ``InsertQuery.on_conflict()``."""

    insert: Any  # InsertQuery
    targets: tuple[Any, ...]  # tuple[D2Field, ...]
    action: str = ""  # "nothing" | "update"
    assignments: tuple[tuple[str, Any], ...] = ()
    condition: "Expr[Any] | None" = None
    returning_fields: tuple[Any, ...] = ()

    def do_nothing(self) -> "ConflictBuilder":
        return msgspec.structs.replace(self, action="nothing")

    def do_update(self, **kwargs: Any) -> "ConflictBuilder":
        return msgspec.structs.replace(self, action="update", assignments=tuple(kwargs.items()))

    update = do_update

    def where(self, condition: "Expr[Any]") -> "ConflictBuilder":
        """Update only the conflicting rows that meet ``condition``: ``DO UPDATE ... WHERE``."""
        return msgspec.structs.replace(self, condition=condition)

    def returning(self, *fields: Any) -> "ConflictBuilder":
        return msgspec.structs.replace(self, returning_fields=fields)

    def render(self, params: list[Any], dialect: Dialect, cte_names: frozenset[str]) -> str:
        base_sql = self.insert.render(params, dialect, cte_names)
        target = f" ({', '.join(f'{chr(34)}{p.column_name}{chr(34)}' for p in self.targets)})" if self.targets else ""

        if self.action == "nothing":
            sql = f"{base_sql} ON CONFLICT{target} DO NOTHING"
        else:
            if not self.targets:
                raise ValueError("on_conflict().do_update() needs the conflict target columns")
            set_parts: list[str] = []
            for col_name, value in self.assignments:
                term_sql = term_of(value, params, dialect).get_sql(quote_char='"')
                set_parts.append(f'"{col_name}"={term_sql}')
            sql = f"{base_sql} ON CONFLICT{target} DO UPDATE SET {', '.join(set_parts)}"
            if self.condition is not None:
                sql = f"{sql} WHERE {self.condition.to_term(params, dialect).get_sql(quote_char=_Q)}"

        if self.returning_fields:
            sql = f"{sql} RETURNING {_returning_sql(self.returning_fields, params, dialect)}"
        return sql


class ScalarSubquery(Expr[Any], frozen=True, eq=False):
    """A query used as a value; typed by its one column."""

    inner: Any  # a Query, or an entity started as one

    @property
    def python_type(self) -> Any:
        columns = self.inner.__columns__
        return columns[0].python_type if columns else type(None)

    def to_term(self, params: list[Any], dialect: Any) -> Any:
        return _ScalarTerm(self.inner.as_pypika(params, dialect))


class _ScalarTerm(pypika.terms.Term):
    """A query as a value: always in parentheses, which pypika leaves out in a write's WHERE."""

    def __init__(self, query: Any) -> None:
        super().__init__(alias=None)
        self.query = query

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        sql = self.query.get_sql(**{**kwargs, "subquery": True})
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class _ArrayTerm(pypika.terms.Term):
    def __init__(self, query: Any) -> None:
        super().__init__(alias=None)
        self.query = query

    def get_sql(self, **kwargs: Any) -> str:
        with_alias = kwargs.pop("with_alias", False)
        sql = "ARRAY" + self.query.get_sql(**{**kwargs, "subquery": True})
        return format_alias_sql(sql, self.alias, quote_char=kwargs.get("quote_char")) if with_alias else sql


class ArraySubquery(Expr[Any], frozen=True, eq=False):
    """``ARRAY(subquery)``: a query's one column as an array; typed as a list of it."""

    inner: Any

    @property
    def python_type(self) -> Any:
        columns = self.inner.__columns__
        return list[columns[0].python_type] if columns else list[Any]

    def to_term(self, params: list[Any], dialect: Any) -> Any:
        return _ArrayTerm(self.inner.as_pypika(params, dialect))


class _ExistsTerm(pypika.terms.ExistsCriterion):
    def get_sql(self, **kwargs: Any) -> str:
        # Always parenthesized: a DELETE or UPDATE renders its WHERE without asking for subqueries.
        inner = {k: v for k, v in kwargs.items() if k != "with_alias"} | {"subquery": True}
        sql: str = cast(Any, super()).get_sql(**inner)
        return format_alias_sql(sql, self.alias, **kwargs) if kwargs.get("with_alias") else sql


class Exists(Expr[bool], frozen=True, eq=False):
    """``EXISTS (subquery)``: a boolean that filters, selects, negates with ``~``, or builds on its own."""

    inner: Any  # a Query

    @property
    def python_type(self) -> Any:
        return bool

    def to_term(self, params: list[Any], dialect: Any) -> Any:
        from .expr import SelectOne

        inner = self.inner if self.inner.__columns__ else msgspec.structs.replace(self.inner, columns=(SelectOne(),))
        return _ExistsTerm(inner.as_pypika(params, dialect))

    def build(self, dialect: Dialect = PostgresDialect()) -> tuple[str, tuple[Any, ...]]:
        """``SELECT EXISTS (...)``, for ``fetchval``."""
        params: list[Any] = []
        query: Any = pypika.Query.select(self.to_term(params, dialect))
        sql: str = query.get_sql(quote_char='"')
        return sql, tuple(params)


def _returning_sql(exprs: tuple[Any, ...], params: list[Any], dialect: Dialect) -> str:
    return ",".join(e.to_term(params, dialect).get_sql(quote_char='"', with_alias=True) for e in exprs)


class JoinClause(msgspec.Struct, frozen=True):
    table: "pypika.Table | type[Selectable]"
    criterion: "AnyFilter | None"
    kind: str  # "inner" | "left" | "right" | "cross"
    lateral: bool = False

    def apply_to(self, q: Any, params: list[Any], dialect: Dialect, cte_names: frozenset[str] = frozenset()) -> Any:
        if isinstance(self.table, type):
            # A named relation -- a subquery, a CTE, a set-returning function -- rendered as one FROM item.
            from pypika.queries import Join as PikaJoin, JoinOn

            from .expr import SqlItem

            item = SqlItem(_source_sql(self.table, params, dialect, cte_names, lateral=self.lateral))
            joins: list[Any] = getattr(q, "_joins")
            if self.kind == "cross":
                joins.append(PikaJoin(item, pypika.enums.JoinType.cross))
                return q
            on = SqlItem("TRUE") if self.criterion is None else self.criterion.to_term(params, dialect)
            how = {"inner": pypika.enums.JoinType.inner, "left": pypika.enums.JoinType.left, "right": pypika.enums.JoinType.right}
            joins.append(JoinOn(item, how[self.kind], cast(Any, on), None))
            return q

        pika_table = self.table
        if self.kind == "cross":
            return q.join(pika_table, pypika.enums.JoinType.cross).cross()
        assert self.criterion is not None
        # Appended as-is rather than through pypika's ``on``: its check knows only the tables it was handed, so it
        # refuses a criterion naming a subquery joined earlier, or the outer row of a correlated subquery.
        from pypika.queries import JoinOn

        how = {
            "inner": pypika.enums.JoinType.inner,
            "left": pypika.enums.JoinType.left,
            "right": pypika.enums.JoinType.right,
        }
        on = self.criterion.to_term(params, dialect)
        getattr(q, "_joins").append(JoinOn(cast(Any, pika_table), how[self.kind], on, None))
        return q


def _source_sql(other: Any, params: list[Any], dialect: Dialect, cte_names: frozenset[str], *, lateral: bool = False) -> str:
    """A table, a CTE, an aliased query or a set-returning function, as it reads after FROM / JOIN / USING."""
    from .expr import SetFunction

    inner: Any = getattr(other, "__inner__", None)
    alias: Any = getattr(other, "__alias__", None)
    if inner is not None and alias in cte_names:
        return f'"{alias}"'
    prefix = "LATERAL " if lateral else ""
    if isinstance(inner, SetFunction):
        return prefix + inner.from_sql(alias, params, dialect)
    if inner is not None:
        if getattr(inner, "__union_left__", None) is not None:
            body = inner._build_set_op(params, dialect)
        else:
            body = inner.as_pypika(params, dialect, cte_names).get_sql(quote_char=_Q)
        return f'{prefix}({body}) "{alias}"'
    return other.__table__.get_sql(quote_char='"')


def _where_sql(filters: tuple[Any, ...], params: list[Any], dialect: Dialect) -> str:
    if not filters:
        return ""
    return " WHERE " + " AND ".join(f.to_term(params, dialect).get_sql(quote_char='"', subcriterion=True) for f in filters)


class InsertQuery(WriteQuery, frozen=True):
    """``INSERT ... VALUES`` for one row, ``INSERT ... SELECT * FROM unnest(...)`` for many, ``INSERT ... SELECT``."""

    source: pypika.Table
    rows: tuple[dict[str, Any], ...] = ()
    column_types: tuple[str, ...] = ()  # one SQL type per column, for many rows
    is_many: bool = False
    select: Any = None  # a Query, for INSERT ... SELECT
    columns: tuple[str, ...] = ()  # for INSERT ... SELECT
    returning_fields: "tuple[Expr[Any], ...]" = ()

    def returning(self, *fields: Expr[Any]) -> InsertQuery:
        return msgspec.structs.replace(self, returning_fields=fields)

    def on_conflict(self, *proxies: D2Field[Any]) -> ConflictBuilder:
        return ConflictBuilder(insert=self, targets=proxies, entity=self.entity)

    def render(self, params: list[Any], dialect: Dialect, cte_names: frozenset[str]) -> str:
        if self.select is not None:
            body = self.select.as_pypika(params, dialect, cte_names).get_sql(quote_char=_Q)
            sql = f"INSERT INTO {self.source.get_sql(quote_char=_Q)} ({_names(self.columns)}) {body}"
        elif self.is_many:
            sql = self._many_sql(params, dialect)
        else:
            if not self.rows:
                raise ValueError("insert requires at least one row")
            row = self.rows[0]
            values = [term_of(row[col], params, dialect) for col in row]
            sql = pypika.Query.into(self.source).columns(*row).insert(*values).get_sql(quote_char='"')
        if self.returning_fields:
            sql = f"{sql} RETURNING {_returning_sql(self.returning_fields, params, dialect)}"
        return sql

    def _many_sql(self, params: list[Any], dialect: Dialect) -> str:
        """One statement for any number of rows: each column travels as one typed array."""
        columns = list(self.rows[0])
        arrays: list[str] = []
        for col, sql_type in zip(columns, self.column_types):
            values = [row[col] for row in self.rows]
            if any(isinstance(v, Expr) for v in values):
                raise TypeError(f"insert of many rows binds values only; {col!r} holds an expression")
            arrays.append(TypedArray(values, sql_type).to_term(params, dialect).get_sql(quote_char=_Q))
        return (
            f"INSERT INTO {self.source.get_sql(quote_char=_Q)} ({_names(columns)}) "
            f"SELECT * FROM unnest({','.join(arrays)})"
        )


def _names(columns: Any) -> str:
    return ",".join(f'"{c}"' for c in columns)


class UpdateQuery(WriteQuery, frozen=True):
    """``UPDATE ... SET ... [FROM ...] [WHERE ...] [RETURNING ...]``."""

    source: pypika.Table
    assignments: tuple[tuple[str, Any], ...]
    filters: "tuple[Expr[Any], ...]" = ()
    sources: tuple[Any, ...] = ()
    returning_fields: "tuple[Expr[Any], ...]" = ()

    def where(self, filter: "Expr[Any]") -> UpdateQuery:
        return msgspec.structs.replace(self, filters=self.filters + (filter,))

    def from_(self, *others: Any) -> UpdateQuery:
        """Join other tables or aliased queries in: ``UPDATE ... FROM other``."""
        return msgspec.structs.replace(self, sources=self.sources + others)

    def returning(self, *fields: "Expr[Any]") -> UpdateQuery:
        return msgspec.structs.replace(self, returning_fields=fields)

    def render(self, params: list[Any], dialect: Dialect, cte_names: frozenset[str]) -> str:
        sets = ",".join(
            f'"{col}"={term_of(value, params, dialect).get_sql(quote_char=_Q)}' for col, value in self.assignments
        )
        sql = f"UPDATE {self.source.get_sql(quote_char=_Q)} SET {sets}"
        if self.sources:
            sql += " FROM " + ",".join(_source_sql(o, params, dialect, cte_names) for o in self.sources)
        sql += _where_sql(self.filters, params, dialect)
        if self.returning_fields:
            sql += f" RETURNING {_returning_sql(self.returning_fields, params, dialect)}"
        return sql


class DeleteQuery(WriteQuery, frozen=True):
    """``DELETE FROM ... [USING ...] [WHERE ...] [RETURNING ...]``."""

    source: pypika.Table
    filters: "tuple[Expr[Any], ...]" = ()
    sources: tuple[Any, ...] = ()
    returning_fields: "tuple[Expr[Any], ...]" = ()

    def where(self, filter: "Expr[Any]") -> DeleteQuery:
        return msgspec.structs.replace(self, filters=self.filters + (filter,))

    def using(self, *others: Any) -> DeleteQuery:
        """Join other tables or aliased queries in: ``DELETE ... USING other``."""
        return msgspec.structs.replace(self, sources=self.sources + others)

    def returning(self, *fields: "Expr[Any]") -> DeleteQuery:
        return msgspec.structs.replace(self, returning_fields=fields)

    def render(self, params: list[Any], dialect: Dialect, cte_names: frozenset[str]) -> str:
        sql = f"DELETE FROM {self.source.get_sql(quote_char=_Q)}"
        if self.sources:
            sql += " USING " + ",".join(_source_sql(o, params, dialect, cte_names) for o in self.sources)
        sql += _where_sql(self.filters, params, dialect)
        if self.returning_fields:
            sql += f" RETURNING {_returning_sql(self.returning_fields, params, dialect)}"
        return sql


def With(*ctes: Any, query: Any, recursive: bool = False) -> Any:
    """Attach named CTEs -- aliased queries, or aliased writes with RETURNING -- to a query or a write."""
    return msgspec.structs.replace(query, ctes=ctes, recursive=recursive)
