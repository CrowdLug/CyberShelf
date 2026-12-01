from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import contextmanager_connection
from backend.models import TABLES, load_models


def main():
    path = settings()["DB_PATH"]
    if not path.is_file():
        raise SystemExit(f"找不到 SQLite 数据库 {path}")
    with contextmanager_connection(path) as db:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
            raise SystemExit("SQLite 完整性检查失败")
        fts_count = db.execute("SELECT count(*) FROM item_fts").fetchone()[0]
        active = db.execute("SELECT count(*) FROM items WHERE deleted_at IS NULL").fetchone()[0]
        if fts_count != active:
            raise SystemExit("FTS5 数量与活动条目数量不一致")
        drift = db.execute("""
            SELECT id FROM items WHERE deleted_at IS NULL AND id NOT IN (SELECT rowid FROM item_fts)
            UNION ALL
            SELECT rowid FROM item_fts WHERE rowid NOT IN (SELECT id FROM items WHERE deleted_at IS NULL)
        """).fetchone()
        if drift:
            raise SystemExit("FTS5 与活动条目的 ID 不一致")
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        load_models(engine)
        with Session(engine) as session:
            for name, model in TABLES.items():
                print(name, session.scalar(select(func.count()).select_from(model)))
    finally:
        engine.dispose()
    print(f"SQLite {mode} / FTS5 {fts_count} / 外键及完整性检查通过")


if __name__ == "__main__":
    main()
