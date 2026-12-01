import argparse
import sqlite3
from pathlib import Path

from scripts.benchmark_graph import DATASETS, generate_graph


def main():
    parser = argparse.ArgumentParser(description="Generate a standalone graph performance database.")
    parser.add_argument("dataset", choices=("A", "B", "C"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose an unused output file")
    _, nodes, edges = next(row for row in DATASETS if row[0] == args.dataset)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(args.output) as db:
        generate_graph(db, nodes, edges)
    print(f"{args.dataset}: {nodes} nodes, {edges} edges, mean outdegree {edges/nodes:g}")


if __name__ == "__main__":
    main()
