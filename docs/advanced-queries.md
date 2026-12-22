---
title: Advanced Queries
description: "CTEs, JSON output, jsonb, aggregates, prefetch, window functions, and scalar subqueries."
---

```python
>>> from typing import Any
>>> from d2 import Table, Field, PrimaryKey, Unique, field, TableMeta, With, db, Json, Rows
>>> class User(Table):
...     id:    PrimaryKey[int] = field(default=db.serial())
...     name:  Field[str]
...     email: Unique[str]
...
>>> class Post(Table):
...     id:      PrimaryKey[int] = field(default=db.serial())
...     user_id: Field[int]
...     title:   Field[str]
...
>>> class Comment(Table):
...     id:      PrimaryKey[int] = field(default=db.serial())
...     post_id: Field[int]
...     body:    Field[str]
...
>>> class EmpSalary(Table):
...     __meta__ = TableMeta(table="empsalary")
...     depname: Field[str]
...     empno:   Field[int]
...     salary:  Field[int]
...
>>> class Doc(Table):
...     id:   PrimaryKey[int] = field(default=db.serial())
...     data: Field[dict[str, Any]]
...

```

## CTEs (Common Table Expressions)

Use `With()` to attach named CTEs to a query. Each CTE is a query aliased to a name, and the final query references them like tables.

```python
>>> active = (
...     User
...     .select(User.id, User.email)
...     .where(User.email.isnotnull())
...     .aliased("active_users")
... )
>>> q = With(
...     active,
...     query=Post.select(Post.id, active.email).join(active, on=Post.user_id == active.id),
... )
>>> q.build()
('WITH "active_users" AS (SELECT "user"."id","user"."email" FROM "public"."user" WHERE "user"."email" IS NOT NULL) SELECT "post"."id","active_users"."email" FROM "public"."post" JOIN "active_users" ON "post"."user_id"="active_users"."id"', ())

```

### Multiple CTEs

Pass all CTE aliases before `query=`:

```python
>>> cte_a = (
...     User
...     .select(User.id, User.email)
...     .where(User.email.isnotnull())
...     .aliased("active_users")
... )
>>> cte_b = (
...     Post
...     .select(Post.id, Post.user_id)
...     .where(Post.id > 0)
...     .aliased("recent_posts")
... )
>>> q = With(
...     cte_a, cte_b,
...     query=Comment.select(Comment.id, Comment.post_id).join(cte_b, on=Comment.post_id == cte_b.id),
... )
>>> q.build()
('WITH "active_users" AS (SELECT "user"."id","user"."email" FROM "public"."user" WHERE "user"."email" IS NOT NULL), "recent_posts" AS (SELECT "post"."id","post"."user_id" FROM "public"."post" WHERE "post"."id">$1) SELECT "comment"."id","comment"."post_id" FROM "public"."comment" JOIN "recent_posts" ON "comment"."post_id"="recent_posts"."id"', (0,))

```

### Recursive CTEs

```python
>>> q = With(cte_a, query=Post.select(Post.id), recursive=True)
>>> q.build()[0].startswith("WITH RECURSIVE")
True

```

---

## JSON output

### json() — row-level

Wrap the entire result row in `row_to_json`:

```python
>>> User.select(User.id, User.name).json().build()
('SELECT row_to_json(t) FROM (SELECT "user"."id","user"."name" FROM "public"."user") t', ())

```

Pass `raw=True` to cast the result to `::text`:

```python
>>> User.select(User.id, User.name).json(raw=True).build()
('SELECT row_to_json(t)::text FROM (SELECT "user"."id","user"."name" FROM "public"."user") t', ())

```

When executing via `AsyncConnection.fetch()`, d2 auto-registers a JSON codec so the result is decoded into your `result_type` directly.

### prefetch() — nested JSON aggregation

`prefetch()` adds a lateral subquery that aggregates child rows as a JSON array:

