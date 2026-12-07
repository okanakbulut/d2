"""Expressions everywhere: one typed Expr renders wherever a value goes -- select, values, set, returning, order by."""

import datetime
from decimal import Decimal
from typing import Any

from d2 import Case, Clock, Value
from d2.expr import Expr
from .conftest import Orders, Posts, Users


class TestSelectList:
    def test_coalesce_takes_another_field(self):
        sql, params = Users.select(Users.name.coalesce(Users.email).aliased("label")).build()
        assert sql == 'SELECT COALESCE("users"."name","users"."email") "label" FROM "public"."users"'
        assert params == ()

    def test_coalesce_takes_a_value_and_binds_it(self):
        sql, params = Users.select(Users.age.coalesce(0).aliased("age")).build()
        assert sql == 'SELECT COALESCE("users"."age",$1) "age" FROM "public"."users"'
        assert params == (0,)

    def test_coalesce_takes_several(self):
        sql, _ = Users.select(Users.name.coalesce(Users.email, "nobody").aliased("n")).build()
        assert sql == 'SELECT COALESCE("users"."name","users"."email",$1) "n" FROM "public"."users"'

    def test_lower_upper_length(self):
        sql, _ = Users.select(
            Users.email.lower().aliased("e"), Users.name.upper().aliased("n"), Users.name.length().aliased("l")
        ).build()
        assert sql == (
            'SELECT LOWER("users"."email") "e",UPPER("users"."name") "n",LENGTH("users"."name") "l" '
            'FROM "public"."users"'
        )

    def test_substr(self):
        sql, params = Users.select(Users.name.substr(1, 3).aliased("s")).build()
        assert sql == 'SELECT SUBSTR("users"."name",$1,$2) "s" FROM "public"."users"'
        assert params == (1, 3)

    def test_greatest_and_least(self):
        sql, params = Users.select(Users.age.greatest(18).aliased("g"), Users.age.least(Users.id).aliased("l")).build()
        assert sql == 'SELECT GREATEST("users"."age",$1) "g",LEAST("users"."age","users"."id") "l" FROM "public"."users"'
        assert params == (18,)

    def test_concat(self):
        sql, params = Users.select(Users.name.concat(" <", Users.email, ">").aliased("who")).build()
        assert sql == 'SELECT "users"."name"||$1||"users"."email"||$2 "who" FROM "public"."users"'
        assert params == (" <", ">")

    def test_cast_is_typed_by_python_type(self):
        e = Users.created_at.cast(datetime.date)
        assert e.python_type is datetime.date
        sql, _ = Users.select(e.aliased("d")).build()
        assert sql == 'SELECT CAST("users"."created_at" AS DATE) "d" FROM "public"."users"'

    def test_cast_names(self):
        cases: list[tuple[type[Any], str]] = [(int, "BIGINT"), (str, "TEXT"), (bool, "BOOLEAN"), (float, "DOUBLE PRECISION"),
                         (Decimal, "NUMERIC"), (datetime.datetime, "TIMESTAMPTZ"), (dict, "JSONB")]
        for py, name in cases:
            sql, _ = Users.select(Users.age.cast(py).aliased("x")).build()
            assert f"AS {name})" in sql

    def test_a_value_in_the_select_list_is_cast_to_its_type(self):
        sql, params = Users.select(Users.id, Value(True).aliased("flag"), Value("x").aliased("k")).build()
        assert sql == 'SELECT "users"."id",CAST($1 AS BOOLEAN) "flag",CAST($2 AS TEXT) "k" FROM "public"."users"'
        assert params == (True, "x")

    def test_a_scalar_subquery_in_the_select_list(self):
        posts = Posts.select(Posts.id.count()).where(Users.id == Posts.user_id).as_scalar()
        sql, _ = Users.select(Users.id, posts.aliased("posts")).build()
        assert sql == (
            'SELECT "users"."id",(SELECT COUNT("posts"."id") FROM "public"."posts" '
            'WHERE "users"."id"="posts"."user_id") "posts" FROM "public"."users"'
        )

    def test_a_scalar_subquery_is_typed_by_its_column(self):
        assert Posts.select(Posts.title).as_scalar().python_type is str

    def test_case(self):
        label = Case.when(Users.age >= 18, "adult").when(Users.age >= 13, "teen").otherwise("child")
        assert label.python_type is str
        sql, params = Users.select(label.aliased("band")).build()
        assert sql == (
            'SELECT CASE WHEN "users"."age">=$1 THEN $2 WHEN "users"."age">=$3 THEN $4 ELSE $5 END "band" '
            'FROM "public"."users"'
        )
        assert params == (18, "adult", 13, "teen", "child")

    def test_case_without_otherwise_is_null(self):
        sql, _ = Users.select(Case.when(Users.age > 1, Users.name).aliased("n")).build()
        assert sql == 'SELECT CASE WHEN "users"."age">$1 THEN "users"."name" END "n" FROM "public"."users"'

    def test_clock(self):
        sql, _ = Users.select(Clock.now().aliased("n"), Clock.today().aliased("t"), Clock.wall().aliased("w")).build()
        assert sql == 'SELECT NOW() "n",CURRENT_DATE "t",CLOCK_TIMESTAMP() "w" FROM "public"."users"'
        assert Clock.now().python_type is datetime.datetime
        assert Clock.today().python_type is datetime.date

    def test_clock_plus_a_timedelta_binds_an_interval(self):
        later = Clock.now() + datetime.timedelta(minutes=5)
        sql, params = Users.select(later.aliased("t")).build()
        assert sql == 'SELECT NOW()+CAST($1 AS INTERVAL) "t" FROM "public"."users"'
        assert params == (datetime.timedelta(minutes=5),)
        assert later.python_type is datetime.datetime

    def test_field_arithmetic_with_an_expression(self):
        sql, _ = Users.select((Users.age + Users.name.length()).aliased("x")).build()
        assert sql == 'SELECT "users"."age"+LENGTH("users"."name") "x" FROM "public"."users"'

    def test_a_comparison_in_the_select_list_quotes_its_alias(self):
        sql, params = Users.select((Users.age > 3).aliased("adult")).build()
        assert sql == 'SELECT "users"."age">$1 "adult" FROM "public"."users"'
        assert params == (3,)

    def test_every_expression_is_an_expr(self):
        assert isinstance(Users.id, Expr)
        assert isinstance(Users.id.coalesce(0), Expr)
        assert isinstance(Users.id == 1, Expr)


