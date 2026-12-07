"""Apply pending migrations to Data Genie's own tables (datagenie_*).

    python -m scripts.migrate              # uses MIGRATION_DATABASE_URL, else APP_DATABASE_URL
    python -m scripts.migrate --status     # show current and latest version
    python -m scripts.migrate --database-url postgresql+psycopg2://owner@host/db

Run it with a role that may create tables (the table owner), before starting a
new API version. The API's own app role needs no DDL rights.
"""
import argparse
import os
import sys

from sqlalchemy import create_engine

from app import migrations


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database-url", default=os.getenv("MIGRATION_DATABASE_URL") or None)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--grant-to", default="datagenie_app", help="role that gets DML on the tables ('' = none)")
    args = parser.parse_args()
    if args.database_url:
        engine = create_engine(args.database_url)
    else:
        from app.db import get_app_engine
        engine = get_app_engine()
    current = migrations.current_version(engine)
    if args.status:
        print(f"database version {current}, latest {migrations.LATEST}")
        for m in migrations.pending(engine):
            print(f"  pending {m.version}: {m.name}")
        sys.exit(0 if current >= migrations.LATEST else 1)
    applied = migrations.migrate(engine, grant_to=args.grant_to)
    print(f"applied {applied}" if applied else f"already at version {current}")


if __name__ == "__main__":
    main()