```python
>>> posts_q = Post.select(Post.id, Post.title).aliased("post")
>>> q = User.select(User.id, User.name).prefetch(posts_q)
>>> q.build()
('SELECT "user"."id","user"."name",(SELECT COALESCE(json_agg(t),\'[]\'::json) FROM (SELECT "post"."id","post"."title" FROM "public"."post") t) AS "post" FROM "public"."user"', ())

```

For a single-row prefetch (child limited to 1 row), d2 emits `row_to_json` instead of `json_agg`:

```python
>>> latest_post = Post.select(Post.title).order_by(Post.id.desc()).limit(1).aliased("latest_post")
>>> User.select(User.id).prefetch(latest_post).build()
('SELECT "user"."id",(SELECT row_to_json(t) FROM (SELECT "post"."title" FROM "public"."post" ORDER BY "post"."id" DESC LIMIT 1) t) AS "latest_post" FROM "public"."user"', ())

```

---

## jsonb columns

Index a `jsonb` field like a dict. A string is a key, an int an array index; `.text()` reads the last step as text (`->>`):

```python
>>> Doc.select(Doc.data["region"].text().aliased("region"), Doc.data["tags"][0].aliased("first")).build()
('SELECT "doc"."data"->>$1 "region","doc"."data"->$2->CAST($3 AS INTEGER) "first" FROM "public"."doc"', ('region', 'tags', 0))

```

`has_key` (`?`) and `contains` (`@>`) are predicates. `contains` binds its value as-is, for the connection's jsonb codec to encode:

```python
>>> Doc.select(Doc.id).where(Doc.data.has_key("region") & Doc.data.contains({"tags": ["x"]})).build()
('SELECT "doc"."id" FROM "public"."doc" WHERE "doc"."data"?$1 AND "doc"."data"@>$2', ('region', {'tags': ['x']}))

```

`merge` (`||`) and `without` (`-`) build a new value, ready for an update:

```python
>>> Doc.update(data=Doc.data.merge(Json.object(n=9, binary=True)).without("tags")).where(Doc.id == 1).build()
('UPDATE "public"."doc" SET "data"=("doc"."data"||JSONB_BUILD_OBJECT(\'n\',CAST($1 AS BIGINT)))-$2 WHERE "doc"."id"=$3', (9, 'tags', 1))

```

`path_exists` runs a JSON path, with `vars` for its `$name` variables. `json_type()` is `jsonb_typeof`.

```python
>>> Doc.select(Doc.id).where(Doc.data.path_exists("$.** ? (@.id == $r)", vars=Json.object(r=7, binary=True))).build()
('SELECT "doc"."id" FROM "public"."doc" WHERE JSONB_PATH_EXISTS("doc"."data",$1,JSONB_BUILD_OBJECT(\'r\',CAST($2 AS BIGINT)))', ('$.** ? (@.id == $r)', 7))

```

## Building JSON

`Json.object` builds an object from keyword or dict pairs, `Json.array` an array; `binary=True` gives `jsonb`. A plain value is bound with a cast, so PostgreSQL knows its type:

```python
>>> User.select(Json.object(id=User.id, name=User.name).aliased("u")).build()
('SELECT JSON_BUILD_OBJECT(\'id\',"user"."id",\'name\',"user"."name") "u" FROM "public"."user"', ())

```

`Table.to_json()` is the whole row as JSON (`to_jsonb` with `binary=True`).

## Aggregates

`json_agg`, `array_agg`, `object_agg` and `bool_or` take `order_by` and `filter`, and `distinct` where it applies. `Rows.count()` is `COUNT(*)`:

```python
>>> Post.select(Post.user_id, Post.title.array_agg(order_by=Post.id).aliased("titles"), Rows.count(filter=Post.title.like("A%")).aliased("a")).group_by(Post.user_id).build()
('SELECT "post"."user_id",ARRAY_AGG("post"."title" ORDER BY "post"."id") "titles",COUNT(*) FILTER (WHERE "post"."title" LIKE $1) "a" FROM "public"."post" GROUP BY "post"."user_id"', ('A%',))

```

