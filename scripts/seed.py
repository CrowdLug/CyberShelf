import argparse
import secrets
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from werkzeug.security import generate_password_hash

from backend.config import ROOT, settings
from backend.database import contextmanager_connection, initialize, transaction
from backend.items import insert_item
from scripts.enrich_demo import catalog_details


def legacy_rows(path):
    if not path or not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT id,title,coalesce(description,''),category FROM item ORDER BY id").fetchall()


def seed(config, username, password=None, legacy=None, write_credentials=False):
    database = config["DB_PATH"]
    initialize(database)
    groups = defaultdict(list)
    details = catalog_details()
    generated = None
    with contextmanager_connection(database) as db, transaction(db):
        account = db.execute("SELECT id,is_admin FROM users WHERE username=?", (username,)).fetchone()
        if account is None:
            generated = password or secrets.token_urlsafe(15)
            owner = db.execute(
                "INSERT INTO users(username,password_hash,is_admin) VALUES(?,?,1) RETURNING id",
                (username, generate_password_hash(generated)),
            ).fetchone()[0]
        else:
            owner = account["id"]
            if not account["is_admin"]:
                raise SystemExit("演示账户名已被普通账户占用，请选其他用户名。")

        rows = db.execute("SELECT * FROM items WHERE owner_id=? ORDER BY deleted_at IS NULL,id", (owner,))
        existing = {row["title"]: row for row in rows}
        if not existing:
            categories = {"电影":"movie", "小说":"book", "书籍":"book", "音乐":"music", "游戏":"game", "文章":"article"}
            for item_id, title, description, category in legacy_rows(legacy):
                explicit_id = item_id if not db.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone() else None
                existing[title] = insert_item(db, owner, title, description, categories.get(category, "other"),
                                              item_id=explicit_id, details=(*details.get(title, ("", "", "")), "", ""))

        for line in (ROOT / "datasets" / "works.txt").read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            topic, kind, title, description = line.split("|")
            if title not in existing:
                existing[title] = insert_item(db, owner, title, description, kind,
                                              details=(*details.get(title, ("", "", "")), "", ""))
            if existing[title]["deleted_at"] is None:
                groups[topic].append(existing[title]["id"])

        for topic, ids in groups.items():
            db.execute("INSERT OR IGNORE INTO collections(owner_id,name) VALUES(?,?)", (owner,topic))
            group = db.execute("SELECT id FROM collections WHERE owner_id=? AND name=?", (owner,topic)).fetchone()[0]
            db.executemany("INSERT OR IGNORE INTO collection_items(owner_id,collection_id,item_id) VALUES(?,?,?)",
                          ((owner,group,item_id) for item_id in ids))
        from scripts.build_links import apply as apply_links, load as load_links
        from scripts.catalog_covers import apply_covers
        apply_covers(db, owner)
        # 作品关联来自 datasets/relations.tsv（人工维护），不再按分组顺序机械连边。
        retired = {title for title, item in existing.items() if item["deleted_at"] is not None}
        edges = load_links()
        active_edges = [edge for edge in edges if edge["from"] not in retired and edge["to"] not in retired]
        links = apply_links(db, owner, active_edges)
        if len(active_edges) < len(edges):
            print(f"跳过涉及已下架作品的预置关联 {len(edges) - len(active_edges)} 条")
        if links["uncovered"]:
            print("没有关联的作品：" + "、".join(links["uncovered"]))
    if generated and write_credentials:
        target = Path(database).with_name("demo-account.txt")
        target.write_text(f"用户名 {username}\n密码 {generated}\n", encoding="utf-8")
        print(f"演示账号已写入 {target}")
    print(f"演示账户 ID {owner}，活动条目 {sum(map(len, groups.values()))} 条")
    return owner


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", default="demo")
    parser.add_argument("--password")
    parser.add_argument("--legacy", type=Path, default=ROOT.parent / "cyber-window" / "instance" / "cyber.db")
    args = parser.parse_args()
    if args.password and not 8 <= len(args.password) <= 128:
        parser.error("密码长度须为 8–128 个字符")
    seed(settings(), args.username, args.password, args.legacy, write_credentials=True)


if __name__ == "__main__":
    main()
