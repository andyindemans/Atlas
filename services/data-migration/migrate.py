"""Copy the data the Atlas services kept in SQLite into PostgreSQL.

Until the move to PostgreSQL, the calendar, tasks, overview and planner
services each kept their data in a SQLite file under Storage/. This copies
every table of every service into that service's own PostgreSQL database.
Both sides are described by the service's own models (copied into this image
from services/<name>/app), so values are read back exactly as the service
wrote them and land in the schema the service expects.

    python migrate.py [--dry-run] [--overwrite] [service ...]

Each service is copied in one transaction, so it lands completely or not at
all. A service whose PostgreSQL tables already hold rows is left alone unless
--overwrite is given, which replaces those rows. --dry-run does the whole copy
and then rolls it back. The SQLite files are only read, from a scratch copy.

SQLite never enforced the foreign keys PostgreSQL does, so references to rows
that no longer exist are repaired on the way: a nullable one is cleared, and a
row that cannot exist without its parent is dropped. Both are reported.
"""
from __future__ import annotations

import argparse
import importlib
import logging
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

from sqlalchemy import Table, create_engine, func, insert, inspect, select
from sqlalchemy.engine import Connection

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("data-migration")

LEGACY_ROOT = Path(os.environ.get("LEGACY_ROOT", "/legacy"))
_BATCH = 500

# Service -> (module with its models and engine, file name of its SQLite db).
SERVICES: dict[str, tuple[str, str]] = {
    "calendar": ("calendar_app.database", "calendar.db"),
    "tasks": ("tasks_app.database", "tasks.db"),
    "overview": ("overview_app.database", "overview.db"),
    "planner": ("planner_app.database", "planner.db"),
}


class Skipped(Exception):
    """The service was left alone; the message says why."""


def _snapshot(path: Path, into: Path) -> Path:
    """Copy a SQLite file, and any journal beside it, somewhere writable.

    The original is mounted read-only, and SQLite has to write to replay a
    journal or WAL file left behind by a service that did not stop cleanly.
    """
    target = into / path.name
    for suffix in ("", "-wal", "-journal"):
        src = path.with_name(path.name + suffix)
        if src.is_file():
            shutil.copyfile(src, target.with_name(target.name + suffix))
    return target


def _copy_tables(src: Connection, dst: Connection, tables: list[Table]) -> list[str]:
    """Copy ``tables``, parents first, and return a report line per table."""
    src_tables = set(inspect(src).get_table_names())
    # Every (table, column) some foreign key points at, with the values of it
    # written so far: what a reference has to match to be kept.
    kept: dict[tuple[str, str], set] = {
        (fk.column.table.name, fk.column.name): set() for t in tables for fk in t.foreign_keys
    }
    lines: list[str] = []

    for table in tables:
        if table.name not in src_tables:
            lines.append(f"  {table.name:<16} not in the SQLite file, left empty")
            continue
        src_columns = {c["name"] for c in inspect(src).get_columns(table.name)}
        columns = [c for c in table.columns if c.name in src_columns]
        missing = [c.name for c in table.columns if c.name not in src_columns]
        pk = [c.name for c in table.primary_key.columns]
        fks = [(fk.parent.name, fk.column.table.name, fk.column.name, fk.parent.nullable) for fk in table.foreign_keys]
        referenced = [key for key in kept if key[0] == table.name]

        notes: Counter[str] = Counter()
        read = written = 0
        batch: list[dict] = []
        for row in src.execute(select(*columns)).mappings():
            read += 1
            values = dict(row)
            if any(values.get(k) is None for k in pk):
                notes["dropped {n} without a primary key"] += 1
                continue
            dangling = [
                (col, parent, nullable) for col, parent, parent_col, nullable in fks
                if values.get(col) is not None and values[col] not in kept[(parent, parent_col)]
            ]
            orphan = next(((col, parent) for col, parent, nullable in dangling if not nullable), None)
            if orphan:
                notes[f"dropped {{n}} whose {orphan[0]} matches no {orphan[1]} row"] += 1
                continue
            for col, parent, _ in dangling:
                values[col] = None
                notes[f"cleared {{n}} {col} that matched no {parent} row"] += 1
            for key, value in values.items():
                if isinstance(value, str) and "\x00" in value:
                    values[key] = value.replace("\x00", "")  # PostgreSQL text cannot hold NUL
                    notes["removed NUL characters from {n} value(s)"] += 1
            for key in referenced:
                kept[key].add(values.get(key[1]))
            batch.append(values)
            if len(batch) >= _BATCH:
                dst.execute(insert(table), batch)
                written += len(batch)
                batch.clear()
        if batch:
            dst.execute(insert(table), batch)
            written += len(batch)

        held = dst.scalar(select(func.count()).select_from(table))
        if held != written:
            raise RuntimeError(f"{table.name}: wrote {written} rows but PostgreSQL now holds {held}")

        remarks = [template.format(n=n) for template, n in notes.items()]
        if missing:
            remarks.append(f"not in the SQLite file, so left at their defaults: {', '.join(missing)}")
        line = f"  {table.name:<16} {written:>6} of {read} rows"
        lines.append(line + (f" -- {'; '.join(remarks)}" if remarks else ""))
    return lines


