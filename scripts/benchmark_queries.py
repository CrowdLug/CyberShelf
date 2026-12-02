"""生成合成馆藏并对照改写前后的查询形态，用于查询优化的复现实验。

用法：python -m scripts.benchmark_queries [--items 20000] [--views 300000] [--repetitions 15]
结果只在本机临时目录里生成，不接触 data/app.db。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import ceil
from pathlib import Path
import random
import sqlite3
import statistics
from tempfile import TemporaryDirectory
from threading import Event
import time

import redis

from backend import hot
from backend.api import ITEM_COLUMNS, item_window
from backend.app import create_app
from backend.database import connect, initialize, transaction

def build(path, items, views, seed=20261117):
    initialize(path)
    rng = random.Random(seed)
    now = int(time.time())
    db = connect(path)
    db.execute("BEGIN")
    db.executemany("INSERT INTO users(id,username,password_hash) VALUES(?,?,'x')",
                   ((u, f"user{u:04d}") for u in range(1, 201)))
    db.executemany(
        "INSERT INTO items(id,owner_id,title,item_type,is_public,created_at,updated_at,search_tokens) "
        "VALUES(?,?,?,'movie',?,?,?,?)",
        ((i, 1 if i % 10 == 0 else rng.randint(2, 200), f"作品 {i}", 0 if i % 7 == 0 else 1,
          now - 86400 * 30 + i, now - i, f"token{i}") for i in range(1, items + 1)))
    db.executemany("INSERT INTO activity_logs(user_id,item_id,action,created_at) VALUES(?,?, 'view', ?)",
                   ((rng.randint(1, 200), rng.randint(1, items), now - rng.randint(0, 604000)) for _ in range(views)))
    db.executemany("INSERT OR IGNORE INTO favorites(user_id,item_id) VALUES(?,?)",
                   ((rng.randint(1, 200), rng.randint(1, items)) for _ in range(items)))
    db.executemany("INSERT INTO comments(item_id,user_id,body) VALUES(?,?, '评论')",
                   ((rng.randint(1, items), rng.randint(1, 200)) for _ in range(items)))
    db.execute("COMMIT")
    db.execute("ANALYZE")
    return db


def measure(operation, repetitions):
    operation()
    samples = []
    for _ in range(repetitions):
        start = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples), sorted(samples)[ceil(len(samples) * 0.95) - 1]


def show(label, timings):
    median, p95 = timings
    print(f"{label:<36} 中位 {median:8.3f} ms  P95 {p95:8.3f} ms")


def compare_pages(db, column, repeat):
    baseline = f"""SELECT {ITEM_COLUMNS},{column} AS sort_time FROM items
        WHERE (owner_id=? OR is_public=1) AND deleted_at IS NULL AND item_type=?
        ORDER BY {column} DESC,id DESC LIMIT ? OFFSET ?"""
    limit = 12
    count = db.execute("""SELECT count(*) FROM items WHERE (owner_id=1 OR is_public=1)
                          AND deleted_at IS NULL AND item_type='movie'""").fetchone()[0]
    for offset in sorted({0, min(49 * limit, max(0, ((count - 1) // limit) * limit))}):
        comparison = db.execute(baseline, (1, "movie", limit, offset)).fetchall()
        expected = [row["id"] for row in comparison]
        cases = {"基线": (baseline, (1, "movie", limit + 1, offset)),
                 "正式页码": item_window(1, "movie", column, None, limit + 1, offset)}
        if offset:
            last = db.execute(baseline, (1, "movie", 1, offset - 1)).fetchone()
            cases["正式游标"] = item_window(1, "movie", column, (last["sort_time"], last["id"]), limit + 1, 0)
        for label, (sql, params) in cases.items():
            assert [r["id"] for r in db.execute(sql, params).fetchmany(limit)] == expected
            show(f"{column} 第 {offset // limit + 1} 页 {label}",
                 measure(lambda: db.execute(sql, params).fetchall(), repeat))
            plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params)]
            print("  " + " | ".join(plan))


def compare_catalog_requests(path, repeat):
    app = create_app({"DB_PATH": path, "SECRET_KEY": "catalog-benchmark", "TESTING": True})
    client = app.test_client()
    with client.session_transaction() as session:
        session["user_id"] = 1
    url = "/api/items?sort=created&type=movie&limit=12"
    previous = client.get(url + "&page=49").get_json()
    if not previous["next_cursor"]:
        return
    by_page = url + "&page=50"
    by_cursor = url + "&counts=0&after=" + previous["next_cursor"]
    expected = client.get(by_page).get_json()["items"]
    for label, address in [("页码与分类统计", by_page), ("游标续页", by_cursor)]:
        def fetch():
            result = client.get(address)
            assert result.status_code == 200 and result.get_json()["items"] == expected
        show("Flask 馆藏接口第 50 页 " + label, measure(fetch, repeat))


def concurrent_comment(path, delay, locked):
    ready = Event()

    def rebuild():
        with closing(connect(path)) as db:
            if locked:
                with transaction(db):
                    hot.leaderboard(db)
                    ready.set()
                    time.sleep(delay)
            else:
                hot.leaderboard(db)
                ready.set()
                time.sleep(delay)

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(rebuild)
        if not ready.wait(timeout=10):
            worker.result()
            raise TimeoutError("热榜聚合没有完成")
        with closing(connect(path)) as db:
            start = time.perf_counter()
            with transaction(db):
                row = db.execute("INSERT INTO comments(item_id,user_id,body) VALUES(1,1,'并发测量') RETURNING id").fetchone()
            elapsed = (time.perf_counter() - start) * 1000
            db.execute("DELETE FROM comments WHERE id=?", (row[0],))
        worker.result()
        return elapsed


def main():
    parser = argparse.ArgumentParser(description="测量正式列表查询和热榜重建时的并发写入")
    parser.add_argument("--items", type=int, default=20000)
    parser.add_argument("--views", type=int, default=300000)
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--redis-url", help="可选，使用真实 Redis 测量详情统计命中")
    parser.add_argument("--publish-delay-ms", type=int, default=50, help="模拟缓存发布延迟")
    args = parser.parse_args()
    if min(args.items, args.repetitions) < 1 or min(args.views, args.publish_delay_ms) < 0:
        parser.error("作品和重复次数必须为正，浏览量和发布延迟必须非负")
    with TemporaryDirectory(prefix="cybershelf-benchmark-") as directory:
        path = Path(directory) / "benchmark.db"
        with closing(build(path, args.items, args.views)) as db:
            print(f"SQLite {sqlite3.sqlite_version}，{args.items} 部作品，{args.views} 条浏览，{args.repetitions} 次正式计时")
            for column in ("created_at", "updated_at"):
                compare_pages(db, column, args.repetitions)
            compare_catalog_requests(path, args.repetitions)
            show("正式热榜 SQLite 聚合", measure(lambda: hot.leaderboard(db), args.repetitions))
            if args.redis_url:
                config = {"REDIS_URL": args.redis_url, "DB_PATH": path}
                try:
                    rows = hot.rebuild(db, config)
                    if rows:
                        item_id = rows[0]["id"]
                        show("详情统计 Redis 命中", measure(lambda: hot.stat(db, config, item_id), args.repetitions))
                except redis.RedisError as error:
                    print(f"Redis 测量失败：{error}")
                finally:
                    key = hot.key_for(config)
                    try:
                        hot.client(config).delete(key, key + ":stats", key + ":generation")
                    except redis.RedisError:
                        pass
            print(f"并发评论写入，模拟热榜发布延迟 {args.publish_delay_ms} ms")
            for locked in (True, False):
                samples = sorted(concurrent_comment(path, args.publish_delay_ms / 1000, locked)
                                 for _ in range(args.repetitions))
                show("发布期间持写锁" if locked else "发布期间无 SQLite 写锁",
                     (statistics.median(samples), samples[ceil(len(samples) * 0.95) - 1]))


if __name__ == "__main__":
    main()
