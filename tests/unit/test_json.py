"""jsonb access, JSON construction and aggregates: methods on expressions, rendered and typed."""

from typing import Any

from d2 import Json, Rows
from .conftest import Docs, Posts


def sql_of(*exprs: Any):
    return Docs.select(*exprs).build()


class TestAccess:
    def test_a_key(self):
        sql, params = sql_of(Docs.data["region"].aliased("c"))
        assert sql == 'SELECT "docs"."data"->$1 "c" FROM "public"."docs"'
        assert params == ("region",)

    def test_a_key_as_text(self):
        e = Docs.data["region"].text()
        assert e.python_type is str
        sql, _ = sql_of(e.aliased("c"))
        assert sql == 'SELECT "docs"."data"->>$1 "c" FROM "public"."docs"'

    def test_a_path(self):
        sql, params = sql_of(Docs.data["a"]["b"].text().aliased("c"))
        assert sql == 'SELECT "docs"."data"->$1->>$2 "c" FROM "public"."docs"'
        assert params == ("a", "b")

    def test_an_index_is_cast_to_integer(self):
        sql, params = sql_of(Docs.data[0].aliased("c"))
        assert sql == 'SELECT "docs"."data"->CAST($1 AS INTEGER) "c" FROM "public"."docs"'
        assert params == (0,)

    def test_has_key_and_contains_filter(self):
        sql, params = Docs.select(Docs.id).where(Docs.data.has_key("k")).where(Docs.data.contains({"a": 1})).build()
        assert sql == 'SELECT "docs"."id" FROM "public"."docs" WHERE "docs"."data"?$1 AND "docs"."data"@>$2'
        assert params == ("k", {"a": 1})

    def test_has_key_negates(self):
        sql, _ = Docs.select(Docs.id).where(~Docs.data.has_key("k")).build()
        assert sql == 'SELECT "docs"."id" FROM "public"."docs" WHERE NOT "docs"."data"?$1'

    def test_merge_and_without(self):
        sql, params = Docs.update(data=Docs.data.merge(Json.object(x=1, binary=True)).without("y")).build()
        assert sql == (
            'UPDATE "public"."docs" SET "data"=("docs"."data"||JSONB_BUILD_OBJECT(\'x\',CAST($1 AS BIGINT)))-$2'
        )
        assert params == (1, "y")

    def test_json_type(self):
        e = Docs.data["n"].json_type()
        assert e.python_type is str
        sql, _ = sql_of(e.aliased("t"))
        assert sql == 'SELECT JSONB_TYPEOF("docs"."data"->$1) "t" FROM "public"."docs"'

    def test_path_exists_with_vars(self):
        sql, params = Docs.select(Docs.id).where(
            Docs.data.path_exists("$.** ? (@.role == $r)", vars=Json.object(r=5, binary=True))
        ).build()
        assert sql == (
            'SELECT "docs"."id" FROM "public"."docs" '
            "WHERE JSONB_PATH_EXISTS(\"docs\".\"data\",$1,JSONB_BUILD_OBJECT('r',CAST($2 AS BIGINT)))"
        )
        assert params == ("$.** ? (@.role == $r)", 5)

    def test_an_expression_is_not_iterable(self):
        import pytest

        with pytest.raises(TypeError):
            list(Docs.data)


