"""Predicates: any boolean expression filters -- EXISTS, NOT, = ANY, IN (subquery), IS DISTINCT FROM, LIKE ESCAPE."""

from d2 import Clock
from .conftest import Posts, Users


class TestExists:
    def test_exists(self):
        posts = Posts.where(Posts.user_id == Users.id).exists()
        sql, params = Users.select(Users.id).where(posts).build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users" WHERE EXISTS '
            '(SELECT 1 FROM "public"."posts" WHERE "users"."id"="posts"."user_id")'
        )
        assert params == ()

    def test_not_exists(self):
        sql, _ = Users.select(Users.id).where(~Posts.where(Posts.user_id == Users.id).exists()).build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users" WHERE NOT EXISTS '
            '(SELECT 1 FROM "public"."posts" WHERE "users"."id"="posts"."user_id")'
        )

    def test_exists_in_a_delete_and_an_update(self):
        posts = Posts.where(Posts.user_id == Users.id).exists()
        sub = '(SELECT 1 FROM "public"."posts" WHERE "users"."id"="posts"."user_id")'
        assert Users.delete().where(~posts).build()[0] == f'DELETE FROM "public"."users" WHERE NOT EXISTS {sub}'
        assert Users.update(age=1).where(posts).build()[0] == f'UPDATE "public"."users" SET "age"=$1 WHERE EXISTS {sub}'


    def test_exists_binds_in_render_order(self):
        sql, params = (
            Users.select(Users.id)
            .where(Users.age > 1)
            .where(Posts.where(Posts.title == "x").exists())
            .build()
        )
        assert sql.endswith('WHERE "users"."age">$1 AND EXISTS (SELECT 1 FROM "public"."posts" WHERE "posts"."title"=$2)')
        assert params == (1, "x")

    def test_exists_is_a_selectable_bool(self):
        flag = Posts.where(Posts.user_id == Users.id).exists()
        assert flag.python_type is bool
        sql, _ = Users.select(Users.id, flag.aliased("has_posts")).build()
        assert sql == (
            'SELECT "users"."id",EXISTS (SELECT 1 FROM "public"."posts" WHERE "users"."id"="posts"."user_id") '
            '"has_posts" FROM "public"."users"'
        )

    def test_exists_builds_on_its_own(self):
        sql, params = Users.where(Users.email == "a").exists().build()
        assert sql == 'SELECT EXISTS (SELECT 1 FROM "public"."users" WHERE "users"."email"=$1)'
        assert params == ("a",)


class TestNot:
    def test_not_a_filter(self):
        sql, params = Users.select(Users.id).where(~(Users.age > 3)).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE NOT "users"."age">$1'
        assert params == (3,)

    def test_not_a_compound(self):
        sql, _ = Users.select(Users.id).where(~((Users.age > 3) | (Users.name == "a"))).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE NOT ("users"."age">$1 OR "users"."name"=$2)'

    def test_combining_with_and_or(self):
        has = Posts.where(Posts.user_id == Users.id).exists()
        sql, _ = Users.select(Users.id).where((Users.age > 3) & ~has).build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users" WHERE "users"."age">$1 AND NOT EXISTS '
            '(SELECT 1 FROM "public"."posts" WHERE "users"."id"="posts"."user_id")'
        )


class TestAnyAndIn:
    def test_isin_a_subquery(self):
        authors = Posts.select(Posts.user_id).where(Posts.title == "x")
        sql, params = Users.select(Users.id).where(Users.id.isin(authors)).build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users" WHERE "users"."id" IN '
            '(SELECT "posts"."user_id" FROM "public"."posts" WHERE "posts"."title"=$1)'
        )
        assert params == ("x",)

    def test_notin_a_subquery(self):
        sql, _ = Users.select(Users.id).where(Users.id.notin(Posts.select(Posts.user_id))).build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users" WHERE "users"."id" NOT IN '
            '(SELECT "posts"."user_id" FROM "public"."posts")'
        )

    def test_isin_an_array_expression(self):
        sql, params = Users.select(Users.id).where(Users.name.isin(Users.email.lower())).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE "users"."name"=ANY(LOWER("users"."email"))'
        assert params == ()

    def test_isin_takes_any_iterable_as_one_list(self):
        _, params = Users.select(Users.id).where(Users.id.isin((1, 2))).build()
        assert params == ([1, 2],)


class TestDistinctFrom:
    def test_is_distinct_from(self):
        sql, params = Users.select(Users.id).where(Users.name.is_distinct_from("a")).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE "users"."name" IS DISTINCT FROM $1'
        assert params == ("a",)

    def test_is_not_distinct_from_another_expression(self):
        sql, _ = Users.select(Users.id).where(Users.name.is_not_distinct_from(Users.email)).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE "users"."name" IS NOT DISTINCT FROM "users"."email"'


class TestLike:
    def test_like_with_escape(self):
        sql, params = Users.select(Users.id).where(Users.name.like("a\\_%", escape="\\")).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE "users"."name" LIKE $1 ESCAPE \'\\\''
        assert params == ("a\\_%",)


class TestBooleanExpressions:
    def test_a_boolean_expression_filters(self):
        sql, _ = Users.select(Users.id).where(Users.created_at.cast(bool)).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE CAST("users"."created_at" AS BOOLEAN)'

    def test_comparison_with_clock(self):
        sql, _ = Users.select(Users.id).where(~(Users.created_at < Clock.now())).build()
        assert sql == 'SELECT "users"."id" FROM "public"."users" WHERE NOT "users"."created_at"<NOW()'
