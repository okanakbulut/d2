---
title: Writes
description: "INSERT, UPDATE, DELETE, upsert, returning, and excluded()."
---

```python
>>> from d2 import Table, Field, PrimaryKey, Unique, field, excluded, db
>>> class User(Table):
...     id:       PrimaryKey[int] = field(default=db.serial())
...     username: Unique[str]
...     email:    Unique[str]
...
>>> class Post(Table):
...     id:      PrimaryKey[int] = field(default=db.serial())
...     user_id: Field[int]
...     title:   Field[str]
...     body:    Field[str | None]
...

```

## INSERT

### Single row

Pass column values as keyword arguments:

```python
>>> q = User.insert(username="alice", email="alice@example.com")
>>> q.build()
('INSERT INTO "public"."user" ("username","email") VALUES ($1,$2)', ('alice', 'alice@example.com'))

```

`insert()` sends exactly the columns you pass. Omit server-defaulted columns (e.g. a `PrimaryKey` with `default=db.serial()`) to let the database fill them, or pass them explicitly to override:

```python
>>> User.insert(id=42, username="alice", email="alice@example.com").build()
('INSERT INTO "public"."user" ("id","username","email") VALUES ($1,$2,$3)', (42, 'alice', 'alice@example.com'))

```

### Multiple rows

Pass a list of dicts. All dicts must have the same keys:

```python
>>> rows = [
...     {"username": "alice", "email": "alice@example.com"},
...     {"username": "bob",   "email": "bob@example.com"},
... ]
>>> User.insert(rows).build()
('INSERT INTO "public"."user" ("username","email") SELECT * FROM unnest(CAST($1 AS TEXT[]),CAST($2 AS TEXT[]))', (['alice', 'bob'], ['alice@example.com', 'bob@example.com']))

```

Each column travels as one typed array, so any number of rows is one statement with one parameter per column:
run it with `conn.execute(q)`. The values must be plain values; an expression in a row raises `TypeError`.

### From a query

`insert_from(query, columns=...)` renders `INSERT ... SELECT`. The columns default to the query's output names:

```python
>>> Post.insert_from(User.select(User.id, User.username).where(User.id > 1), columns=[Post.user_id, Post.title]).build()
('INSERT INTO "public"."post" ("user_id","title") SELECT "user"."id","user"."username" FROM "public"."user" WHERE "user"."id">$1', (1,))

```

### returning

Get columns back from an insert:

```python
>>> User.insert(username="alice", email="alice@example.com").returning(User.id).build()
('INSERT INTO "public"."user" ("username","email") VALUES ($1,$2) RETURNING "user"."id"', ('alice', 'alice@example.com'))

```

---

## on_conflict (upsert)

Chain `.on_conflict(*target_fields)` after `.insert()` to build an `ON CONFLICT` clause.

### do_nothing

```python
>>> q = (
...     User
...     .insert(username="alice", email="alice@example.com")
...     .on_conflict(User.email)
...     .do_nothing()
... )
>>> q.build()
('INSERT INTO "public"."user" ("username","email") VALUES ($1,$2) ON CONFLICT ("email") DO NOTHING', ('alice', 'alice@example.com'))

```

### do_update

```python
>>> q = (
...     User
...     .insert(username="alice", email="alice@example.com")
...     .on_conflict(User.email)
...     .do_update(username="alice_updated", email=excluded(User.email))
...     .returning(User.id, User.username)
... )
>>> q.build()
('INSERT INTO "public"."user" ("username","email") VALUES ($1,$2) ON CONFLICT ("email") DO UPDATE SET "username"=$3, "email"=EXCLUDED."email" RETURNING "user"."id","user"."username"', ('alice', 'alice@example.com', 'alice_updated'))

```

`excluded(field)` renders as `EXCLUDED."column"` — the value that was rejected by the conflict. Use it to refer to the incoming row in the `DO UPDATE SET` clause.

`do_update` / `update` are aliases for the same method.

`.where(cond)` after `do_update` updates only the conflicting rows that meet it. Leave the target out to skip
any conflict: `on_conflict().do_nothing()` renders `ON CONFLICT DO NOTHING` (`do_update` needs a target).