```python
>>> Post.select(Post.to_json().json_agg(order_by=Post.id.desc()).aliased("posts")).build()
('SELECT JSON_AGG(TO_JSON("post") ORDER BY "post"."id" DESC) "posts" FROM "public"."post"', ())

```

`as_array()` turns a one-column query into `ARRAY(subquery)`:

```python
>>> User.select(User.id, Post.select(Post.id).where(Post.user_id == User.id).as_array().aliased("post_ids")).build()
('SELECT "user"."id",ARRAY(SELECT "post"."id" FROM "public"."post" WHERE "user"."id"="post"."user_id") "post_ids" FROM "public"."user"', ())

```

---

## Lateral joins

`lateral=True` lets the joined query read the row it is joined to. A lateral join may leave out `on=`, which reads `ON TRUE`:

```python
>>> last = Post.select(Post.id).where(Post.user_id == User.id).order_by(Post.id.desc()).limit(1).aliased("last")
>>> User.select(User.id, last.id).left_join(last, lateral=True).build()
('SELECT "user"."id","last"."id" FROM "public"."user" LEFT JOIN LATERAL (SELECT "post"."id" FROM "public"."post" WHERE "user"."id"="post"."user_id" ORDER BY "post"."id" DESC LIMIT 1) "last" ON TRUE', ())

```

## Set-returning sources

A function that returns rows is named with `.aliased()` and then selected from or joined to like a table. On a jsonb expression: `.elements()` and `.elements_text()` (column `value`), `.each()` (`key`, `value`) and `.path_query(path)` (`value`):

```python
>>> tag = Doc.data["tags"].elements_text().aliased("tag")
>>> Doc.select(Doc.id, tag.value).cross_join(tag).build()
('SELECT "doc"."id","tag"."value" FROM "public"."doc" CROSS JOIN JSONB_ARRAY_ELEMENTS_TEXT("doc"."data"->$1) "tag"("value")', ('tags',))

```

`Unnest(Struct, rows)` turns a list of structs into a relation, one typed array parameter per field, so a whole batch is one statement -- and an empty list still knows its column types:

```python
>>> import msgspec
>>> from d2 import Unnest
>>> class Pair(msgspec.Struct):
...     id: int
...     name: str
>>> t = Unnest(Pair, [Pair(1, "a"), Pair(2, "b")]).aliased("t")
>>> User.update(name=t.name).from_(t).where(User.id == t.id).build()
('UPDATE "public"."user" SET "name"="t"."name" FROM UNNEST(CAST($1 AS BIGINT[]),CAST($2 AS TEXT[])) "t"("id","name") WHERE "user"."id"="t"."id"', ([1, 2], ['a', 'b']))

```

## DISTINCT ON, NULLS and row locks

```python
>>> Post.select(Post.user_id, Post.id).distinct_on(Post.user_id).order_by(Post.user_id, Post.id.desc().nulls_last()).build()
('SELECT DISTINCT ON ("post"."user_id") "post"."user_id","post"."id" FROM "public"."post" ORDER BY "post"."user_id" ASC,"post"."id" DESC NULLS LAST', ())
>>> User.select(User.id).order_by(User.id).limit(1).for_update(skip_locked=True).build()
('SELECT "user"."id" FROM "public"."user" ORDER BY "user"."id" ASC LIMIT 1 FOR UPDATE SKIP LOCKED', ())

```

## Scalar subqueries

Use `.as_scalar()` to turn a query into a scalar subquery that can appear in a filter:

```python
>>> max_id_q = User.select(User.id.max()).as_scalar()
>>> Post.select(Post.id).where(Post.user_id == max_id_q).build()
('SELECT "post"."id" FROM "public"."post" WHERE "post"."user_id"=(SELECT MAX("user"."id") FROM "public"."user")', ())

```

Scalar subqueries support all comparison operators (`==`, `!=`, `<`, `<=`, `>`, `>=`).

---

## Window functions

