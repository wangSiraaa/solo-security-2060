"""Keep a synthetic laboratory asset register and maintenance observations."""
import argparse
import json
import sqlite3


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS asset (
            label TEXT PRIMARY KEY, organisation TEXT NOT NULL, model TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS observation (
            idx INTEGER PRIMARY KEY, label TEXT REFERENCES asset(label),
            observed_at TEXT NOT NULL, measure TEXT NOT NULL, reading REAL NOT NULL
        );
    """)
    return db


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="workshop.db")
    actions = parser.add_subparsers(dest="action", required=True)
    register = actions.add_parser("register")
    register.add_argument("label")
    register.add_argument("organisation")
    register.add_argument("model")
    observe = actions.add_parser("observe")
    observe.add_argument("label")
    observe.add_argument("observed_at")
    observe.add_argument("measure")
    observe.add_argument("reading", type=float)
    actions.add_parser("log").add_argument("label")
    training = actions.add_parser(
        "training",
        help="训练箱协议兼容性、反例模拟与罩位调度台（透传 training_bench.py）",
    )
    training.add_argument("training_args", nargs=argparse.REMAINDER, help="training_bench 子命令及参数")
    a = parser.parse_args()
    if a.action == "training":
        # 同目录的训练工作台复用本台账的型号/读数语境；它使用自己的 JSON 场景文件。
        import training_bench

        training_bench.main(a.training_args)
        return
    with connect(a.db) as db:
        if a.action == "register":
            db.execute("INSERT INTO asset VALUES (?,?,?)", (a.label, a.organisation, a.model))
        if a.action == "observe":
            db.execute("INSERT INTO observation(label,observed_at,measure,reading) VALUES (?,?,?,?)",
                       (a.label, a.observed_at, a.measure, a.reading))
        asset = db.execute("SELECT * FROM asset WHERE label=?", (a.label,)).fetchone()
        if not asset:
            raise SystemExit("unknown asset")
        values = db.execute("SELECT * FROM observation WHERE label=? ORDER BY idx", (a.label,))
        print(json.dumps({"asset": dict(asset), "observations": [dict(row) for row in values]}))


if __name__ == "__main__":
    main()
