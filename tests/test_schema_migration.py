"""数据库层回归网：结构指纹、v3 迁移、索引同步触发器与查询计划。"""

import re
import sqlite3

import pytest

from backend.database import connect, contextmanager_connection, initialize
from backend.graph import SCOPE_SQL
from backend.hot import RANKING
from backend.search import tokens_for
from scripts.check_database import schema_diff, structure, verify

TRIGGERS = {
    "links_public_ai", "links_public_au",
    "items_fts_ai", "items_fts_ad", "items_fts_au", "items_timestamps_ai", "items_timestamps_au",
}
VIEWS = {"v_item_public", "v_anomaly"}
ITEMS = (
    (1, 1, "银河帝国", "科幻小说", "book", 5),
    (2, 1, "深海纪录片", "海洋纪录片", "movie", 9),
    (3, 1, "星际穿越", "科幻电影", "movie", 3),
)


def seed(db):
    db.execute("INSERT INTO users(id,username,password_hash,is_admin) VALUES (1,'alice','x',1),(2,'bobby','y',0)")
    db.executemany(
        "INSERT INTO items(id,owner_id,title,description,item_type,view_count,search_tokens) "
        "VALUES(?,?,?,?,?,?,?)",
        [(item_id, owner, title, description, item_type, views,
          tokens_for(title, description, item_type))
         for item_id, owner, title, description, item_type, views in ITEMS],
    )
    db.execute("INSERT INTO collections(id,owner_id,name) VALUES (1,1,'科幻')")
    db.execute("INSERT INTO collection_items(owner_id,collection_id,item_id) VALUES (1,1,2)")
    db.execute("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) "
               "VALUES (1,1,2,'LINK'),(1,2,3,'LINK')")
    db.execute("INSERT INTO favorites(user_id,item_id) VALUES (2,1),(2,2)")
    db.execute("INSERT INTO comments(item_id,user_id,body) VALUES (1,2,'好看'),(1,1,'不错')")
    db.execute("INSERT INTO activity_logs(user_id,item_id,action) VALUES (2,1,'view'),(2,2,'view')")
    db.execute("INSERT INTO sync_jobs(item_id,target_version,operation) VALUES (1,1,'upsert'),(2,1,'upsert')")
    db.execute("""INSERT INTO item_revisions(item_id,version,title,description,item_type,operation)
        VALUES (1,1,'银河帝国','科幻小说','book','create')""")
    db.execute("""INSERT INTO submissions(id,author_id,title,description,item_type,creator,release_year,tags,status,item_id)
        VALUES (1,2,'投稿','描述','book','作者','2020','标签','pending',NULL),
               (2,2,'投稿二','描述','book','作者','2020','标签','approved',3)""")
    db.execute("INSERT INTO submission_files(submission_id,filename,mime,content) "
               "VALUES (1,'稿件.txt','text/plain',x'00')")


def objects(db, kind):
    return {row[0] for row in db.execute(
        "SELECT name FROM sqlite_schema WHERE type=? AND name NOT LIKE 'item_fts_%' "
        "AND name NOT LIKE 'sqlite_%'", (kind,))}


def fts_hits(db, term):
    return [row[0] for row in db.execute("SELECT rowid FROM item_fts WHERE item_fts MATCH ?",
                                         ('"%s"' % term,))]


