"""Copy every row from one database to another (for example SQLite to PostgreSQL), then prove
the copy: row counts, primary keys and a digest of every row's content match table by table,
and id sequences continue after the highest copied id.

    python -m app.dbcopy SOURCE_URL TARGET_URL [--report FILE]

The target must already be migrated to the same Alembic revision (`alembic upgrade head`) and
must hold no rows: the tool refuses anything else and never deletes or overwrites data. The
source is only read. Use it for rehearsals against disposable databases and, later, for the
real move once a hosting decision is made.
"""

import hashlib
import json
import sys
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.core.db import Base

BATCH = 2000


def _revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        if "alembic_version" not in inspect(engine).get_table_names():
            return None
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def _tables(source: Engine, target: Engine) -> list:
    """Model tables present in both databases, in dependency order. A table the target has and
    the source lacks (an optional feature) stays empty; one only the source has is refused."""
    have_source = set(inspect(source).get_table_names())
    have_target = set(inspect(target).get_table_names())
    missing = sorted(
        t.name for t in Base.metadata.sorted_tables if t.name in have_source - have_target
    )
    if missing:
        raise SystemExit(f"Target lacks tables the source has: {', '.join(missing)}")
    return [t for t in Base.metadata.sorted_tables if t.name in have_source & have_target]


def copy(source: Engine, target: Engine) -> dict[str, int]:
    if _revision(source) != _revision(target):
        raise SystemExit("Source and target are not at the same Alembic revision")
    tables = _tables(source, target)
    with target.connect() as conn:
        occupied = [
            t.name for t in tables if conn.execute(select(func.count()).select_from(t)).scalar()
        ]
    if occupied:
        raise SystemExit(f"Target is not empty ({', '.join(occupied[:5])}...): refusing to copy")
    counts: dict[str, int] = {}
    with source.connect() as src, target.begin() as dst:
        for table in tables:
            result = src.execute(select(table))
            total = 0
            while rows := result.mappings().fetchmany(BATCH):
                dst.execute(table.insert(), [dict(r) for r in rows])
                total += len(rows)
            counts[table.name] = total
        if target.dialect.name == "postgresql":
            # Sequences continue after the highest copied id, so the next insert never collides.
            for table in tables:
                pk = list(table.primary_key.columns)
                if (
                    len(pk) == 1
                    and pk[0].autoincrement in (True, "auto")
                    and pk[0].type.python_type is int
                ):
                    name, column = table.name, pk[0].name
                    sequence = f"pg_get_serial_sequence('\"{name}\"', '{column}')"
                    highest = f'COALESCE((SELECT MAX("{column}") FROM "{name}"), 0) + 1'
                    dst.execute(text(f"SELECT setval({sequence}, {highest}, false)"))
    return counts


def _norm(value):
    """One canonical form per value, so the same data compares equal across engines."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    if isinstance(value, bytes):
        return value.hex()
    return value


def table_digest(conn, table) -> tuple[int, str]:
    """Row count and a SHA-256 over every row's columns, ordered by primary key."""
    pk = list(table.primary_key.columns)
    columns = list(table.columns)
    digest, count = hashlib.sha256(), 0
    for row in conn.execute(select(*columns).order_by(*pk)):
        digest.update(json.dumps([_norm(v) for v in row], default=str).encode())
        count += 1
    return count, digest.hexdigest()


def compare(source: Engine, target: Engine) -> list[str]:
    """Differences in row counts, primary keys or row content per table (empty if identical)."""
    problems = []
    with source.connect() as a, target.connect() as b:
        for table in _tables(source, target):
            pk = list(table.primary_key.columns)
            left = set(a.execute(select(*pk)).all())
            right = set(b.execute(select(*pk)).all())
            if left != right:
                problems.append(
                    f"{table.name}: {len(left)} rows vs {len(right)}, "
                    f"{len(left - right)} missing, {len(right - left)} extra"
                )
                continue
            if table_digest(a, table) != table_digest(b, table):
                problems.append(f"{table.name}: row content differs")
    return problems


def report(source: Engine, target: Engine) -> dict:
    """A machine-checkable comparison: per table, count and content digest on both sides."""
    tables = {}
    with source.connect() as a, target.connect() as b:
        for table in _tables(source, target):
            (ca, da), (cb, db) = table_digest(a, table), table_digest(b, table)
            tables[table.name] = {
                "source_rows": ca, "target_rows": cb, "match": (ca, da) == (cb, db),
                "source_sha256": da, "target_sha256": db,
            }  # fmt: skip
    return {
        "source_revision": _revision(source),
        "target_revision": _revision(target),
        "tables": tables,
        "all_match": all(t["match"] for t in tables.values()),
    }


def main() -> int:
    args = sys.argv[1:]
    out = None
    if "--report" in args:
        i = args.index("--report")
        out = args[i + 1]
        args = args[:i] + args[i + 2 :]
    if len(args) != 2:
        print(__doc__)
        return 2
    source = create_engine(args[0], poolclass=NullPool)
    target = create_engine(args[1], poolclass=NullPool)
    counts = copy(source, target)
    problems = compare(source, target)
    print(f"Copied {sum(counts.values())} rows in {len(counts)} tables")
    for p in problems:
        print("  MISMATCH", p)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(report(source, target), f, indent=2)
        print(f"Comparison report: {out}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
