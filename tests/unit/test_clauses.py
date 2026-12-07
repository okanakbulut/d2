"""Query clauses: lateral joins, set-returning sources, DISTINCT ON, NULLS ordering, row locks, windows."""

import msgspec
import pytest

from d2 import Rows, Unnest
from .conftest import Docs, EmpSalary, Posts, Users


class Pair(msgspec.Struct):
    id: int
    name: str


class TestLateral:
    def test_left_join_lateral_is_on_true(self):
        last = Posts.select(Posts.title).where(Users.id == Posts.user_id).order_by(Posts.id.desc()).limit(1).aliased("last")
        sql, _ = Users.select(Users.id, last.title).left_join(last, lateral=True).build()
        assert sql == (
            'SELECT "users"."id","last"."title" FROM "public"."users" LEFT JOIN LATERAL '
            '(SELECT "posts"."title" FROM "public"."posts" WHERE "users"."id"="posts"."user_id" '
            'ORDER BY "posts"."id" DESC LIMIT 1) "last" ON TRUE'
        )

    def test_cross_join_lateral(self):
        n = Posts.select(Posts.id.count().aliased("n")).where(Users.id == Posts.user_id).aliased("p")
        sql, _ = Users.select(Users.id, n.n).cross_join(n, lateral=True).build()
        assert sql == (
            'SELECT "users"."id","p"."n" FROM "public"."users" CROSS JOIN LATERAL '
            '(SELECT COUNT("posts"."id") "n" FROM "public"."posts" WHERE "users"."id"="posts"."user_id") "p"'
        )

    def test_join_lateral_takes_a_condition(self):
        p = Posts.select(Posts.user_id).where(Users.id == Posts.user_id).aliased("p")
        sql, params = Users.select(Users.id).join(p, on=p.user_id > 3, lateral=True).build()
        assert sql.endswith('JOIN LATERAL (SELECT "posts"."user_id" FROM "public"."posts" WHERE "users"."id"="posts"."user_id") "p" ON "p"."user_id">$1')
        assert params == (3,)

    def test_a_plain_join_still_needs_a_condition(self):
        p = Posts.select(Posts.user_id).aliased("p")
        with pytest.raises(TypeError):
            Users.select(Users.id).join(p)


class TestSetReturningSources:
    def test_elements_joined_to_its_row(self):
        e = Docs.data["tags"].elements().aliased("e")
        sql, params = Docs.select(Docs.id, e.value).cross_join(e).build()
        assert sql == (
            'SELECT "docs"."id","e"."value" FROM "public"."docs" '
            'CROSS JOIN JSONB_ARRAY_ELEMENTS("docs"."data"->$1) "e"("value")'
        )
        assert params == ("tags",)

    def test_elements_text_is_typed_str(self):
        e = Docs.data.elements_text().aliased("e")
        assert e.value.python_type is str

    def test_a_source_in_from(self):
        e = Docs.data.each().aliased("kv")
        sql, _ = e.select(e.key, e.value).where(e.key == "a").build()
        assert sql == 'SELECT "kv"."key","kv"."value" FROM JSONB_EACH("docs"."data") "kv"("key","value") WHERE "kv"."key"=$1'

    def test_path_query(self):
        v = Docs.data.path_query("strict $.**").aliased("v")
        sql, params = Docs.select(v.value).cross_join(v).build()
        assert sql.endswith('CROSS JOIN JSONB_PATH_QUERY("docs"."data",$1) "v"("value")')
        assert params == ("strict $.**",)

    def test_each_of_a_whole_row(self):
        e = Users.to_json(binary=True).each().aliased("e")
        sql, _ = e.select(e.key).build()
        assert sql == 'SELECT "e"."key" FROM JSONB_EACH(TO_JSONB("users")) "e"("key","value")'

    def test_unnest_binds_one_typed_array_per_column(self):
        t = Unnest(Pair, [Pair(1, "a"), Pair(2, "b")]).aliased("t")
        sql, params = t.select(t.id, t.name).build()
        assert sql == 'SELECT "t"."id","t"."name" FROM UNNEST(CAST($1 AS BIGINT[]),CAST($2 AS TEXT[])) "t"("id","name")'
        assert params == ([1, 2], ["a", "b"])
        assert t.id.python_type is int

    def test_unnest_of_no_rows_still_has_types(self):
        t = Unnest(Pair, []).aliased("t")
        sql, params = Users.select(Users.id).join(t, on=Users.id == t.id).build()
        assert sql.endswith('JOIN UNNEST(CAST($1 AS BIGINT[]),CAST($2 AS TEXT[])) "t"("id","name") ON "users"."id"="t"."id"')
        assert params == ([], [])

    def test_unnest_feeds_an_insert(self):
        t = Unnest(Pair, [Pair(1, "a")]).aliased("t")
        sql, _ = Users.insert_from(t.select(t.id, t.name), columns=[Users.id, Users.name]).build()
        assert sql == (
            'INSERT INTO "public"."users" ("id","name") SELECT "t"."id","t"."name" '
            'FROM UNNEST(CAST($1 AS BIGINT[]),CAST($2 AS TEXT[])) "t"("id","name")'
        )


    def test_a_named_query_in_from(self):
        g = Posts.select(Posts.title).where(Posts.user_id == 1).aliased("g")
        sql, params = g.select(g.title.json_agg()).build()
        assert sql == 'SELECT JSON_AGG("g"."title") FROM (SELECT "posts"."title" FROM "public"."posts" WHERE "posts"."user_id"=$1) "g"'
        assert params == (1,)

    def test_a_named_query_in_from_reads_the_row_it_is_correlated_to(self):
        g = Posts.select(Posts.title).where(Posts.user_id == Users.id).aliased("g")
        sql, _ = Users.select(g.select(g.to_json().json_agg()).as_scalar().aliased("titles")).build()
        assert sql == (
            'SELECT (SELECT JSON_AGG(TO_JSON("g")) FROM (SELECT "posts"."title" FROM "public"."posts" '
            'WHERE "users"."id"="posts"."user_id") "g") "titles" FROM "public"."users"'
        )

    def test_unnest_types_an_optional_field_by_its_value(self):
        class Maybe(msgspec.Struct):
            id: int
            parent_id: int | None

        t = Unnest(Maybe, [Maybe(1, None)]).aliased("t")
        sql, params = t.select(t.parent_id).build()
        assert sql == 'SELECT "t"."parent_id" FROM UNNEST(CAST($1 AS BIGINT[]),CAST($2 AS BIGINT[])) "t"("id","parent_id")'
        assert params == ([1], [None])

    def test_unnest_binds_json_as_text(self):
        class Tagged(msgspec.Struct):
            id: int
            tags: list[str]

        t = Unnest(Tagged, [Tagged(1, ["a"])]).aliased("t")
        sql, params = t.select(t.tags).build()
        assert sql == 'SELECT "t"."tags" FROM UNNEST(CAST($1 AS BIGINT[]),CAST(CAST($2 AS TEXT[]) AS JSONB[])) "t"("id","tags")'
        assert params == ([1], ['["a"]'])


