"""Read-only SQLite -> EMPTY PostgreSQL copy. Dry-run unless --apply is given."""
import argparse
import os
from pathlib import Path
import sqlite3

from sqlalchemy import create_engine, func, inspect, select, text
from database.config import database_url, engine_options
from database.db import Base
import models  # noqa: F401

SKIP = {'account_sessions', 'login_attempts'}


def read_source(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError('Source must be an existing SQLite file.')
    return create_engine('sqlite://', creator=lambda: sqlite3.connect(path.as_uri() + '?mode=ro', uri=True))


def copy_history(source, target, *, apply=False):
    tables = [t for t in Base.metadata.sorted_tables if t.name not in SKIP]
    # Typed selects convert SQLite JSON, datetime and Boolean values for Postgres.
    # Validate ALL source rows before creating or changing destination tables.
    with source.connect() as src:
        rows = {t.name: [dict(r) for r in src.execute(select(t)).mappings()] for t in tables}
    existing = set(inspect(target).get_table_names())
    with target.connect() as dst:
        if any(dst.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables if t.name in existing):
            raise ValueError('Destination already contains app data. Nothing was copied; use a new empty database.')
    counts = {name: len(values) for name, values in rows.items()}
    if not apply:
        return counts
    Base.metadata.create_all(target)
    with target.begin() as dst:
        # Prevent two copies from racing; require app traffic to remain stopped.
        if target.dialect.name == 'postgresql':
            dst.execute(text('SELECT pg_advisory_xact_lock(59402218)'))
        if any(dst.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables):
            raise ValueError('Destination is no longer empty. Nothing was copied.')
        for table in tables:
            values = rows[table.name]
            for row in values:
                if table.name == 'sessions' and row['state'] == 'ANALYZING':
                    row['state'] = 'READY'
                    row['state_updated_at'] = None
                if table.name == 'revision_journal':
                    row['generation_token'] = None
                    row['generation_started_at'] = None
            for offset in range(0, len(values), 200):
                dst.execute(table.insert(), values[offset:offset + 200])
            if dst.scalar(select(func.count()).select_from(table)) != len(values):
                raise ValueError('Row-count verification failed.')
        if target.dialect.name == 'postgresql':
            # Explicit imported IDs do not advance SERIAL sequences automatically.
            for table in tables:
                if len(table.primary_key.columns) == 1 and 'id' in table.primary_key.columns:
                    sequence = dst.scalar(text('SELECT pg_get_serial_sequence(:table_name, :column_name)'),
                                          {'table_name': table.name, 'column_name': 'id'})
                    if sequence:
                        maximum = dst.scalar(select(func.max(table.c.id)))
                        dst.execute(text('SELECT setval(CAST(:sequence AS regclass), :value, :used)'),
                                    {'sequence': sequence, 'value': maximum or 1, 'used': maximum is not None})
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, help='Existing upgraded SQLite database; read only.')
    parser.add_argument('--apply', action='store_true', help='Copy after a successful dry-run; never overwrite destination data.')
    args = parser.parse_args()
    source = target = None
    try:
        url = database_url(os.getenv('NEON_DATABASE_URL'), production=True)
        source = read_source(args.source)
        target = create_engine(url, **engine_options(url))
        counts = copy_history(source, target, apply=args.apply)
        for name, count in counts.items():
            print(f'{name}: {count} rows')
        print('Copy committed. Sign in again; sessions were not transferred.' if args.apply else 'Dry-run only. Destination data was not changed. Use --apply to copy.')
        return 0
    except Exception:
        # Driver exceptions may contain connection credentials or source row values.
        print('Copy did not complete. Check the source schema, empty destination and TLS connection settings. Credentials and row contents are not printed.')
        return 1
    finally:
        if source is not None: source.dispose()
        if target is not None: target.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
