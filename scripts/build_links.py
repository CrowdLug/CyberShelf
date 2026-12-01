"""按 datasets/relations.tsv 重建演示馆藏的作品关联。

数据集是人工维护的关系表，脚本负责校验（标题存在、关系类型合法、无自环与重复）、
删除早先生成的"演示关联"行，并按 (owner, from, to, relation) 幂等写入。
"""
import argparse
from collections import Counter

from backend.config import ROOT, settings
from backend.database import contextmanager_connection, transaction

RELATION_TYPES = {"RELATED_TO", "INSPIRED_BY", "ADAPTED_FROM", "REFERENCES", "SIMILAR_TO"}
DATASET = ROOT / "datasets" / "relations.tsv"
SYNTHETIC_PREFIX = "演示关联"
MAX_REASON = 500


def load(path=DATASET):
    edges, seen = [], set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = [field.strip() for field in line.split("|")]
        if len(fields) != 4:
            raise ValueError(f"{path.name}:{number} 需要 4 个字段：起点|终点|关系|理由")
        source, target, relation, reason = fields
        if relation not in RELATION_TYPES:
            raise ValueError(f"{path.name}:{number} 未知关系类型 {relation}")
        if source == target:
            raise ValueError(f"{path.name}:{number} 不能自关联：{source}")
        if not reason or len(reason) > MAX_REASON:
            raise ValueError(f"{path.name}:{number} 理由长度须为 1–{MAX_REASON} 字")
        key = (source, target, relation)
        if key in seen:
            raise ValueError(f"{path.name}:{number} 重复关联：{source} -{relation}-> {target}")
        seen.add(key)
        edges.append({"from": source, "to": target, "relation": relation, "reason": reason})
    if not edges:
        raise ValueError(f"{path.name} 没有任何关联行")
    return edges


def apply(db, owner_id, edges=None, prune=True):
    edges = load() if edges is None else edges
    items = {
        row["title"]: row["id"]
        for row in db.execute("SELECT id,title FROM items WHERE owner_id=? AND deleted_at IS NULL", (owner_id,))
    }
    referenced = {edge["from"] for edge in edges} | {edge["to"] for edge in edges}
    missing = sorted(referenced - set(items))
    if missing:
        raise ValueError("以下作品不在该账号的馆藏里：" + "、".join(missing))
    removed = 0
    if prune:
        removed = db.execute(
            "DELETE FROM links WHERE owner_id=? AND reason LIKE ?", (owner_id, SYNTHETIC_PREFIX + "%")
        ).rowcount
    inserted = 0
    for edge in edges:
        inserted += db.execute(
            """INSERT OR IGNORE INTO links(owner_id,from_item_id,to_item_id,relation_type,reason)
               VALUES(?,?,?,?,?)""",
            (owner_id, items[edge["from"]], items[edge["to"]], edge["relation"], edge["reason"]),
        ).rowcount
    covered = set()
    for row in db.execute(
        "SELECT from_item_id,to_item_id FROM links WHERE owner_id=?", (owner_id,)
    ):
        covered.update(row)
    return {
        "edges": len(edges),
        "inserted": inserted,
        "skipped": len(edges) - inserted,
        "removed": removed,
        "uncovered": sorted(title for title, item_id in items.items() if item_id not in covered),
        "relations": Counter(edge["relation"] for edge in edges),
    }


def report(result):
    print(f"数据集 {result['edges']} 条关联：新增 {result['inserted']}，已存在 {result['skipped']}，清理旧演示关联 {result['removed']}")
    print("关系分布：" + "，".join(f"{name} {count}" for name, count in sorted(result["relations"].items())))
    if result["uncovered"]:
        print("没有关联的作品：" + "、".join(result["uncovered"]))
    else:
        print("全部作品都有至少一条关联。")


def main():
    parser = argparse.ArgumentParser(description="按数据集重建演示馆藏的作品关联")
    parser.add_argument("--username", default="demo", help="馆藏账号，默认 demo")
    parser.add_argument("--dry-run", action="store_true", help="只校验并打印，不写入")
    parser.add_argument("--keep-synthetic", action="store_true", help="保留早先脚本生成的演示关联")
    args = parser.parse_args()

    config = settings()
    if not config["DB_PATH"].is_file():
        raise SystemExit(f"找不到数据库 {config['DB_PATH']}，请先运行 python -m scripts.seed")
    # 故意不调用 initialize()：本脚本只写关联数据，数据库迁移由应用启动流程负责，
    # 这样可以安全地在服务运行期间更新关联。
    edges = load()
    with contextmanager_connection(config["DB_PATH"]) as db:
        owner = db.execute("SELECT id FROM users WHERE username=?", (args.username,)).fetchone()
        if owner is None:
            raise SystemExit(f"找不到账号 {args.username}，请先运行 python -m scripts.seed")
        if args.dry_run:
            items = {
                row["title"]
                for row in db.execute("SELECT title FROM items WHERE owner_id=? AND deleted_at IS NULL", (owner["id"],))
            }
            missing = sorted(({edge["from"] for edge in edges} | {edge["to"] for edge in edges}) - items)
            if missing:
                raise SystemExit("以下作品不在馆藏里：" + "、".join(missing))
            print(f"校验通过：{len(edges)} 条关联，{len(items)} 部作品")
            return
        with transaction(db):
            result = apply(db, owner["id"], edges, prune=not args.keep_synthetic)
    report(result)


if __name__ == "__main__":
    main()