class TestComparingExpressions:
    def test_an_expression_compared_with_a_value(self):
        sql, params = Users.select(Users.id).where(Users.email.lower() == "a@b.c").build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE LOWER("users"."email")=$1'
        assert params == ("a@b.c",)

    def test_a_field_compared_with_an_expression(self):
        sql, _ = Users.select(Users.id).where(Users.created_at < Clock.now()).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE "users"."created_at"<NOW()'

    def test_a_field_compared_with_another_field_by_any_operator(self):
        sql, _ = Orders.select(Orders.id).where(Orders.amount > Orders.user_id).build()
        assert sql == 'SELECT "orders"."id" FROM "public"."orders" WHERE "orders"."amount">"orders"."user_id"'


class TestOrderAndGroup:
    def test_order_by_an_expression(self):
        sql, _ = Users.select(Users.id).order_by(Users.name.lower().desc()).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" ORDER BY LOWER("users"."name") DESC'

    def test_group_by_an_expression(self):
        day = Users.created_at.cast(datetime.date)
        sql, _ = Users.select(day.aliased("d"), Users.id.count().aliased("n")).group_by(day).build()
        assert sql == (
            'SELECT CAST("users"."created_at" AS DATE) "d",COUNT("users"."id") "n" FROM "public"."users" '
            'GROUP BY CAST("users"."created_at" AS DATE)'
        )


class TestCount:
    def test_count_rows(self):
        sql, params = Users.where(Users.age > 3).count().build()
        assert sql == 'SELECT COUNT(*) FROM "public"."users" WHERE "users"."age">$1'
        assert params == (3,)


class TestWrites:
    def test_insert_values_take_expressions(self):
        sql, params = Users.insert(name="a", created_at=Clock.now(), age=Posts.select(Posts.id.count()).as_scalar()).build()
        assert sql == (
            'INSERT INTO "public"."users" ("name","created_at","age") '
            'VALUES ($1,NOW(),(SELECT COUNT("posts"."id") FROM "public"."posts"))'
        )
        assert params == ("a",)

    def test_insert_returning_an_expression(self):
        sql, params = Users.insert(name="a").returning(Users.id, Users.name.upper().aliased("n")).build()
        assert sql == 'INSERT INTO "public"."users" ("name") VALUES ($1) RETURNING "users"."id",UPPER("users"."name") "n"'
        assert params == ("a",)

    def test_update_set_takes_expressions(self):
        sql, params = Users.update(age=Users.age + 1, name=Users.name.lower(), created_at=Clock.now()).where(
            Users.id == 7
        ).build()
        assert sql == (
            'UPDATE "public"."users" SET "age"="users"."age"+$1,"name"=LOWER("users"."name"),"created_at"=NOW() '
            'WHERE "users"."id"=$2'
        )
        assert params == (1, 7)

    def test_upsert_do_update_takes_expressions(self):
        sql, params = (
            Users.insert(email="a", age=1)
            .on_conflict(Users.email)
            .do_update(age=Users.age.coalesce(0) + 1, created_at=Clock.now())
            .build()
        )
        assert sql == (
            'INSERT INTO "public"."users" ("email","age") VALUES ($1,$2) ON CONFLICT ("email") '
            'DO UPDATE SET "age"=COALESCE("users"."age",$3)+$4, "created_at"=NOW()'
        )
        assert params == ("a", 1, 0, 1)
