"""Route persisted GitHub deliveries into deduplicated, commit-pinned review targets."""
import argparse
import logging
import sqlite3
import time
from contextlib import closing

from dotenv import load_dotenv

from . import PROJECT_ROOT
from .gateway import database_path, initialize, process_next


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Drain queued deliveries and exit.")
    args = parser.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    path = database_path()
    while True:
        try:
            initialize(path)
            with closing(sqlite3.connect(path, timeout=3)) as db:
                while True:
                    if process_next(db):
                        continue
                    if args.once:
                        return
                    time.sleep(1)
        except (OSError, sqlite3.OperationalError):
            if args.once:
                raise
            logging.exception("Review queue unavailable. Retrying in five seconds.")
            time.sleep(5)


if __name__ == "__main__":
    main()
