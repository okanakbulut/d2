"""Migrations CLI: `python -m d2.migrations {make,squash,check,apply,rollback}`."""


import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

import msgspec

from .codegen import make_migration
from .config import D2Config, load_config
from .discovery import existing_migration_files, models_for, next_number
from .draft import diff_states
from .lint import check_atomic_mismatch, check_run_sql_ddl
from .operations import CreateIndex, DropIndex, Operation, RunPython, RunSQL
from .pipeline import SchemaPipeline
from .replay import live_migrations, replay_migrations
from .state import SchemaState


def compute_pipeline(cfg: D2Config) -> SchemaPipeline:
    cfg.migrations_dir.mkdir(parents=True, exist_ok=True)
    files = existing_migration_files(cfg.migrations_dir)
    models = models_for(cfg)
    return SchemaPipeline.build(migration_files=files, models=models)


def cmd_make(*, cwd: Path, migrations_dir: str | None = None, models: str | None = None, label: str | None = None) -> int:
    cfg = load_config(cwd, migrations_dir_override=migrations_dir, models_override=models)
    pipeline = compute_pipeline(cfg)

    if not pipeline.has_changes:
        print("No changes detected.")
        return 0

    deps = [p.stem for p in existing_migration_files(cfg.migrations_dir)]
    number = next_number(cfg.migrations_dir)
    path = make_migration(
        migrations_dir=cfg.migrations_dir,
        number=number,
        forward=pipeline.forward,
        reverse=pipeline.reverse,
        dependencies=deps,
        label=label,
    )
    print(f"Wrote {path}")
    return 0


def _plain(op: Operation) -> Operation:
    """``op`` without CONCURRENTLY: a squash builds its indexes on empty tables, in its one transaction."""
    if isinstance(op, (CreateIndex, DropIndex)) and op.concurrent:
        return msgspec.structs.replace(op, concurrent=False)
    return op


def cmd_squash(*, cwd: Path, migrations_dir: str | None = None, models: str | None = None, label: str | None = None) -> int:
    """Write one migration building, from nothing, the schema the chain builds, replacing every migration of it.

    Data operations (RunSQL, RunPython) are not carried over: each is named, for the author to add to the
    squash what must survive.
    """
    cfg = load_config(cwd, migrations_dir_override=migrations_dir, models_override=models)
    files = existing_migration_files(cfg.migrations_dir)
    live = live_migrations(files)
    if not live:
        print("No migrations to squash.")
        return 1

    forward, reverse = diff_states(SchemaState(), replay_migrations(files))
    path = make_migration(
        migrations_dir=cfg.migrations_dir,
        number=next_number(cfg.migrations_dir),
        forward=[_plain(op) for op in forward],
        reverse=[_plain(op) for op in reverse],
        dependencies=[],
        label=label or "squash",
        replaces=[p.stem for p, _ in live],
    )
    print(f"Wrote {path}")
    for p, mig_cls in live:
        for op in mig_cls.operations:
            if isinstance(op, (RunSQL, RunPython)):
                print(f"{p}:1: {type(op).__name__} not carried over into {path.stem}")
    return 0


def cmd_check(*, cwd: Path, migrations_dir: str | None = None, models: str | None = None) -> int:
    try:
        cfg = load_config(cwd, migrations_dir_override=migrations_dir, models_override=models)
        atomic_warnings = check_atomic_mismatch(cfg)
        ddl_warnings = check_run_sql_ddl(cfg)
        pipeline = compute_pipeline(cfg)
    except Exception as exc:  # noqa: BLE001
        print(f"{cwd}:1: migration check failed: {exc}")
        return 2

    if atomic_warnings or ddl_warnings:
        for path, msg in atomic_warnings + ddl_warnings:
            print(f"{path}:1: {msg}")
        return 1

    if not pipeline.has_changes:
        return 0

    models_file = cwd / (cfg.models.replace(".", "/") + ".py")
    if not models_file.exists():
        models_file = cwd / cfg.models.replace(".", "/") / "__init__.py"
    print(f"{models_file}:1: schema drift detected")
    return 1


async def cmd_apply(*, cwd: Path, dsn: str, migrations_dir: str | None = None, models: str | None = None) -> int:
    import asyncpg  # local import to keep CLI startup light

    from d2.connection import AsyncpgDriver
    from .runner import MigrationRunner

    cfg = load_config(cwd, migrations_dir_override=migrations_dir, models_override=models)
    asyncpg_any: Any = asyncpg
    raw: Any = await asyncpg_any.connect(dsn)
    try:
        runner = MigrationRunner(conn=AsyncpgDriver(raw), migrations_dir=str(cfg.migrations_dir))
        applied = await runner.apply()
    finally:
        await raw.close()
    for name in applied:
        print(f"Applied {name}")
    if not applied:
        print("No pending migrations.")
    return 0


async def cmd_rollback(
    *,
    cwd: Path,
    dsn: str,
    name: str,
    force: bool = False,
    migrations_dir: str | None = None,
    models: str | None = None,
) -> int:
    import asyncpg  # local import to keep CLI startup light

    from d2.connection import AsyncpgDriver
    from .runner import MigrationRunner

    cfg = load_config(cwd, migrations_dir_override=migrations_dir, models_override=models)
    asyncpg_any: Any = asyncpg
    raw: Any = await asyncpg_any.connect(dsn)
    try:
        runner = MigrationRunner(conn=AsyncpgDriver(raw), migrations_dir=str(cfg.migrations_dir))
        await runner.rollback(name, force=force)
    finally:
        await raw.close()
    print(f"Rolled back {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="d2.migrations")
    parser.add_argument("--migrations-dir", default=None)
    parser.add_argument("--models", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("make")
    squash_p = sub.add_parser("squash")
    squash_p.add_argument("--label", default=None)
    sub.add_parser("check")
    apply_p = sub.add_parser("apply")
    apply_p.add_argument("--dsn", required=True)
    rollback_p = sub.add_parser("rollback")
    rollback_p.add_argument("name")
    rollback_p.add_argument("--dsn", required=True)
    rollback_p.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    cwd = Path.cwd()
    sys.path.insert(0, str(cwd))

    if args.cmd == "make":
        return cmd_make(cwd=cwd, migrations_dir=args.migrations_dir, models=args.models)
    if args.cmd == "squash":
        return cmd_squash(cwd=cwd, migrations_dir=args.migrations_dir, models=args.models, label=args.label)
    if args.cmd == "check":
        return cmd_check(cwd=cwd, migrations_dir=args.migrations_dir, models=args.models)
    if args.cmd == "apply":
        return asyncio.run(
            cmd_apply(cwd=cwd, dsn=args.dsn, migrations_dir=args.migrations_dir, models=args.models)
        )
    if args.cmd == "rollback":
        return asyncio.run(
            cmd_rollback(
                cwd=cwd,
                dsn=args.dsn,
                name=args.name,
                force=args.force,
                migrations_dir=args.migrations_dir,
                models=args.models,
            )
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
