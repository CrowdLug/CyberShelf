import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 6
INDEX_FILE = "search_index.sql"
LEGACY_ITEM_COLUMNS = (
    ("creator", "TEXT NOT NULL DEFAULT ''"),
    ("release_year", "TEXT NOT NULL DEFAULT ''"),
    ("tags", "TEXT NOT NULL DEFAULT ''"),
    ("cover_url", "TEXT NOT NULL DEFAULT ''"),
    ("source_url", "TEXT NOT NULL DEFAULT ''"),
    ("is_public", "INTEGER NOT NULL DEFAULT 0 CHECK(is_public IN (0,1))"),
)
LEGACY_REVISION_COLUMNS = LEGACY_ITEM_COLUMNS[:5]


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
    base_ddl = (source / "schema.sql").read_text(encoding="utf-8")
    indexes = (source / "indexes.sql").read_text(encoding="utf-8")
    index_ddl = (source / INDEX_FILE).read_text(encoding="utf-8")
    with contextmanager_connection(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        with transaction(db):
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ValueError(f"数据库版本 {version} 超过当前支持的版本 {SCHEMA_VERSION}")
            had_index = _has_table(db, "item_fts")
            if not had_index:
                # SQLite validates every trigger during ALTER TABLE, including those
                # that still reference a lost derived index. Recreate them with it.
                for trigger in ("items_fts_ai", "items_fts_au", "items_fts_ad"):
                    db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            legacy_tables = []
            if version < 3:
                # Keep the parent and its attachments together until both copies succeed.
                for table in ("submissions", "submission_files"):
                    if _has_table(db, table):
                        db.execute(f"ALTER TABLE {table} RENAME TO {table}_before_v3")
                        legacy_tables.append(table)
                db.execute("DROP INDEX IF EXISTS idx_submissions_author")
                db.execute("DROP INDEX IF EXISTS idx_submissions_queue")

            # executescript commits an open transaction. Execute complete DDL statements
            # individually so copying old data and advancing the version are atomic.
            migrate_links = version < 6 and _has_table(db, "links")
            if version < 6:
                db.execute("DROP VIEW IF EXISTS v_anomaly")
            if migrate_links:
                db.execute("ALTER TABLE links RENAME TO links_before_v6")
            _run_ddl(db, base_ddl)
            if migrate_links:
                _copy_shared_columns(db, "links", "links_before_v6")
                db.execute("DROP TABLE links_before_v6")
            if version < 1:
                had_visibility = "is_public" in _columns(db, "items")
                _add_columns(db, "items", LEGACY_ITEM_COLUMNS)
                _add_columns(db, "item_revisions", LEGACY_REVISION_COLUMNS)
                if not had_visibility:
                    db.execute("UPDATE items SET is_public=1 WHERE owner_id IN (SELECT id FROM users WHERE is_admin=1)")
            if version < 2 and _collection_items_legacy(db):
                _rebuild_collection_items(db)
            if version < 3 and legacy_tables:
                for table in legacy_tables:
                    _copy_shared_columns(db, table, f"{table}_before_v3")
                for table in reversed(legacy_tables):
                    db.execute(f"DROP TABLE {table}_before_v3")

            if version < 6:
                db.execute("""INSERT INTO submission_reviews
                    (submission_id,round,decision,reviewer_id,note,reviewed_at)
                    SELECT id,round,status,reviewer_id,note,updated_at FROM submissions
                    WHERE status IN ('approved','returned') AND reviewer_id IS NOT NULL
                    ON CONFLICT(submission_id,round) DO NOTHING""")
            # v4: the search index payload moves into items.search_tokens and item_fts
            # becomes an external-content table, so the body text is stored once.
            _add_columns(db, "items", (("search_tokens", "TEXT NOT NULL DEFAULT ''"),))
            _run_ddl(db, indexes)
            stale_index = had_index and not _fts_is_external(db)
            if stale_index:
                db.execute("DROP TABLE item_fts")
            _run_ddl(db, index_ddl)
            if version < 5 or not had_index or stale_index:
                # Build the index from the content table first: the 'delete' commands the
                # triggers emit are only valid for rows the index already contains.
                db.execute("INSERT INTO item_fts(item_fts) VALUES('rebuild')")
                _backfill_tokens(db)
                db.execute("INSERT INTO item_fts(item_fts,rank) VALUES('integrity-check',1)")
            if version < SCHEMA_VERSION:
                broken = db.execute("PRAGMA foreign_key_check").fetchone()
                if broken:
                    raise sqlite3.IntegrityError(f"数据库迁移遇到外键断链：{broken[0]} 行 {broken[1]}")
            db.execute("ANALYZE")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _run_ddl(db, text):
    statement = ""
    for line in text.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("Incomplete schema DDL")


def _has_table(db, name):
    row = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _columns(db, table):
    return [row[1] for row in db.execute(f"PRAGMA table_info({table})")]


def _add_columns(db, table, columns):
    existing = set(_columns(db, table))
    for name, ddl in columns:
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _fts_is_external(db):
    row = db.execute("SELECT sql FROM sqlite_schema WHERE name='item_fts'").fetchone()
    return bool(row and row[0] and "content=" in row[0].replace(" ", ""))


def _collection_items_legacy(db):
    return any(
        row[2] == "items" and row[3] == "owner_id"
        for row in db.execute("PRAGMA foreign_key_list(collection_items)")
    )


def _rebuild_collection_items(db):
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


def _copy_shared_columns(db, table, source):
    old = set(_columns(db, source))
    shared = [name for name in _columns(db, table) if name in old]
    columns = ",".join(shared)
    db.execute(f"INSERT INTO {table}({columns}) SELECT {columns} FROM {source}")


def _backfill_tokens(db):
    from backend.items import item_tokens

    rows = db.execute(
        "SELECT id,title,description,item_type,creator,release_year,tags,deleted_at,search_tokens FROM items"
    ).fetchall()
    for row in rows:
        tokens = item_tokens(row)
        if tokens != row["search_tokens"]:
            db.execute("UPDATE items SET search_tokens=? WHERE id=?", (tokens, row["id"]))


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
