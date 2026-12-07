"""Write shapes: bulk insert as one statement, INSERT ... SELECT, UPDATE ... FROM, DELETE ... USING, RETURNING."""

import pytest

from d2 import Clock, Value, With, excluded
from .conftest import Docs, Orders, Posts, Users


class TestBulkInsert:
    def test_rows_insert_in_one_statement_of_column_arrays(self):
        sql, params = Users.insert([{"name": "a", "age": 1}, {"name": "b", "age": 2}]).build()
        assert sql == (
            'INSERT INTO "public"."users" ("name","age") '
            'SELECT * FROM unnest(CAST($1 AS TEXT[]),CAST($2 AS BIGINT[]))'
        )
        assert params == (["a", "b"], [1, 2])

    def test_bulk_insert_with_upsert_and_returning(self):
        sql, params = (
            Users.insert([{"email": "a", "age": 1}, {"email": "b", "age": 2}])
            .on_conflict(Users.email)
            .do_update(age=excluded(Users.age))
            .returning(Users.id)
            .build()
        )
        assert sql == (
            'INSERT INTO "public"."users" ("email","age") '
            'SELECT * FROM unnest(CAST($1 AS TEXT[]),CAST($2 AS BIGINT[])) '
            'ON CONFLICT ("email") DO UPDATE SET "age"=EXCLUDED."age" RETURNING "users"."id"'
        )
        assert params == (["a", "b"], [1, 2])

    def test_an_expression_in_a_bulk_row_is_refused(self):
        with pytest.raises(TypeError):
            Users.insert([{"name": "a", "created_at": Clock.now()}]).build()


    def test_json_travels_as_text_so_an_array_value_stays_one_value(self):
        sql, params = Docs.insert([{"data": [1, 2]}, {"data": {"a": None}}, {"data": None}]).build()
        assert sql == 'INSERT INTO "public"."docs" ("data") SELECT * FROM unnest(CAST(CAST($1 AS TEXT[]) AS JSONB[]))'
        assert params == (['[1,2]', '{"a":null}', None],)


class TestInsertFromQuery:
    def test_insert_from_a_query(self):
        authors = Posts.select(Posts.user_id, Posts.title).where(Posts.id > 3)
        sql, params = Orders.insert_from(authors, columns=[Orders.user_id, Orders.id]).build()
        assert sql == (
            'INSERT INTO "public"."orders" ("user_id","id") '
            'SELECT "posts"."user_id","posts"."title" FROM "public"."posts" WHERE "posts"."id">$1'
        )
        assert params == (3,)

    def test_columns_default_to_the_query_output_names(self):
        q = Posts.select(Posts.user_id, Posts.id.count().aliased("amount")).group_by(Posts.user_id)
        sql, _ = Orders.insert_from(q).build()
        assert sql.startswith('INSERT INTO "public"."orders" ("user_id","amount") SELECT')

    def test_insert_from_with_targetless_do_nothing_and_returning(self):
        sql, params = (
            Orders.insert_from(Posts.select(Posts.user_id).where(Posts.title == "x"), columns=[Orders.user_id])
            .on_conflict()
            .do_nothing()
            .returning(Orders.id)
            .build()
        )
        assert sql == (
            'INSERT INTO "public"."orders" ("user_id") SELECT "posts"."user_id" FROM "public"."posts" '
            'WHERE "posts"."title"=$1 ON CONFLICT DO NOTHING RETURNING "orders"."id"'
        )
        assert params == ("x",)


class TestConflict:
    def test_targetless_do_nothing(self):
        sql, _ = Users.insert(email="a").on_conflict().do_nothing().build()
        assert sql == 'INSERT INTO "public"."users" ("email") VALUES ($1) ON CONFLICT DO NOTHING'

    def test_do_update_needs_a_target(self):
        with pytest.raises(ValueError):
            Users.insert(email="a").on_conflict().do_update(age=1).build()

    def test_do_update_where(self):
        sql, params = (
            Users.insert(email="a", age=5)
            .on_conflict(Users.email)
            .do_update(age=excluded(Users.age))
            .where(Users.age.is_distinct_from(excluded(Users.age)))
            .returning(Users.id)
            .build()
        )
        assert sql == (
            'INSERT INTO "public"."users" ("email","age") VALUES ($1,$2) ON CONFLICT ("email") '
            'DO UPDATE SET "age"=EXCLUDED."age" WHERE "users"."age" IS DISTINCT FROM EXCLUDED."age" '
            'RETURNING "users"."id"'
        )
        assert params == ("a", 5)


