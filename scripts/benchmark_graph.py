"""Generate deterministic test graphs and compare three isolated index strategies."""
import argparse
import json
import math
import random
import sqlite3
import statistics
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.config import settings
from backend.database import initialize
from backend.graph import path_query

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
                           title TEXT NOT NULL, deleted_at INTEGER, is_public INTEGER DEFAULT 1);
        CREATE TABLE links(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL,
                           from_item_id INTEGER NOT NULL REFERENCES items,
                           to_item_id INTEGER NOT NULL REFERENCES items,
                           relation_type TEXT NOT NULL, CHECK(from_item_id<>to_item_id));
    """)
    db.executemany("INSERT INTO items(id,owner_id,title) VALUES(?,1,?)", ((i, f"Node {i}") for i in range(1, nodes+1)))
    populate_edges(db, nodes, edges, seed)


def populate_edges(db, nodes, edges, seed):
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


def setup_production_graph(db, nodes, edges):
    with TemporaryDirectory() as directory:
        template = Path(directory) / "template.db"
        initialize(template)
        with closing(sqlite3.connect(template)) as source:
            source.backup(db)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("INSERT INTO users(id,username,password_hash) VALUES(1,'benchmark','unused')")
    db.executemany("INSERT INTO items(id,owner_id,title,item_type) VALUES(?,1,?,'book')",
                   ((i, f"Node {i}") for i in range(1, nodes + 1)))
    populate_edges(db, nodes, edges, 20261117)
    cover_ddl = db.execute("SELECT sql FROM sqlite_schema WHERE name='idx_links_cover'").fetchone()[0]
    db.execute("DROP INDEX idx_links_cover")
    return {"production_baseline": None, "production_cover": cover_ddl}


def benchmark(repetitions, production=False):
    results = []
    for label, nodes, edges in DATASETS:
        with closing(sqlite3.connect(":memory:")) as db:
            if production:
                strategies = setup_production_graph(db, nodes, edges)
            else:
                generate_graph(db, nodes, edges)
                strategies = STRATEGIES
            parameters = dict(start=1, owner=1, viewer=1, depth=3, relation="RELATED_TO", budget=501)
            sql = path_query(parameters["relation"])
            expected = None
            for strategy, ddl in strategies.items():
                db.execute("DROP INDEX IF EXISTS benchmark_index")
                if ddl is not None:
                    db.execute(ddl)
                db.execute("ANALYZE")
                plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, parameters)]
                for _ in range(5):
                    rows = db.execute(sql, parameters).fetchall()
                if expected is None:
                    expected = rows
                if rows != expected:
                    raise RuntimeError("Index strategies returned different results")
                samples = []
                for _ in range(repetitions):
                    start = time.perf_counter_ns()
                    db.execute(sql, parameters).fetchall()
                    samples.append((time.perf_counter_ns()-start)/1e6)
                result = dict(dataset=label, nodes=nodes, edges=edges, mean_outdegree=edges/nodes,
                              strategy=strategy, median_ms=statistics.median(samples),
                              p95_ms=sorted(samples)[math.ceil(repetitions*.95)-1],
                              rows=len(rows), plan=plan, sql=sql, samples_ms=samples)
                results.append(result)
                print(label, strategy, f"{result['median_ms']:.3f} ms", flush=True)
    return {"repetitions": repetitions, "warmup": 5, "random_seed": 20261117,
            "sqlite_version": sqlite3.sqlite_version, "end_to_end": "execute + fetchall",
            "storage": "SQLite in-memory, separate from app.db", "results": results}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repetitions", type=int, default=100)
    parser.add_argument("--production", action="store_true", help="Compare idx_links_cover on the application schema")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    report = benchmark(args.repetitions, production=args.production)
    output = args.output or settings()["EXPERIMENT_PATH"] / ("graph-production.json" if args.production else "graph.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
