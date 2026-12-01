"""生成合成馆藏并对照改写前后的查询形态，用于查询优化的复现实验。

用法：python -m scripts.benchmark_queries [--items 20000] [--views 300000] [--repetitions 15]
结果只在本机临时目录里生成，不接触 data/app.db。
"""
import argparse
import os
import random
import shutil
import statistics
import sys
import tempfile
import time

from backend.database import connect, initialize
from backend.hot import RANKING

COLUMNS = ("id,title,item_type,version,cover_url,creator,release_year,tags,updated_at,"
           "is_public,owner_id,view_count")
# 改写前：一个 OR 把两段条件混在一起，只能整表扫描再排序。
LIST_OR = f"""SELECT {COLUMNS} FROM items WHERE (owner_id=? OR is_public=1) AND deleted_at IS NULL
              AND (? IS NULL OR item_type=?) ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?"""
# 改写后：拆成两段不相交的索引扫描，由归并器直接取本页。
LIST_UNION = f"""SELECT {COLUMNS} FROM (
                    SELECT {COLUMNS},created_at FROM items
                        WHERE owner_id=? AND deleted_at IS NULL AND (? IS NULL OR item_type=?)
                    UNION ALL
                    SELECT {COLUMNS},created_at FROM items
                        WHERE is_public=1 AND deleted_at IS NULL AND owner_id<>? AND (? IS NULL OR item_type=?)
                ) ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?"""
LIST_KEYSET = f"""SELECT {COLUMNS} FROM (
                    SELECT {COLUMNS},created_at FROM items
                        WHERE owner_id=? AND deleted_at IS NULL AND (updated_at,id)<(?,?)
                    UNION ALL
                    SELECT {COLUMNS},created_at FROM items
                        WHERE is_public=1 AND deleted_at IS NULL AND owner_id<>? AND (updated_at,id)<(?,?)
                ) ORDER BY updated_at DESC,id DESC LIMIT ?"""
CATEGORIES = """SELECT item_type,count(*) FROM items
                WHERE (owner_id=? OR is_public=1) AND deleted_at IS NULL GROUP BY item_type"""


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


def median_ms(db, sql, params, repetitions):
    db.execute(sql, params).fetchall()
    samples = []
    for _ in range(repetitions):
        start = time.perf_counter()
        db.execute(sql, params).fetchall()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples)


def main():
    parser = argparse.ArgumentParser(description="对照作品列表与热榜查询的改写收益")
    parser.add_argument("--items", type=int, default=20000)
    parser.add_argument("--views", type=int, default=300000)
    parser.add_argument("--repetitions", type=int, default=15)
    args = parser.parse_args()

    folder = os.path.join(tempfile.gettempdir(), "cybershelf-benchmark")
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    path = os.path.join(folder, "benchmark.db")
    db = build(path, args.items, args.views)
    repeat = args.repetitions
    size = os.path.getsize(path) / 1048576
    owner = db.execute("SELECT count(*) FROM items WHERE owner_id=1").fetchone()[0]
    public = db.execute("SELECT count(*) FROM items WHERE is_public=1 AND owner_id<>1").fetchone()[0]
    print(f"数据集：{args.items} 作品（本人 {owner}、他人公开 {public}）、{args.views} 浏览日志，库 {size:.1f} MB")
    print(f"计时：每组预热 1 次、正式计时 {repeat} 次取中位；单位为毫秒")
    print()
    old_rows = [row["id"] for row in db.execute(LIST_OR, (1, None, None, 24, 0))]
    new_rows = [row["id"] for row in db.execute(LIST_UNION, (1, None, None, 1, None, None, 24, 0))]
    print(f"  两种写法第 1 页返回的 {len(old_rows)} 条按 id 逐条相同：{old_rows == new_rows}")
    old_deep = [row["id"] for row in db.execute(LIST_OR, (1, None, None, 24, 1176))]
    new_deep = [row["id"] for row in db.execute(LIST_UNION, (1, None, None, 1, None, None, 24, 1176))]
    print(f"  两种写法第 50 页返回的 {len(old_deep)} 条按 id 逐条相同：{old_deep == new_deep}")
    print(f"  列表第 1 页      OR 写法 {median_ms(db, LIST_OR, (1, None, None, 24, 0), repeat):7.2f}"
          f"  →  两段写法 {median_ms(db, LIST_UNION, (1, None, None, 1, None, None, 24, 0), repeat):7.2f}")
    print(f"  列表第 50 页     OR 写法 {median_ms(db, LIST_OR, (1, None, None, 24, 1176), repeat):7.2f}"
          f"  →  两段写法 {median_ms(db, LIST_UNION, (1, None, None, 1, None, None, 24, 1176), repeat):7.2f}")
    cursor = db.execute("SELECT updated_at,id FROM items ORDER BY updated_at DESC,id DESC LIMIT 1 OFFSET 1176").fetchone()
    print(f"  键集续页（同一位置）         {median_ms(db, LIST_KEYSET, (1, cursor[0], cursor[1], 1, cursor[0], cursor[1], 24), repeat):7.2f}")
    print(f"  分类计数（未改写）           {median_ms(db, CATEGORIES, (1,), repeat):7.2f}")
    if args.views:
        print(f"  热榜全量聚合 RANKING        {median_ms(db, RANKING, (), max(3, repeat // 3)):7.2f}")
        print("  单条统计（缓存命中）         一次 HGET 往返，量级 0.1–0.5")
    print()
    for label, sql, params in (
        ("列表", LIST_UNION, (1, None, None, 1, None, None, 24, 0)),
        ("分类", CATEGORIES, (1,)),
        ("热榜", RANKING, ()),
    ):
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params)]
        print(f"  {label}计划：" + " | ".join(plan))
    db.close()
    print(f"\n临时库：{path}")


if __name__ == "__main__":
    sys.exit(main())
