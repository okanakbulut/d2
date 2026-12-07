---
title: Connection
description: "AsyncConnection, fetch / execute / fetchval, and transactions."
---

## AsyncConnection

`AsyncConnection` wraps an `asyncpg` connection and adds query-builder integration and `msgspec` deserialisation.

```python
>>> import asyncpg  # doctest: +SKIP
>>> from d2 import AsyncConnection  # doctest: +SKIP
>>> raw = await asyncpg.connect("postgresql://localhost/mydb")  # doctest: +SKIP
>>> conn = AsyncConnection(raw)  # doctest: +SKIP

```

You can also pass a custom dialect (currently only `PostgresDialect` is implemented):

```python
>>> from d2.dialect import PostgresDialect  # doctest: +SKIP
>>> conn = AsyncConnection(raw, dialect=PostgresDialect())  # doctest: +SKIP

```

---

## fetch

Executes a SELECT query and deserialises the results.

### Fetch a list

```python
>>> import msgspec
>>> class UserRow(msgspec.Struct):
...     id: int
...     name: str
...
>>> rows = await conn.fetch(  # doctest: +SKIP
...     User.select(User.id, User.name),
...     list[UserRow],
... )

```

### Fetch one (or None)

```python
>>> row = await conn.fetch(  # doctest: +SKIP
...     User.select(User.id, User.name).where(User.id == 42),
...     UserRow,
... )

```

### Fetch JSON

When the query ends with `.json()`, `fetch` decodes the JSON payload and deserialises it into the result type. A JSON codec is registered on the underlying connection automatically (once per `AsyncConnection` instance):

```python
>>> class UserWithPosts(msgspec.Struct):
...     id: int
...     name: str
...     posts: list[dict]
...
>>> from d2 import Table, Field, PrimaryKey, field, With  # doctest: +SKIP
>>> result = await conn.fetch(  # doctest: +SKIP
...     User.select(User.id, User.name).prefetch(
...         Post.select(Post.id, Post.title).aliased("posts")
...     ).json(),
...     list[UserWithPosts],
... )

```

---

## fetchval

Fetches a single scalar value from the first row of the result:

```python
>>> count = await conn.fetchval(  # doctest: +SKIP
...     User.select(User.id.count().aliased("n"))
... )

```

Useful for aggregates, `MAX`, `MIN`, or any query that projects a single column.

---

## execute

Executes INSERT, UPDATE, DELETE, or any write query. Returns the asyncpg command status string (e.g. `"INSERT 0 1"`):

```python
>>> status = await conn.execute(  # doctest: +SKIP
...     User.insert(username="alice", email="alice@example.com")
... )

```

---

## transaction

Returns the underlying asyncpg transaction context manager:

```python
>>> async with conn.transaction():  # doctest: +SKIP
...     await conn.execute(User.insert(username="alice", email="alice@example.com"))
...     await conn.execute(Post.insert(user_id=1, title="Hello"))

```

If any statement inside raises, the transaction is rolled back automatically.

---

## Session helpers

Small session-level operations that have no table to build a query from:

```python
>>> await conn.notify("jobs", "42")  # doctest: +SKIP
>>> async with conn.listen("jobs", on_job):  # doctest: +SKIP
...     ...
>>> async with conn.transaction():  # doctest: +SKIP
...     await conn.advisory_xact_lock("rebuild-index")   # released at commit
>>> tz = await conn.setting("TimeZone")  # doctest: +SKIP
>>> xid = await conn.transaction_id()  # doctest: +SKIP
>>> await conn.table_exists("public.users")  # doctest: +SKIP
>>> await conn.tables()  # doctest: +SKIP
>>> await conn.close()  # doctest: +SKIP

```

`transaction_id()` is `None` until the transaction writes; `tables()` returns `schema.table` names.

A serial column's sequence is reached from its field:

```python
>>> next_id = await conn.fetchval(User.id.sequence().next())  # doctest: +SKIP
>>> await conn.fetchval(User.id.sequence().reset_to_max())  # doctest: +SKIP

```

`Server` runs database-level statements on a connection of its own, so they never sit inside a transaction:

```python
>>> from d2 import Server
>>> server = Server("postgresql://localhost/postgres")
>>> await server.create_database("app_test", template="app_template")  # doctest: +SKIP
>>> await server.databases(prefix="app_")  # doctest: +SKIP
>>> await server.terminate("app_test")  # doctest: +SKIP
>>> await server.drop_database("app_test", force=True)  # doctest: +SKIP

```

---

## Raw SQL access

These are intended for the migration system and should rarely be needed in application code:

```python
>>> await conn.raw_execute("TRUNCATE TABLE users")  # doctest: +SKIP
>>> await conn.raw_execute("INSERT INTO users (name) VALUES ($1)", "alice")  # doctest: +SKIP
>>> rows = await conn.raw_fetch("SELECT id, name FROM users WHERE id > $1", 0)  # doctest: +SKIP
>>> async with conn.raw_transaction():  # doctest: +SKIP
...     await conn.raw_execute("DELETE FROM users")

```

---

## Result type mapping

`fetch` uses `msgspec.convert(dict(row), result_type)` under the hood. Any type that `msgspec` can decode works:

```python
>>> class UserStruct(msgspec.Struct):
...     id: int
...     name: str
...
>>> from dataclasses import dataclass
>>> @dataclass
... class UserDC:
...     id: int
...     name: str
...

```

- `msgspec.Struct` subclasses (recommended — fastest, type-safe)
- `dict` / `list[dict]`
- `dataclasses.dataclass` instances
- Plain `TypedDict`
