import argparse
import json
import math
import platform
import random
import sqlite3
import statistics
import time
from pathlib import Path

from backend import vector
from backend.config import ROOT, settings
from backend.database import contextmanager_connection
from backend.jobs import reconcile
from backend.search import search


MODES = ("exact", "keyword", "semantic", "hybrid")
SEED = 20261117


def summarize(results):
    summary = {}
    for mode in MODES:
        rows = [row for row in results if row["mode"] == mode]
        times = sorted(row["latency_ms"] for row in rows)
        summary[mode] = {
            "queries": len(rows),
            "recall_at_5": statistics.mean(row["recall_at_5"] for row in rows),
            "mrr_at_5": statistics.mean(row["mrr_at_5"] for row in rows),
            "median_ms": statistics.median(times),
            "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        }
    return summary


def run(config, username, cases):
    results = []
    with contextmanager_connection(config["DB_PATH"]) as db:
        owner = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if owner is None:
            raise ValueError("评测用户不存在，请先导入演示数据。")
        owner_id = owner["id"]
        corpus = {
            item["title"]: item["id"]
            for item in db.execute(
                "SELECT id,title FROM items WHERE owner_id=? AND deleted_at IS NULL", (owner_id,)
            )
        }
        missing = sorted({title for case in cases for title in case["relevant"] if title not in corpus})
        if missing:
            raise ValueError(f"评测标注中的作品不在数据库：{', '.join(missing)}")
        status = reconcile(db, config, owner_id, dry_run=True)
        if status["missing"] or status["stale"] or status["orphan"]:
            raise ValueError(f"请先修复并同步向量索引：{status}")

        # Warm SQL, tokenizer, model, and service once per mode before recording samples.
        for mode in MODES:
            _, effective = search(db, config, owner_id, cases[0]["query"], mode, limit=5)
            if effective != mode:
                raise ValueError(f"{mode} 模式降级为 {effective}，无法公平计分。")

        trial_order = [(case, mode) for case in cases for mode in MODES]
        random.Random(SEED).shuffle(trial_order)
        for case, mode in trial_order:
            truth = {corpus[title] for title in case["relevant"]}
            start = time.perf_counter_ns()
            hits, effective = search(db, config, owner_id, case["query"], mode, limit=5)
            elapsed = (time.perf_counter_ns() - start) / 1_000_000
            if effective != mode:
                raise ValueError(f"{mode} 模式降级为 {effective}，本轮评测无效。")
            ids = [item["id"] for item in hits]
            first = next((rank for rank, item_id in enumerate(ids, start=1) if item_id in truth), 0)
            results.append({
                **case,
                "mode": mode,
                "relevant_ids": sorted(truth),
                "retrieved": [{"id": item["id"], "title": item["title"]} for item in hits],
                "recall_at_5": len(truth.intersection(ids)) / len(truth),
                "mrr_at_5": 1 / first if first else 0.0,
                "latency_ms": elapsed,
            })

    return {
        "dataset": "CyberShelf curated demo corpus",
        "corpus_items": len(corpus),
        "query_count": len(cases),
        "python_version": platform.python_version(),
        "sqlite_version": sqlite3.sqlite_version,
        "model": Path(config["MODEL_PATH"]).name,
        "document_format": vector.DOCUMENT_FORMAT,
        "query_instruction": vector.QUERY_INSTRUCTION,
        "device": "cpu",
        "random_seed": SEED,
        "top_k": 5,
        "method": "每个查询每种模式测量一次，预热后固定种子乱序。语义与混合模式共享查询向量缓存，时延包含缓存命中和未命中两种请求，以及检索和 SQLite 回表时间。人工标注来自单份演示语料。",
        "metrics": summarize(results),
        "groups": {
            group: summarize([row for row in results if row["group"] == group])
            for group in dict.fromkeys(case["group"] for case in cases)
        },
        "results": results,
    }


def main():
    config = settings()
    parser = argparse.ArgumentParser(description="评测 CyberShelf 四种检索模式")
    parser.add_argument("--username", default="demo")
    parser.add_argument("--output", type=Path, default=config["EXPERIMENT_PATH"] / "search-catalog.json")
    args = parser.parse_args()
    cases = json.loads((ROOT / "datasets" / "search_queries.json").read_text(encoding="utf-8"))
    result = run(config, args.username, cases)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["metrics"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
