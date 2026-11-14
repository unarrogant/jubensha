"""Show the MySQL plans behind the room storage queries.

Run read-only to print EXPLAIN with and without the secondary indexes:

    python scripts/explain_room_queries.py

Add --bench to copy the schema into a throwaway bench_room_snapshots table,
seed it, measure both plans, and drop the table again:

    python scripts/explain_room_queries.py --bench --rows 20000
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402

from app.config import get_storage_config  # noqa: E402

# Each entry is (label, query, query with the new indexes hidden).
# IGNORE INDEX keeps the comparison read-only: no index is dropped, so the
# production plan is never affected by running this script.
QUERIES = [
    (
        "admin list: newest rooms",
        "SELECT payload FROM room_snapshots ORDER BY updated_at DESC LIMIT 50",
        "SELECT payload FROM room_snapshots "
        "IGNORE INDEX (idx_snapshots_updated_at, idx_snapshots_status_updated) "
        "ORDER BY updated_at DESC LIMIT 50",
    ),
    (
        "admin list: one status, newest first",
        "SELECT payload FROM room_snapshots WHERE room_status = 'playing' "
        "ORDER BY updated_at DESC LIMIT 50",
        "SELECT payload FROM room_snapshots "
        "IGNORE INDEX (idx_snapshots_status_updated, idx_snapshots_updated_at) "
        "WHERE room_status = 'playing' ORDER BY updated_at DESC LIMIT 50",
    ),
    (
        "recovery diff: ids only",
        "SELECT room_id FROM room_snapshots",
        "SELECT room_id FROM room_snapshots IGNORE INDEX (idx_snapshots_updated_at)",
    ),
    (
        "kpi: rooms per status",
        "SELECT room_status, COUNT(*) FROM room_snapshots GROUP BY room_status",
        "SELECT room_status, COUNT(*) FROM room_snapshots "
        "IGNORE INDEX (idx_snapshots_status_updated) GROUP BY room_status",
    ),
    (
        "kpi: rooms per script",
        "SELECT script_id, COUNT(*) FROM room_snapshots GROUP BY script_id",
        "SELECT script_id, COUNT(*) FROM room_snapshots "
        "IGNORE INDEX (idx_snapshots_script) GROUP BY script_id",
    ),
    (
        "archive wall: newest first",
        "SELECT payload FROM room_archives ORDER BY archived_at DESC LIMIT 50",
        "SELECT payload FROM room_archives "
        "IGNORE INDEX (idx_archives_archived_at) ORDER BY archived_at DESC LIMIT 50",
    ),
    (
        "room detail: primary key lookup",
        "SELECT payload FROM room_snapshots "
        "WHERE room_id = (SELECT MIN(room_id) FROM room_snapshots)",
        "SELECT payload FROM room_snapshots "
        "WHERE room_id = (SELECT MIN(room_id) FROM room_snapshots)",
    ),
]

COLUMNS = ("id", "select_type", "table", "partitions", "type", "possible_keys",
           "key", "key_len", "ref", "rows", "filtered", "Extra")


def print_plan(connection, label, statement):
    rows = connection.execute(text(f"EXPLAIN {statement}")).mappings().all()
    print(f"\n  {label}")
    print(f"  SQL: {' '.join(statement.split())}")
    for row in rows:
        detail = " ".join(
            f"{name}={row.get(name)}" for name in COLUMNS if row.get(name) not in (None, "")
        )
        print(f"  {detail}")


def timed(connection, statement, runs):
    durations = []
    for _ in range(runs):
        started = time.perf_counter()
        connection.execute(text(statement)).all()
        durations.append((time.perf_counter() - started) * 1000)
    return min(durations)


def bench(engine, rows):
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS bench_room_snapshots"))
        connection.execute(
            text(
                """
                CREATE TABLE bench_room_snapshots (
                    room_id VARCHAR(64) PRIMARY KEY,
                    script_id VARCHAR(128) NOT NULL,
                    script_version VARCHAR(64) NOT NULL,
                    room_status VARCHAR(32) NOT NULL,
                    payload JSON NOT NULL,
                    updated_at DATETIME(6) NOT NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO bench_room_snapshots
                    (room_id, script_id, script_version, room_status, payload, updated_at)
                SELECT
                    CONCAT('BENCH', seq),
                    CONCAT('script_', seq % 4),
                    '1.0.0',
                    ELT(1 + seq % 3, 'waiting', 'playing', 'finished'),
                    JSON_OBJECT('id', CONCAT('BENCH', seq)),
                    DATE_ADD('2026-01-01', INTERVAL seq MINUTE)
                FROM (
                    SELECT a.N + b.N * 10 + c.N * 100 + d.N * 1000 + e.N * 10000 + 1 AS seq
                    FROM
                        (SELECT 0 N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4
                         UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) a,
                        (SELECT 0 N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4
                         UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) b,
                        (SELECT 0 N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4
                         UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) c,
                        (SELECT 0 N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4
                         UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) d,
                        (SELECT 0 N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4
                         UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) e
                ) numbers
                WHERE seq <= :rows
                """
            ),
            {"rows": rows},
        )
        connection.execute(text("ANALYZE TABLE bench_room_snapshots"))

    print(f"bench seeded rows={rows}, comparing plans with and without secondary indexes")
    sys.stdout.flush()

    indexed = {
        "idx_bench_updated_at": "updated_at",
        "idx_bench_status_updated": "room_status, updated_at",
        "idx_bench_script": "script_id, updated_at",
    }
    statements = [
        ("newest 50 rooms", "SELECT payload FROM bench_room_snapshots ORDER BY updated_at DESC LIMIT 50"),
        ("playing, newest 50", "SELECT payload FROM bench_room_snapshots WHERE room_status = 'playing' ORDER BY updated_at DESC LIMIT 50"),
        ("ids only", "SELECT room_id FROM bench_room_snapshots"),
        ("per status count", "SELECT room_status, COUNT(*) FROM bench_room_snapshots GROUP BY room_status"),
        ("recovery delta by id", "SELECT payload FROM bench_room_snapshots "
                                 "WHERE room_id IN ('BENCH1','BENCH2','BENCH3','BENCH4','BENCH5')"),
    ]

    try:
        for phase, use_index in (("no secondary index", False), ("with index", True)):
            # The DDL and the reads must not share a live transaction: a reader
            # holding the table's metadata lock makes CREATE/DROP INDEX wait
            # for lock_wait_timeout, which defaults to a day.
            with engine.begin() as writer:
                for name, columns in indexed.items():
                    present = writer.execute(
                        text(
                            "SELECT COUNT(*) FROM information_schema.statistics "
                            "WHERE table_schema = DATABASE() "
                            "AND table_name = 'bench_room_snapshots' AND index_name = :name"
                        ),
                        {"name": name},
                    ).scalar()
                    if use_index and not present:
                        writer.execute(
                            text(f"CREATE INDEX {name} ON bench_room_snapshots ({columns})")
                        )
                    elif not use_index and present:
                        writer.execute(text(f"DROP INDEX {name} ON bench_room_snapshots"))

            print(f"\n=== bench {phase} ({rows} rows) ===")
            sys.stdout.flush()
            with engine.connect() as reader:
                for label, statement in statements:
                    print_plan(reader, label, statement)
                    fastest = timed(reader, statement, 5)
                    print(f"  fastest of 5 runs: {fastest:.2f} ms")
                    sys.stdout.flush()
                reader.rollback()
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS bench_room_snapshots"))
        print("\nbench table dropped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", action="store_true", help="seed a throwaway table and time both plans")
    parser.add_argument("--rows", type=int, default=20000)
    args = parser.parse_args()

    engine = create_engine(get_storage_config()["mysql_url"], future=True)

    with engine.connect() as connection:
        version = connection.execute(text("SELECT VERSION()")).scalar()
        counts = {
            table: connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
            for table in ("room_snapshots", "room_archives")
        }
        print(f"mysql {version} snapshots={counts['room_snapshots']} archives={counts['room_archives']}")

        rows = connection.execute(
            text(
                """
                SELECT table_name AS tbl, index_name AS idx,
                       column_name AS col, non_unique AS uniq
                FROM information_schema.statistics
                WHERE table_schema = DATABASE()
                  AND table_name IN ('room_snapshots', 'room_archives')
                ORDER BY table_name, index_name, seq_in_index
                """
            )
        ).mappings().all()
        print("\nindexes:")
        for row in rows:
            unique = "UNIQUE" if row["uniq"] == 0 else "normal"
            print(f"  {row['tbl']}.{row['idx']} ({unique}) -> {row['col']}")

        print("\n=== production queries ===")
        for label, statement, baseline in QUERIES:
            print_plan(connection, f"{label} [baseline]", baseline)
            print_plan(connection, f"{label} [current]", statement)

    if args.bench:
        bench(engine, args.rows)


if __name__ == "__main__":
    main()