def new_item(db, title="银河帝国", description="科幻小说", item_type="book"):
    db.execute("INSERT INTO items(owner_id,title,description,item_type,search_tokens) "
               "VALUES(1,?,?,?,?)", (title, description, item_type,
                                     tokens_for(title, description, item_type)))


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    connection = connect(path)
    connection.execute("INSERT INTO users(id,username,password_hash) VALUES (1,'alice','x')")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def seeded(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    connection = connect(path)
    seed(connection)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture(scope="module")
def plan_db(tmp_path_factory):
    # 种子写完后不重跑 ANALYZE：initialize 已在空库上采过统计，查询计划与生产库一致。
    path = tmp_path_factory.mktemp("plans") / "app.db"
    initialize(path)
    connection = connect(path)
    seed(connection)
    try:
        yield connection
    finally:
        connection.close()


def test_initialize_reaches_v6_and_is_idempotent(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    first = structure(path)
    initialize(path)
    assert structure(path) == first
    with contextmanager_connection(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert len(objects(db, "table")) == 14
        assert set(objects(db, "trigger")) == TRIGGERS
        assert set(objects(db, "view")) == VIEWS
        explicit = [name for name in objects(db, "index") if name.startswith("idx_")]
        assert len(explicit) == 16
    try:
        compared = schema_diff(path)
    except SystemExit as drift:  # schema_diff 用 SystemExit 报告结构漂移
        pytest.fail(str(drift))
    assert compared == len(first)


def test_v3_database_is_migrated_to_v6(tmp_path):
    path = tmp_path / "legacy.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash) VALUES (1,'alice','x')")
        db.executemany("INSERT INTO items(id,owner_id,title,description,item_type,search_tokens) "
                       "VALUES(?,1,?,?,?,'')",
                       [(1, "银河帝国", "科幻小说", "book"), (2, "深海纪录片", "海洋纪录片", "movie")])
        # 退化成 v3 形态：正文三列的内嵌 item_fts，触发器与视图都还不存在。
        for trigger in TRIGGERS:
            db.execute("DROP TRIGGER " + trigger)
        db.execute("DROP VIEW v_item_public")
        db.execute("DROP VIEW v_anomaly")
        db.execute("DROP TABLE item_fts")
        db.execute("CREATE VIRTUAL TABLE item_fts USING fts5(title, description, item_type)")
        db.execute("INSERT INTO item_fts(title,description,item_type) "
                   "VALUES('银河帝国','科幻小说','book')")
        db.execute("PRAGMA user_version=3")
        before = db.execute("SELECT count(*) FROM items").fetchone()[0]
    initialize(path)
    with contextmanager_connection(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert set(objects(db, "trigger")) == TRIGGERS
        assert set(objects(db, "view")) == VIEWS
        assert "content=" in db.execute(
            "SELECT sql FROM sqlite_schema WHERE name='item_fts'").fetchone()[0].replace(" ", "")
        assert db.execute("SELECT count(*) FROM items").fetchone()[0] == before
        tokens = db.execute("SELECT search_tokens FROM items WHERE id=1").fetchone()[0]
        assert tokens == tokens_for("银河帝国", "科幻小说", "book")
        assert fts_hits(db, "银河") == [1]
        assert db.execute("SELECT count(*) FROM item_fts WHERE search_tokens<>''").fetchone()[0] == 2
        db.execute("INSERT INTO item_fts(item_fts) VALUES('integrity-check')")


def test_schema_diff_catches_same_name_index_with_wrong_columns(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        definition = db.execute("SELECT sql FROM sqlite_schema WHERE name='idx_links_cover'").fetchone()[0]
        db.execute("DROP INDEX idx_links_cover")
        db.execute(definition)
    assert schema_diff(path)
    with contextmanager_connection(path) as db:
        db.execute("DROP INDEX idx_links_cover")
        db.execute("CREATE INDEX idx_links_cover ON links(reason)")
    with pytest.raises(SystemExit, match="idx_links_cover"):
        schema_diff(path)


def test_v4_repairs_metadata_terms_and_deleted_items(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        seed(db)
        db.execute("UPDATE items SET creator='myauthor',tags='mytag',release_year='1999' WHERE id=1")
        db.execute("UPDATE items SET deleted_at=unixepoch() WHERE id=2")
        db.execute("PRAGMA user_version=4")
    initialize(path)
    assert verify(path)[1] == 2
    with contextmanager_connection(path) as db:
        for term in ("myauthor", "mytag", "1999"):
            assert fts_hits(db, term) == [1]
        assert fts_hits(db, "深海") == []
        assert db.execute("SELECT search_tokens FROM items WHERE id=2").fetchone()[0] == ""


def test_verify_detects_missing_postings(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        seed(db)
        db.execute("INSERT INTO item_fts(item_fts) VALUES('delete-all')")
    with pytest.raises(sqlite3.DatabaseError):
        verify(path)


def test_fts_integrity_check_passes_on_clean_database(seeded):
    seeded.execute("INSERT INTO item_fts(item_fts) VALUES('integrity-check')")


def test_insert_trigger_indexes_new_item(db):
    new_item(db)
    assert fts_hits(db, "银河") == [1]
    assert fts_hits(db, "深海") == []


def test_updating_search_tokens_reindexes_row(db):
    new_item(db)
    assert fts_hits(db, "银河") == [1]
    db.execute("UPDATE items SET search_tokens=? WHERE id=1",
               (tokens_for("深海纪录片", "海洋纪录片", "movie"),))
    assert fts_hits(db, "银河") == []
    assert fts_hits(db, "深海") == [1]


def test_unrelated_update_keeps_fts_row(db):
    new_item(db)
    db.execute("UPDATE items SET view_count=view_count+7 WHERE id=1")
    assert db.execute("SELECT view_count FROM items WHERE id=1").fetchone()[0] == 7
    assert fts_hits(db, "银河") == [1]
    db.execute("INSERT INTO item_fts(item_fts) VALUES('integrity-check')")


def test_delete_trigger_removes_fts_row(db):
    new_item(db)
    assert fts_hits(db, "银河") == [1]
    db.execute("DELETE FROM items WHERE id=1")
    assert fts_hits(db, "银河") == []
    db.execute("INSERT INTO item_fts(item_fts) VALUES('integrity-check')")


def test_updated_at_cannot_precede_created_at(db):
    new_item(db)
    with pytest.raises(sqlite3.IntegrityError) as error:
        db.execute("UPDATE items SET updated_at=created_at-999 WHERE id=1")
    assert "updated_at" in str(error.value)
    assert db.execute("SELECT updated_at>=created_at FROM items WHERE id=1").fetchone()[0] == 1


def test_insert_rejects_updated_at_before_created_at(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO items(owner_id,title,description,item_type,created_at,updated_at) "
                   "VALUES(1,'标题','描述','book',1000,999)")


PLAN_CASES = [
    pytest.param("idx_items_created", "SELECT id,title FROM items WHERE owner_id=? AND deleted_at IS NULL "
                 "AND (created_at,id)<(?,?) ORDER BY created_at DESC,id DESC LIMIT 12",
                 (1,500,500), id="idx_items_created"),
    pytest.param("idx_items_public_created", "SELECT id,title FROM items WHERE is_public=1 AND deleted_at IS NULL "
                 "AND (created_at,id)>(?,?) ORDER BY created_at,id LIMIT 12",
                 (500,500), id="idx_items_public_created"),
    pytest.param("idx_items_recent",
                 "SELECT * FROM items WHERE owner_id=? AND deleted_at IS NULL "
                 "ORDER BY updated_at DESC, id DESC LIMIT 5",
                 (1,), id="idx_items_recent"),
    pytest.param("idx_items_hot",
                 "SELECT * FROM items WHERE owner_id=? AND deleted_at IS NULL "
                 "ORDER BY view_count DESC, id ASC LIMIT 5",
                 (1,), id="idx_items_hot"),
    pytest.param("idx_items_type",
                 "SELECT id,title FROM items WHERE owner_id=? AND item_type=? "
                 "AND deleted_at IS NULL ORDER BY id LIMIT 5",
                 (1, "movie"), id="idx_items_type"),
    pytest.param("idx_links_cover", SCOPE_SQL.format(relation_filter=""),
                 dict(owner=1, start=1, depth=3, viewer=1), id="idx_links_cover"),
    pytest.param("idx_links_target", "SELECT id FROM links WHERE owner_id=? AND to_item_id=?",
                 (1, 2), id="idx_links_target"),
    pytest.param("idx_sync_queue",
                 "SELECT id FROM sync_jobs WHERE status='pending' AND next_run_at<=? "
                 "ORDER BY next_run_at, id LIMIT 1",
                 (0,), id="idx_sync_queue"),
    pytest.param("idx_sync_claims",
                 "SELECT id FROM sync_jobs WHERE status='processing' AND claimed_at<=?",
                 (0,), id="idx_sync_claims"),
    pytest.param("idx_activity_user_time",
                 "SELECT * FROM activity_logs WHERE user_id=? ORDER BY created_at DESC LIMIT 20",
                 (2,), id="idx_activity_user_time"),
    pytest.param("idx_view_recent",
                 "SELECT 1 FROM activity_logs WHERE item_id=? AND user_id=? AND action='view' "
                 "AND created_at>=unixepoch()-1800 LIMIT 1",
                 (1, 2), id="idx_view_recent"),
    pytest.param("idx_favorites_item",
                 "SELECT item_id,count(*) AS total FROM favorites GROUP BY item_id",
                 (), id="idx_favorites_item"),
    pytest.param("idx_comments_item",
                 "SELECT * FROM comments WHERE item_id=? ORDER BY created_at DESC LIMIT 20",
                 (1,), id="idx_comments_item"),
    pytest.param("idx_submissions_queue",
                 "SELECT * FROM submissions WHERE status=? ORDER BY updated_at DESC, id DESC",
                 ("pending",), id="idx_submissions_queue"),
    pytest.param("idx_submissions_author",
                 "SELECT * FROM submissions WHERE author_id=? ORDER BY updated_at DESC, id DESC",
                 (2,), id="idx_submissions_author"),
]


@pytest.mark.parametrize("index,sql,params", PLAN_CASES)
def test_query_plan_uses_index(plan_db, index, sql, params):
    plan = " | ".join(row[3] for row in plan_db.execute("EXPLAIN QUERY PLAN " + sql, params))
    assert re.search(r"\b%s\b" % re.escape(index), plan), plan


def test_leaderboard_query_uses_its_indexes(plan_db):
    plan = " | ".join(row[3] for row in plan_db.execute("EXPLAIN QUERY PLAN " + RANKING))
    for index in ("idx_view_recent", "idx_favorites_item", "idx_comments_item"):
        assert re.search(r"\b%s\b" % index, plan), plan


def test_anomaly_view_is_empty_on_clean_database(plan_db):
    assert plan_db.execute("SELECT count(*) FROM v_anomaly").fetchone()[0] == 0


def test_anomaly_view_detects_dirty_rows(seeded):
    seeded.execute("UPDATE items SET search_tokens='' WHERE id=1")
    seeded.execute("UPDATE items SET view_count=0 WHERE id=2")
    assert {row[0] for row in seeded.execute("SELECT check_name FROM v_anomaly")} == {
        "item_missing_search_tokens", "view_count_below_logged_views",
    }
