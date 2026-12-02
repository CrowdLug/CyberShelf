import argparse
import re
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import contextmanager_connection, initialize
from backend.models import TABLES, load_models


def sql_definition(sql):
    # Ignore formatting and identifier quoting while retaining literal values and operators.
    tokens = re.findall(r"""--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|"(?:""|[^"])*"|\w+|[^\s]""", sql, re.S)
    return " ".join(
        token if token.startswith("'") else token.strip('"').lower()
        for token in tokens if not token.startswith(("--", "/*")) and token != ";"
    )


def structure(path):
    """Compare definitions independently of the order objects were created."""
    with contextmanager_connection(path) as db:
        objects = db.execute("""
            SELECT type,name,sql FROM sqlite_schema
            WHERE name NOT GLOB 'sqlite_*' AND name NOT GLOB 'item_fts_*'
        """).fetchall()
        shape = {}
        for kind, name, sql in objects:
            shape[f"{kind}:{name}"] = sql_definition(sql)
            if kind != "table":
                continue
            shape[f"columns:{name}"] = [
                tuple(row[1:]) for row in db.execute("SELECT * FROM pragma_table_info(?)", (name,))
            ]
            keys = {}
            for row in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,)):
                keys.setdefault(row[0], []).append(tuple(row[1:]))
            shape[f"foreign_keys:{name}"] = sorted(tuple(sorted(key)) for key in keys.values())
            indexes = []
            for _, index, unique, origin, partial in db.execute("SELECT * FROM pragma_index_list(?)", (name,)):
                columns = tuple(tuple(row) for row in db.execute("SELECT * FROM pragma_index_xinfo(?)", (index,)))
                indexes.append((index if origin == "c" else "", unique, origin, partial, columns))
            shape[f"indexes:{name}"] = sorted(indexes)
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
        # rank=1 additionally compares the inverted index against its external content.
        db.execute("INSERT INTO item_fts(item_fts,rank) VALUES('integrity-check',1)")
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