class TestDistinctOn:
    def test_distinct_on(self):
        sql, _ = Posts.select(Posts.user_id, Posts.title).distinct_on(Posts.user_id).order_by(Posts.user_id, Posts.id.desc()).build()
        assert sql == (
            'SELECT DISTINCT ON ("posts"."user_id") "posts"."user_id","posts"."title" FROM "public"."posts" '
            'ORDER BY "posts"."user_id" ASC,"posts"."id" DESC'
        )


class TestNulls:
    def test_nulls_last_and_first(self):
        sql, _ = Users.select(Users.id).order_by(Users.age.desc().nulls_last(), Users.name.asc().nulls_first()).build()
        assert sql.endswith('ORDER BY "users"."age" DESC NULLS LAST,"users"."name" ASC NULLS FIRST')

    def test_nulls_in_an_aggregate_order(self):
        sql, _ = Posts.select(Posts.title.array_agg(order_by=Posts.user_id.asc().nulls_first()).aliased("t")).build()
        assert sql == 'SELECT ARRAY_AGG("posts"."title" ORDER BY "posts"."user_id" NULLS FIRST) "t" FROM "public"."posts"'


class TestForUpdate:
    def test_for_update(self):
        sql, _ = Users.select(Users.id).where(Users.id == 1).for_update().build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE "users"."id"=$1 FOR UPDATE'

    def test_skip_locked_comes_after_limit(self):
        sql, _ = Users.select(Users.id).order_by(Users.id).limit(1).for_update(skip_locked=True).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" ORDER BY "users"."id" ASC LIMIT 1 FOR UPDATE SKIP LOCKED'


class TestWindows:
    def test_row_number_over_a_partition(self):
        rn = Rows.number().over(partition_by=EmpSalary.depname, order_by=(EmpSalary.salary.desc(), EmpSalary.empno))
        assert rn.python_type is int
        sql, _ = EmpSalary.select(rn.aliased("rn")).build()
        assert sql == (
            'SELECT ROW_NUMBER() OVER (PARTITION BY "empsalary"."depname" '
            'ORDER BY "empsalary"."salary" DESC,"empsalary"."empno") "rn" FROM "public"."empsalary"'
        )

    def test_an_aggregate_over_everything(self):
        sql, _ = EmpSalary.select(EmpSalary.salary.sum().over().aliased("total")).build()
        assert sql == 'SELECT SUM("empsalary"."salary") OVER () "total" FROM "public"."empsalary"'

    def test_a_window_in_arithmetic(self):
        rn = Rows.number().over(order_by=EmpSalary.empno)
        sql, params = EmpSalary.select((rn + 10).aliased("pos")).build()
        assert sql == 'SELECT ROW_NUMBER() OVER (ORDER BY "empsalary"."empno")+$1 "pos" FROM "public"."empsalary"'
        assert params == (10,)


class TestUnionAll:
    def test_a_union_all_joined_as_a_subquery_keeps_all(self):
        both = Users.select(Users.id).union(Users.select(Users.id), all=True).aliased("b")
        sql, _ = Posts.select(Posts.id).join(both, on=Posts.user_id == both.id).build()
        assert " UNION ALL " in sql
