import sqlite3

import pytest

from backend.database import contextmanager_connection, initialize, transaction
from backend.items import insert_item
from backend.graph import paths, scope
from scripts import enrich_demo
from scripts.seed import seed


def test_reseeding_preserves_unpublished_catalog_item(tmp_path):
    path = tmp_path / "catalog.db"
    config = {"DB_PATH": path}
    seed(config, "demo")
    with contextmanager_connection(path) as db:
        item_id = db.execute("SELECT id FROM items WHERE title='银翼杀手2049'").fetchone()[0]
        db.execute("UPDATE items SET deleted_at=unixepoch() WHERE id=?", (item_id,))
        before = db.execute("SELECT count(*) FROM links").fetchone()[0]
    seed(config, "demo")
    with contextmanager_connection(path) as db:
        rows = db.execute("SELECT id,deleted_at FROM items WHERE title='银翼杀手2049'").fetchall()
        assert len(rows) == 1 and rows[0]["id"] == item_id and rows[0]["deleted_at"] is not None
        assert db.execute("SELECT count(*) FROM links").fetchone()[0] == before


def test_enrichment_preserves_revisions_and_retries(tmp_path, monkeypatch):
    path = tmp_path / "catalog.db"
    monkeypatch.setenv("CYBERSHELF_DB_PATH", str(path))
    monkeypatch.setattr(enrich_demo, "catalog_details", lambda: {"原作": ("资料作者", "2020", "文学")})
    initialize(path)
    with contextmanager_connection(path) as db, transaction(db):
        db.execute("INSERT INTO users(id,username,password_hash,is_admin) VALUES(1,'demo','test',1)")
        insert_item(db, 1, "原作", "正文", "book", details=("手填作者", "", "", "", ""))
    enrich_demo.main()
    enrich_demo.main()
    with contextmanager_connection(path) as db:
        revisions = db.execute("SELECT version,creator,release_year,tags FROM item_revisions ORDER BY version")
        assert [tuple(row) for row in revisions] == [(1, "手填作者", "", ""), (2, "手填作者", "2020", "文学")]
        assert db.execute("SELECT version FROM items").fetchone()[0] == 2
        assert db.execute("SELECT group_concat(target_version) FROM (SELECT target_version FROM sync_jobs ORDER BY id)").fetchone()[0] == "1,2"
        assert db.execute("SELECT rowid FROM item_fts WHERE item_fts MATCH '2020'").fetchone()[0] == 1


def test_submission_upgrade_rolls_back_and_preserves_attachments(tmp_path):
    path = tmp_path / "submissions.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash) VALUES(1,'writer','test')")
        # Simulate a row accepted before the v3 checks.
        db.execute("DROP TABLE submission_reviews")
        db.execute("PRAGMA user_version=2")
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute("""INSERT INTO submissions(id,author_id,title,description,item_type,creator,release_year,tags,round)
                      VALUES(12,1,'稿件','正文','article','','','',0)""")
        db.execute("INSERT INTO submission_files VALUES(12,'稿件.txt','text/plain',?)", (b'original',))
    with pytest.raises(sqlite3.IntegrityError):
        initialize(path)
    with contextmanager_connection(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert db.execute("SELECT round FROM submissions WHERE id=12").fetchone()[0] == 0
        assert db.execute("SELECT content FROM submission_files WHERE submission_id=12").fetchone()[0] == b'original'
        db.execute("UPDATE submissions SET round=2 WHERE id=12")
    initialize(path)
    initialize(path)
    with contextmanager_connection(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert tuple(db.execute("""SELECT s.round,f.content FROM submissions s JOIN submission_files f
                                   ON f.submission_id=s.id WHERE s.id=12""").fetchone()) == (2, b'original')
        for value in (0, -1, 1.5, "invalid"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE submissions SET round=?", (value,))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE submissions SET item_type='invalid'")


def test_migration_preserves_recorded_visibility_and_rechecks_existing_foreign_keys(tmp_path):
    path = tmp_path / "old.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash,is_admin) VALUES(1,'writer','x',1)")
        insert_item(db, 1, "私人手稿", "草稿", "article", public=False)
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("INSERT INTO favorites(user_id,item_id) VALUES(51,1)")
        db.execute("DROP TABLE submission_reviews")
        db.execute("PRAGMA user_version=0")
    with pytest.raises(sqlite3.IntegrityError, match="favorites"):
        initialize(path)
    with contextmanager_connection(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='submission_reviews'").fetchone()
        db.execute("DELETE FROM favorites WHERE user_id=51")
    initialize(path)
    with contextmanager_connection(path) as db:
        assert db.execute("SELECT is_public FROM items").fetchone()[0] == 0
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_existing_v5_review_backfill_and_missing_fts_index(tmp_path):
    path = tmp_path / "catalog.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash) VALUES(1,'writer','test'),(2,'editor','test')")
        insert_item(db, 1, "事务", "数据库事务", "article")
        db.execute("DROP TABLE submission_reviews")
        db.execute("""INSERT INTO submissions(id,author_id,title,description,item_type,creator,release_year,tags,
                    round,status,reviewer_id,updated_at,note) VALUES(12,1,'稿件','正文','article','','','',
                    2,'returned',2,12345,'补充来源')""")
        db.execute("DROP TABLE item_fts")
        db.execute("PRAGMA user_version=5")
    initialize(path)
    initialize(path)
    with contextmanager_connection(path) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM submission_reviews")] == [
            (12, 2, "returned", 2, "补充来源", 12345)
        ]
        assert db.execute("SELECT rowid FROM item_fts WHERE item_fts MATCH '事务'").fetchone()[0] == 1


def test_graph_visibility_uses_viewer_on_every_hop_including_start(tmp_path):
    path = tmp_path / "graph.db"
    initialize(path)
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash) VALUES (1,'alpha','x'),(2,'bravo','x'),(3,'charlie','x')")
        for i, author in enumerate((1,2,3), 1):
            insert_item(db, author, f"作品 {i}", "", "movie")
        db.execute("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES (1,1,2,'NEXT'),(2,2,3,'NEXT')")
        db.execute("UPDATE items SET is_public=0 WHERE id=2")
        assert paths(db, 1, 1, 3, viewer_id=2)[-1]["ids"] == [1,2,3]
        assert set(scope(db, 1, 1, 3, viewer_id=2)) == {2, 3}
        assert paths(db, 1, 1, 3, viewer_id=3) == []
        assert scope(db, 1, 1, 3, viewer_id=3) == []
        assert paths(db, 2, 2, 3, viewer_id=1) == []
        assert scope(db, 2, 2, 3, viewer_id=1) == []