def migrate(service: str, *, overwrite: bool, dry_run: bool) -> list[str]:
    """Copy one service's SQLite file into its PostgreSQL database."""
    module_name, file_name = SERVICES[service]
    source = LEGACY_ROOT / service / file_name
    if not source.is_file():
        raise Skipped(f"there is no {source}")

    models = importlib.import_module(module_name)
    tables = models.Base.metadata.sorted_tables
    # What the service does when it starts: wait for PostgreSQL, then create
    # the tables. They are owned by the service's role, as this connects as it.
    models.init_db()

    with tempfile.TemporaryDirectory() as scratch:
        src_engine = create_engine(f"sqlite:///{_snapshot(source, Path(scratch))}")
        try:
            with src_engine.connect() as src, models.engine.connect() as dst, dst.begin() as tx:
                held = {t.name: n for t in tables if (n := dst.scalar(select(func.count()).select_from(t)))}
                if held and not overwrite:
                    counts = ", ".join(f"{name}: {n} row{'s' if n != 1 else ''}" for name, n in held.items())
                    raise Skipped(f"PostgreSQL already holds data ({counts}); rerun with --overwrite to replace it")
                for table in reversed(tables):
                    dst.execute(table.delete())
                lines = _copy_tables(src, dst, tables)
                if dry_run:
                    tx.rollback()
        finally:
            src_engine.dispose()
    return [f"  from {source}", *lines]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy the Atlas services' SQLite data into PostgreSQL.")
    parser.add_argument("services", nargs="*", metavar="service",
                        help=f"only migrate these ({', '.join(SERVICES)}); all of them by default")
    parser.add_argument("--overwrite", action="store_true", help="replace data that is already in PostgreSQL")
    parser.add_argument("--dry-run", action="store_true", help="do the whole copy, then roll it back")
    args = parser.parse_args(argv)
    unknown = [s for s in args.services if s not in SERVICES]
    if unknown:
        parser.error(f"unknown service {', '.join(unknown)}; choose from {', '.join(SERVICES)}")

    done: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    for service in args.services or SERVICES:
        log.info("== %s", service)
        try:
            for line in migrate(service, overwrite=args.overwrite, dry_run=args.dry_run):
                log.info(line)
            done.append(service)
        except Skipped as why:
            log.info("  skipped: %s", why)
            skipped.append(service)
        except Exception:
            log.exception("  FAILED, no rows were written for %s:", service)
            failed.append(service)

    log.info("")
    if done:
        log.info("%s: %s", "Checked, then rolled back" if args.dry_run else "Migrated", ", ".join(done))
    if skipped:
        log.info("Skipped: %s", ", ".join(skipped))
    if failed:
        log.info("Failed: %s", ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
