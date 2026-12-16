# DB Helper

Thin connection helpers for MySQL, PostgreSQL, and MongoDB. Not an ORM or repository layer.

## Local services

```shell
docker compose -f devenv/ci.yaml up -d --wait
```

| Engine | Default URL / settings |
|--------|------------------------|
| MySQL | `mysql+pymysql://root:example@localhost:3306/...` |
| PostgreSQL | `postgresql+psycopg://postgres:example@localhost:5432/...` |
| MongoDB | `mongodb://test:test@localhost:27017/test` |

Exact credentials live in `devenv/ci.yaml` and the helper tests under `tests/helper/`.

## MySQL

```python
from pypepper.helper.db import mysql

cfg = mysql.Config(
    host="localhost",
    port=3306,
    username="root",
    password="example",
    db="mock_pypepper",
)
conn = mysql.connect(cfg)
assert mysql.ping(conn)
mysql.close(conn)  # or mysql.dispose() to dispose pooled engines
```

## PostgreSQL

```python
from pypepper.helper.db import postgres

cfg = postgres.Config(
    host="localhost",
    port=5432,
    username="postgres",
    password="example",
    db="mock_pypepper",
)
conn = postgres.connect(cfg)
assert postgres.ping(conn)
postgres.close(conn)  # or postgres.dispose() to dispose pooled engines
```

## MongoDB

```python
from pypepper.helper.db import mongodb

cfg = mongodb.Config(
    host="localhost",
    port=27017,
    username="test",
    password="test",
    db="test",
    auth_source="test",
)
mongodb.connect(cfg)
assert mongodb.ping()  # probes the configured MongoDB alias via admin ping
mongodb.close()  # disconnects only PyPepper's configured alias ("default")
```

Without `uri`, `connect` requires `username`, `password`, `host`, and `db` (same
rule as the SQL/Mongo job stores) and raises `ValueError` if they are missing.
`mysql.ping(conn)` and `postgres.ping(conn)` execute a `SELECT 1` health check, close
the result cursor cleanly, and return `False` when closed or disconnected. Repeated
`mysql.connect(cfg)` / `postgres.connect(cfg)` calls reuse a pooled `Engine` keyed by
URI (`pool_pre_ping=True`) instead of leaking engines; call `close(conn)` to close a
connection or `dispose()` to dispose cached pools explicitly. `mongodb.connect(cfg)`
forwards `cfg.uuid_representation` (and optional `cfg.alias`, defaulting to
`"default"`) to `mongoengine`, `mongodb.ping(alias=...)` probes server health and
returns `False` on connection or PyMongo errors (invalid `alias` still raises
`ValueError`), and `mongodb.close(alias=...)` disconnects only that target alias
without affecting `MongoJobStore` connections. Explicit `uri` values are validated
for control characters, whitespace, and matching scheme (`postgresql` / `mysql` +
driver suffixes, `mongodb` / `mongodb+srv`). When connecting via
discrete fields against a user created in `db` (such as `devenv`'s `"test"` user),
pass `auth_source="test"` because `Config.auth_source` defaults to `"admin"`
(or pass `uri="mongodb://test:test@localhost:27017/test"`).

!!! tip
    Prefer environment-specific secrets outside the repo. The devenv passwords are for local/CI only.

Scheduler job persistence builds on these connectors via
[`configure_job_store`](scheduler.md#persistence) (`postgres` / `mysql` / `mongodb`).

See also: [API Reference / DB Helper](../reference/helper.md).
