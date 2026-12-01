"""Generate deterministic test graphs and compare three isolated index strategies."""
import argparse
import json
import math
import random
import sqlite3
import statistics
import time
from pathlib import Path

from backend.config import settings
from backend.graph import GRAPH_SQL

DATASETS = (("A", 1000, 5000), ("B", 5000, 25000), ("C", 20000, 100000))
STRATEGIES = {
    "scan": None,
    "forward": "CREATE INDEX benchmark_index ON links(owner_id, from_item_id)",
    "covering": "CREATE INDEX benchmark_index ON links(owner_id, from_item_id, relation_type, to_item_id)",
}


def generate_graph(db, nodes, edges, seed=20261117):
    db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA automatic_index=OFF;
        CREATE TABLE items(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL,
                           title TEXT NOT NULL, deleted_at INTEGER);
        CREATE TABLE links(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL,
                           from_item_id INTEGER NOT NULL REFERENCES items,
                           to_item_id INTEGER NOT NULL REFERENCES items,
                           relation_type TEXT NOT NULL, CHECK(from_item_id<>to_item_id));
    """)
    db.executemany("INSERT INTO items VALUES(?,1,?,NULL)", ((i, f"Node {i}") for i in range(1, nodes+1)))
    rng = random.Random(seed)

    def edge_rows():
        for start in range(1, nodes + 1):
            targets = rng.sample(range(1, nodes), edges // nodes)
            for index, target in enumerate(targets):
                yield 1, start, target + (target >= start), "RELATED_TO" if index < 3 else "INSPIRED_BY"

    db.executemany("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES(?,?,?,?)", edge_rows())
    assert db.execute("SELECT count(*) FROM links").fetchone()[0] == edges
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    db.commit()


def benchmark(repetitions):
    results = []
    for label, nodes, edges in DATASETS:
        with sqlite3.connect(":memory:") as db:
            generate_graph(db, nodes, edges)
            parameters = dict(start=1, owner=1, depth=3, relation="RELATED_TO", budget=501)
            expected = None
            for strategy, ddl in STRATEGIES.items():
                db.execute("DROP INDEX IF EXISTS benchmark_index")
                if ddl is not None:
                    db.execute(ddl)
                db.execute("ANALYZE")
                plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + GRAPH_SQL, parameters)]
                for _ in range(5):
                    rows = db.execute(GRAPH_SQL, parameters).fetchall()
                if expected is None:
                    expected = rows
                if rows != expected:
                    raise RuntimeError("Index strategies returned different results")
                samples = []
                for _ in range(repetitions):
                    start = time.perf_counter_ns()
                    db.execute(GRAPH_SQL, parameters).fetchall()
                    samples.append((time.perf_counter_ns()-start)/1e6)
                result = dict(dataset=label, nodes=nodes, edges=edges, mean_outdegree=edges/nodes,
                              strategy=strategy, median_ms=statistics.median(samples),
                              p95_ms=sorted(samples)[math.ceil(repetitions*.95)-1],
                              rows=len(rows), plan=plan, sql=GRAPH_SQL, samples_ms=samples)
                results.append(result)
                print(label, strategy, f"{result['median_ms']:.3f} ms", flush=True)
    return {"repetitions": repetitions, "warmup": 5, "random_seed": 20261117,
            "sqlite_version": sqlite3.sqlite_version, "end_to_end": "execute + fetchall",
            "storage": "SQLite in-memory, separate from app.db", "results": results}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repetitions", type=int, default=100)
    parser.add_argument("--output", type=Path, default=settings()["EXPERIMENT_PATH"] / "graph.json")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    report = benchmark(args.repetitions)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
