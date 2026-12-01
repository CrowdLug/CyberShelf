import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from backend.config import settings


def copy_database(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as origin:
            with closing(sqlite3.connect(target)) as destination:
                origin.backup(destination)
                if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup integrity check failed")
                if destination.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Backup contains broken foreign keys")
                destination.execute("PRAGMA journal_mode=DELETE")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


def main():
    parser = argparse.ArgumentParser(description="Copy a consistent SQLite snapshot to a new file.")
    parser.add_argument("target", type=Path)
    parser.add_argument("--source", type=Path, default=settings()["DB_PATH"])
    args = parser.parse_args()
    print(copy_database(args.source, args.target))


if __name__ == "__main__":
    main()