```python
>>> q = (
...     User
...     .insert(username="alice", email="alice@example.com")
...     .on_conflict(User.email)
...     .do_update(username=excluded(User.username))
...     .where(User.username.is_distinct_from(excluded(User.username)))
... )
>>> q.build()
('INSERT INTO "public"."user" ("username","email") VALUES ($1,$2) ON CONFLICT ("email") DO UPDATE SET "username"=EXCLUDED."username" WHERE "user"."username" IS DISTINCT FROM EXCLUDED."username"', ('alice', 'alice@example.com'))
>>> User.insert(username="alice", email="a@x").on_conflict().do_nothing().build()
('INSERT INTO "public"."user" ("username","email") VALUES ($1,$2) ON CONFLICT DO NOTHING', ('alice', 'a@x'))

```

### was_inserted

In an upsert's `returning`, `User.was_inserted()` is true for a row the insert made and false for one the conflict
updated:

```python
>>> q = (
...     User
...     .insert(username="alice", email="alice@example.com")
...     .on_conflict(User.email)
...     .do_update(username=excluded(User.username))
...     .returning(User.id, User.was_inserted().aliased("created"))
... )
>>> q.build()[0].split(" RETURNING ")[1]
'"user"."id","user"."xmax"=0 "created"'

```

---

## UPDATE

```python
>>> User.update(username="bob").where(User.id == 1).build()
('UPDATE "public"."user" SET "username"=$1 WHERE "user"."id"=$2', ('bob', 1))

```

Multiple `.where()` calls are ANDed together:

```python
>>> q = (
...     User
...     .update(username="bob", email="bob@example.com")
...     .where(User.id > 0)
...     .where(User.email.isnotnull())
... )
>>> q.build()
('UPDATE "public"."user" SET "username"=$1,"email"=$2 WHERE "user"."id">$3 AND "user"."email" IS NOT NULL', ('bob', 'bob@example.com', 0))

```

Assign a field value to another field (column-to-column update):

```python
>>> Post.update(title=Post.body).where(Post.id == 1).build()
('UPDATE "public"."post" SET "title"="post"."body" WHERE "post"."id"=$1', (1,))

```

`.from_(other)` joins another table, or an aliased query, into the update; `.returning(...)` gives values back:

```python
>>> q = (
...     Post
...     .update(title=User.username)
...     .from_(User)
...     .where(User.id == Post.user_id)
...     .returning(Post.id)
... )
>>> q.build()
('UPDATE "public"."post" SET "title"="user"."username" FROM "public"."user" WHERE "user"."id"="post"."user_id" RETURNING "post"."id"', ())

```

---

## DELETE

```python
>>> User.delete().where(User.id == 99).build()
('DELETE FROM "public"."user" WHERE "user"."id"=$1', (99,))

```

Without a `.where()` the DELETE will affect every row. d2 does not add any safety guard — always filter.

`.using(other)` joins another table, or an aliased query, into the delete; `.returning(...)` gives the deleted values back:

```python
>>> Post.delete().using(User).where(User.id == Post.user_id).where(User.username == "gone").returning(Post.id).build()
('DELETE FROM "public"."post" USING "public"."user" WHERE "user"."id"="post"."user_id" AND "user"."username"=$1 RETURNING "post"."id"', ('gone',))

```

## Writes in WITH

Name a write that has `returning(...)` with `.aliased(name)`, and `With(...)` runs it before the main statement;
the main statement reads what it returned by that name:

```python
>>> from d2 import With
>>> made = User.insert(username="alice", email="a@x").on_conflict().do_nothing().returning(User.id).aliased("made")
>>> With(made, query=Post.insert_from(made.select(made.id, made.id), columns=[Post.user_id, Post.title])).build()
('WITH "made" AS (INSERT INTO "public"."user" ("username","email") VALUES ($1,$2) ON CONFLICT DO NOTHING RETURNING "user"."id") INSERT INTO "public"."post" ("user_id","title") SELECT "made"."id","made"."id" FROM "made"', ('alice', 'a@x'))
>>> gone = Post.delete().where(Post.user_id == 1).returning(Post.user_id).aliased("gone")
>>> With(gone, query=User.update(username="left").from_(gone).where(User.id == gone.user_id)).build()
('WITH "gone" AS (DELETE FROM "public"."post" WHERE "post"."user_id"=$1 RETURNING "post"."user_id") UPDATE "public"."user" SET "username"=$2 FROM "gone" WHERE "user"."id"="gone"."user_id"', (1, 'left'))

```
