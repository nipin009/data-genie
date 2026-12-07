"""Delete chat history and request logs older than the retention period.

    python -m scripts.purge_old_records            # uses DATA_RETENTION_DAYS
    python -m scripts.purge_old_records --days 30

Schedule it daily (cron, Kubernetes CronJob). It uses APP_DATABASE_URL.
"""
import argparse

from app.config import get_settings
from app.conversation_store import purge_older_than


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=None)
    args = parser.parse_args()
    days = args.days if args.days is not None else get_settings().DATA_RETENTION_DAYS
    if not days:
        raise SystemExit("No retention period: set DATA_RETENTION_DAYS or pass --days.")
    counts = purge_older_than(days)
    print("deleted " + ", ".join(f"{n} {k}" for k, n in counts.items()) + f" older than {days} days")


if __name__ == "__main__":
    main()