class TestUpdate:
    def test_update_from(self):
        sql, params = (
            Users.update(age=Orders.amount)
            .from_(Orders)
            .where(Orders.user_id == Users.id)
            .where(Orders.amount > 9)
            .build()
        )
        assert sql == (
            'UPDATE "public"."users" SET "age"="orders"."amount" FROM "public"."orders" '
            'WHERE "users"."id"="orders"."user_id" AND "orders"."amount">$1'
        )
        assert params == (9,)

    def test_update_from_a_subquery(self):
        totals = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).where(
            Orders.amount > 1
        ).group_by(Orders.user_id).aliased("totals")
        sql, params = (
            Users.update(age=totals.total).from_(totals).where(totals.user_id == Users.id).where(Users.name == "x").build()
        )
        assert sql == (
            'UPDATE "public"."users" SET "age"="totals"."total" FROM (SELECT "orders"."user_id",SUM("orders"."amount") '
            '"total" FROM "public"."orders" WHERE "orders"."amount">$1 GROUP BY "orders"."user_id") "totals" '
            'WHERE "users"."id"="totals"."user_id" AND "users"."name"=$2'
        )
        assert params == (1, "x")

    def test_update_returning(self):
        sql, params = Users.update(age=Users.age + 1).where(Users.id == 2).returning(Users.id, Users.age).build()
        assert sql == (
            'UPDATE "public"."users" SET "age"="users"."age"+$1 WHERE "users"."id"=$2 '
            'RETURNING "users"."id","users"."age"'
        )
        assert params == (1, 2)


class TestDelete:
    def test_delete_using(self):
        sql, params = Posts.delete().using(Users).where(Posts.user_id == Users.id).where(Users.age < 3).build()
        assert sql == (
            'DELETE FROM "public"."posts" USING "public"."users" '
            'WHERE "users"."id"="posts"."user_id" AND "users"."age"<$1'
        )
        assert params == (3,)

    def test_delete_returning(self):
        sql, params = Posts.delete().where(Posts.id == 4).returning(Posts.id, Posts.title.upper().aliased("t")).build()
        assert sql == 'DELETE FROM "public"."posts" WHERE "posts"."id"=$1 RETURNING "posts"."id",UPPER("posts"."title") "t"'
        assert params == (4,)


class TestWritesInWith:
    def test_an_insert_returning_feeds_the_main_insert(self):
        made = Users.insert(name="a", email="e").on_conflict().do_nothing().returning(Users.id).aliased("made")
        main = Posts.insert_from(made.select(made.id, Value("hi").aliased("title")), columns=[Posts.user_id, Posts.title])
        sql, params = With(made, query=main).build()
        assert sql == (
            'WITH "made" AS (INSERT INTO "public"."users" ("name","email") VALUES ($1,$2) ON CONFLICT DO NOTHING '
            'RETURNING "users"."id") '
            'INSERT INTO "public"."posts" ("user_id","title") SELECT "made"."id",CAST($3 AS TEXT) "title" FROM "made"'
        )
        assert params == ("a", "e", "hi")

    def test_a_delete_before_the_main_update(self):
        gone = Posts.delete().where(Posts.user_id == 1).returning(Posts.id).aliased("gone")
        sql, params = With(gone, query=Users.update(age=0).where(Users.id == 2)).build()
        assert sql == (
            'WITH "gone" AS (DELETE FROM "public"."posts" WHERE "posts"."user_id"=$1 RETURNING "posts"."id") '
            'UPDATE "public"."users" SET "age"=$2 WHERE "users"."id"=$3'
        )
        assert params == (1, 0, 2)

    def test_the_main_update_reads_the_cte_by_name(self):
        gone = Posts.delete().returning(Posts.user_id).aliased("gone")
        sql, _ = With(gone, query=Users.update(age=0).from_(gone).where(Users.id == gone.user_id)).build()
        assert sql == (
            'WITH "gone" AS (DELETE FROM "public"."posts" RETURNING "posts"."user_id") '
            'UPDATE "public"."users" SET "age"=$1 FROM "gone" WHERE "users"."id"="gone"."user_id"'
        )

    def test_a_select_reads_what_an_update_returned(self):
        moved = Users.update(age=1).returning(Users.id).aliased("moved")
        sql, params = With(moved, query=moved.select(moved.id.count())).build()
        assert sql == (
            'WITH "moved" AS (UPDATE "public"."users" SET "age"=$1 RETURNING "users"."id") '
            'SELECT COUNT("moved"."id") FROM "moved"'
        )
        assert params == (1,)


class TestWasInserted:
    def test_returning_tells_an_insert_from_an_update(self):
        q = (
            Users.insert(email="a", name="n")
            .on_conflict(Users.email)
            .do_update(name=excluded(Users.name))
            .returning(Users.id, Users.was_inserted().aliased("created"))
        )
        sql, _ = q.build()
        assert sql.endswith('RETURNING "users"."id","users"."xmax"=0 "created"')
        assert Users.was_inserted().python_type is bool


class TestScalarSubqueryInWrites:
    def test_an_update_compares_with_a_scalar_subquery_in_parentheses(self):
        p = Posts.aliased("p")
        newest = p.select(p.user_id).order_by(p.id.desc()).limit(1)
        sql, _ = Users.update(age=1).where(Users.id == newest.as_scalar()).build()
        assert sql.endswith(
            'WHERE "users"."id"=(SELECT "p"."user_id" FROM "public"."posts" "p" ORDER BY "p"."id" DESC LIMIT 1)'
        )

    def test_a_delete_compares_with_a_scalar_subquery_in_parentheses(self):
        newest = Posts.select(Posts.user_id).order_by(Posts.id.desc()).limit(1)
        sql, _ = Users.delete().where(Users.id == newest.as_scalar()).build()
        assert '"id"=(SELECT ' in sql
