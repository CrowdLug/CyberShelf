from contextlib import contextmanager

import pytest

from backend import jobs, search, vector
from backend.database import contextmanager_connection, initialize


class TestIndex:
    __test__ = False

    def __init__(self):
        self.records = {}
        self.last_scope = None

    def upsert(self, *, ids, metadatas, **kwargs):
        self.records.update(zip(ids, metadatas))

    def get(self, *, where, limit, offset, include):
        records = [
            (item_id, metadata) for item_id, metadata in self.records.items()
            if metadata["owner_id"] == where["owner_id"]
        ][offset:offset + limit]
        return dict(ids=[row[0] for row in records], metadatas=[row[1] for row in records])

    def query(self, *, ids, where, n_results, **kwargs):
        self.last_scope = ids
        matching = [
            (item_id, metadata)
            for item_id, metadata in self.records.items()
            if item_id in ids and metadata["owner_id"] == where["owner_id"]
        ][:n_results]
        return dict(ids=[[row[0] for row in matching]], metadatas=[[row[1] for row in matching]])

    def delete(self, *, ids, where):
        for item_id in ids:
            metadata = self.records.get(item_id)
            if metadata and metadata["owner_id"] == where["owner_id"]:
                self.records.pop(item_id)


@pytest.fixture
def environment(tmp_path):
    config = {
        "DB_PATH": tmp_path / "test.db",
        "VECTOR_COLLECTION": TestIndex(),
        "EMBED_TEXT": lambda text: [1.0, 0.0],
        "WORKER_MAX_ATTEMPTS": 1,
    }
    initialize(config["DB_PATH"])
    with contextmanager_connection(config["DB_PATH"]) as db:
        db.execute(
            "INSERT INTO users(id,username,password_hash) VALUES (1,'first','unused'),(2,'second','unused')"
        )
        yield db, config


def add(db, owner_id, title, description=""):
    return db.execute(
        "INSERT INTO items(owner_id,title,description,item_type,search_tokens) VALUES(?,?,?,'movie',?)",
        (owner_id, title, description, search.tokens_for(title, description)),
    ).lastrowid


def test_search_checks_scope_before_ranking_and_excludes_stale_vectors(environment):
    db, config = environment
    stale = add(db, 1, "科幻电影")
    fresh = add(db, 1, "太空科幻")
    foreign = add(db, 2, "私有科幻")
    gone = add(db, 1, "被删除的科幻")
    db.execute("UPDATE items SET version=2 WHERE id=?", (stale,))
    db.execute("UPDATE items SET deleted_at=unixepoch() WHERE id=?", (gone,))
    index = config["VECTOR_COLLECTION"]
    index.records = {
        str(item_id): {"owner_id": owner_id, "embedding_version": 1, "document_format": vector.DOCUMENT_FORMAT}
        for item_id, owner_id in [(stale, 1), (fresh, 1), (foreign, 2), (gone, 1)]
    }
    hits, mode = search.search(db, config, 1, "科幻", "semantic", limit=1)
    assert mode == "semantic"
    assert set(index.last_scope) == {str(stale), str(fresh)}
    assert [item["id"] for item in hits] == [fresh]

    for mode in ("exact", "keyword", "semantic", "hybrid"):
        hits, effective = search.search(db, config, 1, "科幻", mode, {fresh, foreign, gone})
        assert effective == mode
        assert [item["id"] for item in hits] == [fresh]


def test_literal_lookup_and_keyword_fallback(environment, monkeypatch):
    db, config = environment
    item_id = add(db, 1, "科幻 100%")
    add(db, 1, "电影 1000")

    hits, _ = search.search(db, config, 1, "100%", "exact")
    assert [item["id"] for item in hits] == [item_id]
    hits, _ = search.search(db, config, 1, '""" -', "keyword")
    assert hits == []

    @contextmanager
    def offline(settings):
        raise vector.VectorUnavailable("service unavailable")
        yield

    monkeypatch.setattr(vector, "collection", offline)
    hits, mode = search.search(db, config, 1, "科幻", "hybrid")
    assert mode == "keyword"
    assert [item["id"] for item in hits] == [item_id]


