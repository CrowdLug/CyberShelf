import argparse
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import contextmanager_connection, initialize
from backend.models import TABLES, load_models


def structure(path):
    """Structural fingerprint: tables, columns, indexes, triggers and views."""
    with contextmanager_connection(path) as db:
        names = [
            row[0]
            for row in db.execute(
                """SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'
                   AND name NOT LIKE 'item_fts_%' ORDER BY name"""
            )
        ]
        shape = {}
        for name in names:
            shape["table:" + name] = [tuple(row[1:]) for row in db.execute(f"PRAGMA table_info({name})")]
            shape["index:" + name] = [
                (row[1], row[2], row[4]) for row in db.execute(f"PRAGMA index_list({name})")
            ]
        shape["triggers"] = [
            row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='trigger' ORDER BY name")
        ]
        shape["views"] = [
            row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='view' ORDER BY name")
        ]
        shape["virtual"] = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%' ORDER BY name"
            )
        ]
    return shape


def schema_diff(path):
    with tempfile.TemporaryDirectory() as folder:
        fresh = Path(folder) / "fresh.db"
        initialize(fresh)
        expected, actual = structure(fresh), structure(path)
    drift = []
    for key in sorted(set(expected) | set(actual)):
        if expected.get(key) != actual.get(key):
            drift.append(f"{key}\n  schema.sql: {expected.get(key)}\n 当前库:     {actual.get(key)}")
    if drift:
        raise SystemExit("建表脚本与当前库结构不一致：\n" + "\n".join(drift))
    return len(expected)


def verify(path):
    with contextmanager_connection(path) as db:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SystemExit("SQLite 完整性检查失败")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise SystemExit("SQLite 外键检查失败")
        # integrity-check 只校验索引段结构；内容与索引是否一致由下面的条目数比对和
        # v_anomaly 的 item_missing_search_tokens 兜底（构造失配时 integrity-check 不会报错）。
        db.execute("INSERT INTO item_fts(item_fts) VALUES('integrity-check')")
        rows = db.execute(
            "SELECT check_name,count(*),group_concat(row_id) FROM v_anomaly GROUP BY check_name"
        ).fetchall()
        if rows:
            detail = "; ".join(f"{row[0]}={row[1]}（{row[2]}）" for row in rows)
            raise SystemExit("跨表不变量检查失败：" + detail)
        indexed = db.execute("SELECT count(*) FROM item_fts WHERE search_tokens<>''").fetchone()[0]
        active = db.execute(
            "SELECT count(*) FROM items WHERE deleted_at IS NULL AND trim(search_tokens)<>''"
        ).fetchone()[0]
        if indexed != active:
            raise SystemExit(f"全文索引条目数不一致：索引 {indexed}，有效作品 {active}")
    return mode, indexed


def main():
    parser = argparse.ArgumentParser(description="检查 CyberShelf 数据库的完整性与跨表不变量。")
    parser.add_argument("--schema-diff", action="store_true", help="同时校验建表脚本与当前库结构一致")
    args = parser.parse_args()
    path = settings()["DB_PATH"]
    if not path.is_file():
        raise SystemExit(f"找不到 SQLite 数据库 {path}")
    mode, indexed = verify(path)
    if args.schema_diff:
        print(f"结构与 schema.sql 一致（{schema_diff(path)} 项）")
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        load_models(engine)
        with Session(engine) as session:
            for name, model in TABLES.items():
                print(name, session.scalar(select(func.count()).select_from(model)))
    finally:
        engine.dispose()
    print(f"SQLite {mode} / FTS5 {indexed} / 完整性、外键、全文索引与跨表不变量通过")


if __name__ == "__main__":
    main()