class TestConstruction:
    def test_object(self):
        e = Json.object(id=Docs.id, name="x")
        assert e.python_type is dict
        sql, params = sql_of(e.aliased("o"))
        assert sql == "SELECT JSON_BUILD_OBJECT('id',\"docs\".\"id\",'name',CAST($1 AS TEXT)) \"o\" FROM \"public\".\"docs\""
        assert params == ("x",)

    def test_object_with_an_expression_key(self):
        sql, params = sql_of(Json.object({Docs.data["k"].text(): 1}, binary=True).aliased("o"))
        assert sql == 'SELECT JSONB_BUILD_OBJECT("docs"."data"->>$1,CAST($2 AS BIGINT)) "o" FROM "public"."docs"'
        assert params == ("k", 1)

    def test_a_key_is_quoted_as_a_literal(self):
        sql, _ = sql_of(Json.object({"it's": Docs.id}).aliased("o"))
        assert "JSON_BUILD_OBJECT('it''s',\"docs\".\"id\")" in sql

    def test_array(self):
        e = Json.array(Docs.id, 1, binary=True)
        assert e.python_type is list
        sql, params = sql_of(e.aliased("a"))
        assert sql == 'SELECT JSONB_BUILD_ARRAY("docs"."id",CAST($1 AS BIGINT)) "a" FROM "public"."docs"'
        assert params == (1,)

    def test_a_whole_row(self):
        e = Docs.to_json()
        assert e.python_type is Docs
        sql, _ = sql_of(e.aliased("d"), Docs.to_json(binary=True).aliased("b"))
        assert sql == 'SELECT TO_JSON("docs") "d",TO_JSONB("docs") "b" FROM "public"."docs"'

    def test_a_whole_row_of_an_alias(self):
        d = Docs.aliased("d")
        sql, _ = d.select(d.to_json().aliased("j")).build()
        assert sql == 'SELECT TO_JSON("d") "j" FROM "public"."docs" "d"'


class TestAggregates:
    def test_json_agg_ordered(self):
        e = Posts.title.json_agg(order_by=Posts.id.desc())
        assert e.python_type == list[str]
        sql, _ = Posts.select(e.aliased("t")).build()
        assert sql == 'SELECT JSON_AGG("posts"."title" ORDER BY "posts"."id" DESC) "t" FROM "public"."posts"'

    def test_jsonb_agg_of_an_object_with_a_default(self):
        e = Json.object(id=Posts.id).json_agg(order_by=(Posts.title, Posts.id), binary=True).coalesce([])
        sql, params = Posts.select(e.aliased("t")).build()
        assert sql == (
            "SELECT COALESCE(JSONB_AGG(JSON_BUILD_OBJECT('id',\"posts\".\"id\") "
            'ORDER BY "posts"."title","posts"."id"),$1) "t" FROM "public"."posts"'
        )
        assert params == ([],)

    def test_array_agg_distinct_filtered(self):
        e = Posts.user_id.array_agg(distinct=True, filter=Posts.id > 3)
        assert e.python_type == list[int]
        sql, params = Posts.select(e.aliased("u")).build()
        assert sql == (
            'SELECT ARRAY_AGG(DISTINCT "posts"."user_id") FILTER (WHERE "posts"."id">$1) "u" FROM "public"."posts"'
        )
        assert params == (3,)

    def test_object_agg(self):
        e = Posts.title.object_agg(Posts.id, binary=True)
        assert e.python_type == dict[str, int]
        sql, _ = Posts.select(e.aliased("m")).build()
        assert sql == 'SELECT JSONB_OBJECT_AGG("posts"."title","posts"."id") "m" FROM "public"."posts"'

    def test_bool_or(self):
        e = (Posts.id > 3).bool_or()
        assert e.python_type is bool
        sql, params = Posts.select(Posts.user_id).group_by(Posts.user_id).having(~e).build()
        assert sql == (
            'SELECT "posts"."user_id" FROM "public"."posts" GROUP BY "posts"."user_id" HAVING NOT BOOL_OR("posts"."id">$1)'
        )
        assert params == (3,)

    def test_count_rows_filtered(self):
        sql, params = Posts.select(Rows.count(filter=Posts.id > 3).aliased("n"), Rows.count().aliased("all")).build()
        assert sql == 'SELECT COUNT(*) FILTER (WHERE "posts"."id">$1) "n",COUNT(*) "all" FROM "public"."posts"'
        assert params == (3,)

    def test_a_query_as_an_array(self):
        e = Posts.select(Posts.title).where(Posts.id > 1).as_array()
        assert e.python_type == list[str]
        sql, params = Docs.select(e.aliased("titles")).build()
        assert sql == (
            'SELECT ARRAY(SELECT "posts"."title" FROM "public"."posts" WHERE "posts"."id">$1) "titles" '
            'FROM "public"."docs"'
        )
        assert params == (1,)
