"""A serial column's sequence: the next value, and moving it past the rows already there."""

from .conftest import Users


def test_next():
    sql, params = Users.id.sequence().next().build()
    assert sql == "SELECT NEXTVAL(PG_GET_SERIAL_SEQUENCE($1,$2))"
    assert params == ('"public"."users"', "id")


def test_reset_to_max():
    sql, params = Users.id.sequence().reset_to_max().build()
    assert sql == (
        'SELECT SETVAL(PG_GET_SERIAL_SEQUENCE($1,$2),COALESCE(MAX("users"."id"),0)+1,false) FROM "public"."users"'
    )
    assert params == ('"public"."users"', "id")
