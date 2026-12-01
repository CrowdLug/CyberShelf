import argparse
import json

from backend.config import settings
from backend.database import contextmanager_connection
from backend.jobs import reconcile
from backend.vector import VectorUnavailable


def main():
    parser = argparse.ArgumentParser(description="按用户核对 SQLite 与 Chroma 的索引版本")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--owner", type=int, help="SQLite 用户 ID")
    scope.add_argument("--all-users", action="store_true", help="核对数据库中的所有用户")
    parser.add_argument("--repair", action="store_true", help="生成修复任务并清理确认无主的向量")
    args = parser.parse_args()
    config = settings()
    if not config["DB_PATH"].is_file():
        parser.error("SQLite 数据库尚未初始化")
    with contextmanager_connection(config["DB_PATH"]) as db:
        if args.all_users:
            owners = [row["id"] for row in db.execute("SELECT id FROM users ORDER BY id")]
        else:
            owner = db.execute("SELECT id FROM users WHERE id=?", (args.owner,)).fetchone()
            if owner is None:
                parser.error("没有这个用户 ID")
            owners = [owner["id"]]
        try:
            counts = {
                owner_id: reconcile(db, config, owner_id, dry_run=not args.repair)
                for owner_id in owners
            }
        except VectorUnavailable as error:
            raise SystemExit(str(error)) from error
    print(json.dumps({"dry_run": not args.repair, "owners": counts}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