def test_worker_versions_recovery_retries_and_delete(environment, monkeypatch):
    db, config = environment
    index = config["VECTOR_COLLECTION"]
    item_id = add(db, 1, "科幻")
    assert jobs.enqueue(db, item_id, 1, "upsert") == 1
    db.execute("UPDATE items SET version=2 WHERE id=?", (item_id,))
    assert jobs.enqueue(db, item_id, 2, "upsert") == 1
    assert jobs.enqueue(db, item_id, 2, "upsert") == 0
    db.execute("UPDATE sync_jobs SET status='processing', claimed_at=0 WHERE target_version=2")
    while jobs.run_once(config):
        pass
    states = [row[0] for row in db.execute("SELECT status FROM sync_jobs ORDER BY target_version")]
    assert states == ["skipped", "done"]
    assert index.records[str(item_id)]["embedding_version"] == 2

    collection = vector.collection

    @contextmanager
    def offline(settings):
        raise vector.VectorUnavailable("service unavailable")
        yield

    db.execute("UPDATE items SET version=3 WHERE id=?", (item_id,))
    jobs.enqueue(db, item_id, 3, "upsert")
    monkeypatch.setattr(vector, "collection", offline)
    assert jobs.run_once(config)
    assert db.execute("SELECT status FROM sync_jobs WHERE target_version=3").fetchone()[0] == "failed"
    assert jobs.retry_failed(db, 2) == 0
    assert jobs.retry_failed(db, 1) == 1
    monkeypatch.setattr(vector, "collection", collection)
    assert jobs.run_once(config)
    assert index.records[str(item_id)]["embedding_version"] == 3

    db.execute("UPDATE items SET version=4, deleted_at=unixepoch() WHERE id=?", (item_id,))
    jobs.enqueue(db, item_id, 4, "delete")
    assert jobs.run_once(config)
    assert str(item_id) not in index.records


def test_repair_reindexes_legacy_document_without_changing_item_version(environment):
    db, config = environment
    item_id = add(db, 1, "海街日记", "四姐妹的故事")
    db.execute("UPDATE items SET creator='是枝裕和', release_year='2015', tags='家庭、镰仓' WHERE id=?", (item_id,))
    index = config["VECTOR_COLLECTION"]
    encoded = []

    def encode(text):
        encoded.append(text)
        return [1.0, 0.0]

    config["EMBED_TEXT"] = encode
    jobs.enqueue(db, item_id, 1, "upsert")
    db.execute("UPDATE sync_jobs SET status='done' WHERE item_id=?", (item_id,))
    index.records[str(item_id)] = {"owner_id": 1, "embedding_version": 1}
    assert search.search(db, config, 1, "是枝裕和", "semantic")[0] == []
    assert jobs.reconcile(db, config, 1, dry_run=True)["stale"] == 1
    assert jobs.reconcile(db, config, 1)["queued"] == 1
    assert jobs.run_once(config)
    assert encoded[-1].splitlines() == [
        "标题：海街日记", "类型：电影", "创作者：是枝裕和", "年份：2015", "标签：家庭、镰仓", "简介：四姐妹的故事",
    ]
    assert jobs.reconcile(db, config, 1)["queued"] == 0
    hits, mode = search.search(db, config, 1, "是枝裕和", "semantic")
    assert encoded[-1] == vector.QUERY_INSTRUCTION + "是枝裕和"
    assert mode == "semantic" and [(row["id"], row["version"]) for row in hits] == [(item_id, 1)]


def test_reconcile_dry_run_then_repair(environment):
    db, config = environment
    missing = add(db, 1, "missing")
    stale = add(db, 1, "stale")
    db.execute("UPDATE items SET version=2 WHERE id=?", (stale,))
    jobs.enqueue(db, stale, 2, "upsert")
    db.execute("UPDATE sync_jobs SET status='done' WHERE item_id=?", (stale,))
    index = config["VECTOR_COLLECTION"]
    index.records = {
        str(stale): {"owner_id": 1, "embedding_version": 1},
        "700": {"owner_id": 1, "embedding_version": 1},
        "701": {"owner_id": 2, "embedding_version": 1},
    }
    counts = jobs.reconcile(db, config, 1, dry_run=True)
    assert counts == {"missing": 1, "stale": 1, "orphan": 1, "queued": 0, "removed": 0}
    assert len(index.records) == 3

    counts = jobs.reconcile(db, config, 1)
    assert counts == {"missing": 1, "stale": 1, "orphan": 1, "queued": 2, "removed": 1}
    assert sorted(index.records) == [str(stale), "701"]
    while jobs.run_once(config):
        pass
    assert set(index.records) == {str(missing), str(stale), "701"}
    assert index.records[str(stale)]["embedding_version"] == 2
