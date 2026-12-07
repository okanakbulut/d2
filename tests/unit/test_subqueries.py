"""Unit tests for aliased subqueries and scalar subqueries."""

from d2.query import ScalarSubquery
from d2.schema import Field
from .conftest import Users, Orders


class TestAliasedSubquery:
    def test_aliased_returns_entity_type(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        assert isinstance(view, type)

    def test_aliased_exposes_plain_column_as_field(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        assert isinstance(view.user_id, Field)

    def test_aliased_exposes_aliased_agg_as_field(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        assert isinstance(view.total, Field)

    def test_aliased_does_not_expose_unnamed_agg(self):
        inner = Orders.select(Orders.amount.sum())  # no alias
        view = inner.aliased("rev")
        assert not hasattr(view, "")


class TestSubqueryJoin:
    def test_join_renders_full_subquery_sql(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        q = Users.select(Users.name).join(view, on=Users.id == view.user_id)
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."name" FROM "public"."users"'
            ' JOIN (SELECT "orders"."user_id",SUM("orders"."amount") "total"'
            ' FROM "public"."orders" GROUP BY "orders"."user_id") "rev"'
            ' ON "users"."id"="rev"."user_id"'
        )
        assert params == ()

    def test_left_join_subquery(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        q = Users.select(Users.name).left_join(view, on=Users.id == view.user_id)
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."name" FROM "public"."users"'
            ' LEFT JOIN (SELECT "orders"."user_id",SUM("orders"."amount") "total"'
            ' FROM "public"."orders" GROUP BY "orders"."user_id") "rev"'
            ' ON "users"."id"="rev"."user_id"'
        )
        assert params == ()

    def test_subquery_column_in_outer_where(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        q = (Users.select(Users.name)
             .join(view, on=Users.id == view.user_id)
             .where(view.total > 1000))
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."name" FROM "public"."users"'
            ' JOIN (SELECT "orders"."user_id",SUM("orders"."amount") "total"'
            ' FROM "public"."orders" GROUP BY "orders"."user_id") "rev"'
            ' ON "users"."id"="rev"."user_id"'
            ' WHERE "rev"."total">$1'
        )
        assert params == (1000,)

    def test_subquery_column_in_outer_select(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id)
        view = inner.aliased("rev")
        q = (Users.select(Users.name, view.total)
             .join(view, on=Users.id == view.user_id))
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."name","rev"."total" FROM "public"."users"'
            ' JOIN (SELECT "orders"."user_id",SUM("orders"."amount") "total"'
            ' FROM "public"."orders" GROUP BY "orders"."user_id") "rev"'
            ' ON "users"."id"="rev"."user_id"'
        )
        assert params == ()

    def test_inner_subquery_params_numbered_before_outer(self):
        inner = Orders.select(Orders.user_id, Orders.amount.sum().aliased("total")).group_by(Orders.user_id).having(Orders.amount.sum() > 50)
        view = inner.aliased("rev")
        q = (Users.select(Users.name)
             .join(view, on=Users.id == view.user_id)
             .where(Users.name == "alice"))
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."name" FROM "public"."users"'
            ' JOIN (SELECT "orders"."user_id",SUM("orders"."amount") "total"'
            ' FROM "public"."orders" GROUP BY "orders"."user_id"'
            ' HAVING SUM("orders"."amount")>$1) "rev"'
            ' ON "users"."id"="rev"."user_id"'
            ' WHERE "users"."name"=$2'
        )
        assert params == (50, "alice")


class TestAsScalar:
    def test_as_scalar_returns_scalar_subquery(self):
        qb = Users.select(Users.age.avg())
        assert isinstance(qb.as_scalar(), ScalarSubquery)

    def test_scalar_subquery_in_where_no_inner_params(self):
        avg_age_qb = Users.select(Users.age.avg())
        q = Users.select(Users.id).where(Users.age > avg_age_qb.as_scalar())
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users"'
            ' WHERE "users"."age">(SELECT AVG("users"."age") FROM "public"."users")'
        )
        assert params == ()

    def test_scalar_subquery_params_flow_to_outer(self):
        inner = Users.select(Users.age.avg()).where(Users.id > 0)
        q = Users.select(Users.id).where(Users.age > inner.as_scalar()).where(Users.name == "alice")
        sql, params = q.build()
        assert sql == (
            'SELECT "users"."id" FROM "public"."users"'
            ' WHERE "users"."age">(SELECT AVG("users"."age") FROM "public"."users" WHERE "users"."id">$1)'
            ' AND "users"."name"=$2'
        )
        assert params == (0, "alice")


class TestMembershipOverSetOp:
    def test_isin_union_renders_the_set_operation(self):
        ids = Orders.select(Orders.user_id).where(Orders.amount > 5).union(Users.select(Users.id))
        sql, params = Users.select(Users.name).where(Users.id.isin(ids)).build()
        assert sql == (
            'SELECT "users"."name" FROM "public"."users" WHERE "users"."id" IN'
            ' ((SELECT "orders"."user_id" FROM "public"."orders" WHERE "orders"."amount">$1)'
            ' UNION (SELECT "users"."id" FROM "public"."users"))'
        )
        assert params == (5,)

    def test_notin_union_renders_the_set_operation(self):
        ids = Orders.select(Orders.user_id).union(Users.select(Users.id))
        sql, _ = Users.select(Users.name).where(Users.id.notin(ids)).build()
        assert 'NOT IN ((SELECT "orders"."user_id"' in sql