`.over(partition_by=…, order_by=…)` turns an aggregate into a window function; `Rows.number()` is `ROW_NUMBER()`. Each takes one expression or a tuple, and `order_by` takes `.desc()` and `.nulls_last()` as ORDER BY does:

```python
>>> row_num = Rows.number().over(partition_by=EmpSalary.depname, order_by=EmpSalary.empno.desc()).aliased("row_num")
>>> EmpSalary.select(EmpSalary.empno, row_num).build()
('SELECT "empsalary"."empno",ROW_NUMBER() OVER (PARTITION BY "empsalary"."depname" ORDER BY "empsalary"."empno" DESC) "row_num" FROM "public"."empsalary"', ())

```

```python
>>> total = EmpSalary.salary.sum().over(partition_by=EmpSalary.depname).aliased("total")
>>> EmpSalary.select(EmpSalary.depname, total).build()
('SELECT "empsalary"."depname",SUM("empsalary"."salary") OVER (PARTITION BY "empsalary"."depname") "total" FROM "public"."empsalary"', ())

```

A window is an expression like any other: `Rows.number().over(order_by=EmpSalary.empno) + 10` is typed `int`.

---

## Vector distance

`.cosine_distance(other)` is pgvector's `<=>` between a [vector column](schema.md#vector-columns) and a `Vector`, or another vector column. The nearest come first:

```python
>>> from d2 import Vector
>>> class Passage(Table):
...     id:        PrimaryKey[int] = field(default=db.serial())
...     embedding: Field[Vector]   = field(dimensions=2)
>>> near = Passage.embedding.cosine_distance(Vector([1, 0]))
>>> Passage.select(Passage.id).order_by(near).limit(10).build()
('SELECT "passage"."id" FROM "public"."passage" ORDER BY ("passage"."embedding"<=>CAST($1 AS VECTOR)) ASC LIMIT 10', ('[1,0]',))

```

---

## aliased() on queries

`.aliased()` serves two purposes depending on context:

### Real table alias (no query state)

When called on a bare entity with no SELECT/WHERE/etc., it creates a SQL alias for the table — useful for self-joins:

```python
>>> Author = User.aliased("author")
>>> Post.select(Post.title, Author.name).join(Author, on=Post.user_id == Author.id).build()
('SELECT "post"."title","author"."name" FROM "public"."post" JOIN "public"."user" "author" ON "author"."id"="post"."user_id"', ())

```

### Subquery alias (has query state)

When called on a query chain (`.select(...)` already called), it wraps the query as an inline subquery:

```python
>>> sub = User.select(User.id, User.name).where(User.id > 0).aliased("u")
>>> Post.select(Post.id, sub.id).join(sub, on=Post.user_id == sub.id).build()
('SELECT "post"."id","u"."id" FROM "public"."post" JOIN (SELECT "user"."id","user"."name" FROM "public"."user" WHERE "user"."id">$1) "u" ON "post"."user_id"="u"."id"', (0,))

```

Selected from, it is the `FROM` of the outer query. Correlated and made a value, it turns a row's related rows into one JSON array:

```python
>>> p = Post.select(Post.id, Post.title).where(Post.user_id == User.id).aliased("p")
>>> User.select(User.id, p.select(p.to_json().json_agg()).as_scalar().coalesce(Json.array()).aliased("posts")).build()
('SELECT "user"."id",COALESCE((SELECT JSON_AGG(TO_JSON("p")) FROM (SELECT "post"."id","post"."title" FROM "public"."post" WHERE "user"."id"="post"."user_id") "p"),JSON_BUILD_ARRAY()) "posts" FROM "public"."user"', ())

```

---

## Arithmetic

Fields support `+`, `-`, `*`, `/` with literals or other fields:

```python
>>> Post.select((Post.id + Post.user_id).aliased("combined")).build()
('SELECT "post"."id"+"post"."user_id" "combined" FROM "public"."post"', ())

>>> Post.select((Post.id * 2).aliased("doubled")).build()
('SELECT "post"."id"*$1 "doubled" FROM "public"."post"', (2,))

```
