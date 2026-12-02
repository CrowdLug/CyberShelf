import sqlite3

import pytest

from backend.config import ROOT
from backend.database import contextmanager_connection, initialize, transaction
from backend.graph import paths
from backend.items import insert_item
from scripts.build_links import RELATION_TYPES, apply, load

WORKS = ROOT / "datasets" / "works.txt"


def catalog_titles():
    titles = []
    for line in WORKS.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            titles.append(line.split("|")[2])
    return titles


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "catalog.db"
    initialize(path)
    with contextmanager_connection(path) as db, transaction(db):
        db.execute("INSERT INTO users(id,username,password_hash,is_admin) VALUES(1,'demo','x',1)")
        for title in catalog_titles():
            insert_item(db, 1, title, f"{title} 的简介", "movie", details=("", "", "", "", ""))
        yield db


def test_dataset_covers_every_work_and_uses_known_types():
    titles = set(catalog_titles())
    edges = load()
    referenced = {edge["from"] for edge in edges} | {edge["to"] for edge in edges}
    assert referenced == titles, "关系数据集必须覆盖全部作品且不引用不存在的作品"
    assert {edge["relation"] for edge in edges} <= RELATION_TYPES
    assert all(edge["reason"] for edge in edges)


def test_dataset_has_no_self_loop_or_duplicate():
    edges = load()
    keys = [(edge["from"], edge["to"], edge["relation"]) for edge in edges]
    assert len(keys) == len(set(keys))
    assert all(edge["from"] != edge["to"] for edge in edges)


def test_apply_is_idempotent_and_prunes_old_synthetic_rows(catalog):
    db = catalog
    db.execute(
        "INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type,reason) VALUES(1,1,2,'RELATED_TO','演示关联，主题为未来城市')"
    )
    db.commit()
    first = apply(db, 1)
    db.commit()
    assert first["removed"] == 1
    assert first["inserted"] == first["edges"]
    assert first["uncovered"] == []
    total = db.execute("SELECT count(*) FROM links").fetchone()[0]
    second = apply(db, 1)
    db.commit()
    assert second["inserted"] == 0 and second["skipped"] == second["edges"]
    assert db.execute("SELECT count(*) FROM links").fetchone()[0] == total


def test_curated_relations_are_traversable(catalog):
    db = catalog
    apply(db, 1)
    db.commit()
    start = db.execute("SELECT id FROM items WHERE title='黑客帝国'").fetchone()[0]
    found = paths(db, 1, start, 1, viewer_id=1)
    assert found, "三跳以内应能沿关联找到相邻作品"
    assert all(path["depth"] >= 1 for path in found)
    relations = {relation for path in found for relation in path["relations"]}
    assert relations <= RELATION_TYPES


def test_missing_title_is_reported(catalog):
    db = catalog
    edges = load()[:1]
    with pytest.raises(ValueError):
        apply(db, 1, [{"from": "不存在的作品", "to": edges[0]["to"], "relation": "RELATED_TO", "reason": "x"}])


def test_same_title_requires_explicit_id(catalog):
    edge = load()[0]
    original = catalog.execute("SELECT id FROM items WHERE title=?", (edge["from"],)).fetchone()[0]
    duplicate = insert_item(catalog, 1, edge["from"], "图书版", "book")
    with pytest.raises(ValueError, match="标题有歧义"):
        apply(catalog, 1, [edge])
    assert catalog.execute("SELECT count(*) FROM links").fetchone()[0] == 0
    for item_id in (original, duplicate["id"]):
        apply(catalog, 1, [{**edge, "from": f"#{item_id}:{edge['from']}"}])
    assert {row[0] for row in catalog.execute("SELECT from_item_id FROM links")} == {original, duplicate["id"]}
