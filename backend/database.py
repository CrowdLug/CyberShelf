import sqlite3
from contextlib import contextmanager
from pathlib import Path


def connect(path):
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=5000")
    return db


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).with_name("db")
    with contextmanager_connection(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        ddl = "\n".join((source / name).read_text(encoding="utf-8") for name in ("schema.sql", "indexes.sql"))
        db.executescript("BEGIN IMMEDIATE;\n" + ddl + "\nCOMMIT;")
        with transaction(db):
            if db.execute("PRAGMA user_version").fetchone()[0] < 1:
                for table in ("items", "item_revisions"):
                    for name in ("creator", "release_year", "tags", "cover_url", "source_url"):
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE items ADD COLUMN is_public INTEGER NOT NULL DEFAULT 0 CHECK(is_public IN (0,1))")
                db.execute("UPDATE items SET is_public=1 WHERE owner_id IN (SELECT id FROM users WHERE is_admin=1)")
                db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                # A reader owns the group. The work can belong to any catalog editor.
                db.execute("""CREATE TABLE collection_items_v2 (
                    owner_id INTEGER NOT NULL,
                    collection_id INTEGER NOT NULL,
                    item_id INTEGER NOT NULL REFERENCES items(id),
                    added_at INTEGER NOT NULL DEFAULT (unixepoch()),
                    PRIMARY KEY(collection_id, item_id),
                    FOREIGN KEY(owner_id, collection_id) REFERENCES collections(owner_id, id) ON DELETE CASCADE
                )""")
                db.execute("""INSERT INTO collection_items_v2(owner_id,collection_id,item_id,added_at)
                              SELECT owner_id,collection_id,item_id,added_at FROM collection_items""")
                db.execute("DROP TABLE collection_items")
                db.execute("ALTER TABLE collection_items_v2 RENAME TO collection_items")
                db.execute("PRAGMA user_version=2")


@contextmanager
def contextmanager_connection(path):
    db = connect(path)
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise
