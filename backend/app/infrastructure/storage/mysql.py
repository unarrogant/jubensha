import json
import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("app.storage.mysql")

# MySQL has no CREATE INDEX IF NOT EXISTS, so every index is declared here and
# created only when information_schema does not already know its name.
INDEX_DEFINITIONS: tuple[tuple[str, str, str], ...] = (
    ("room_snapshots", "idx_snapshots_updated_at", "updated_at"),
    ("room_snapshots", "idx_snapshots_status_updated", "room_status, updated_at"),
    ("room_snapshots", "idx_snapshots_script", "script_id, updated_at"),
    ("room_snapshots", "idx_snapshots_script_status", "script_id, room_status"),
    ("room_archives", "idx_archives_archived_at", "archived_at"),
    ("room_archives", "idx_archives_script_status", "script_id, room_status"),
)

SNAPSHOT_DDL = """
CREATE TABLE IF NOT EXISTS room_snapshots (
    room_id VARCHAR(64) PRIMARY KEY,
    script_id VARCHAR(128) NOT NULL,
    script_version VARCHAR(64) NOT NULL,
    room_status VARCHAR(32) NOT NULL,
    payload JSON NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    revision BIGINT NOT NULL DEFAULT 0
)
"""

# 已存在的表不会被 CREATE TABLE IF NOT EXISTS 改结构，缺的列在这里补。
COLUMN_DEFINITIONS: tuple[tuple[str, str, str], ...] = (
    ("room_snapshots", "revision", "BIGINT NOT NULL DEFAULT 0"),
    ("room_archives", "script_id", "VARCHAR(128) NULL"),
    ("room_archives", "room_status", "VARCHAR(32) NULL"),
)

ARCHIVE_DDL = """
CREATE TABLE IF NOT EXISTS room_archives (
    room_id VARCHAR(64) PRIMARY KEY,
    script_id VARCHAR(128) NOT NULL,
    room_status VARCHAR(32) NOT NULL,
    payload JSON NOT NULL,
    archive_reason VARCHAR(128) NOT NULL,
    archived_at DATETIME(6) NOT NULL
)
"""


class MysqlRoomStore:
    """Store the latest room snapshot in MySQL.

    MySQL is the durable source for recovery and history. Redis remains the
    low-latency store used by the realtime application path.
    """

    def __init__(self, database_url: str):
        try:
            from sqlalchemy import bindparam, create_engine, text
        except ImportError as error:
            raise RuntimeError(
                "启用 MySQL 前请安装 sqlalchemy 和 pymysql"
            ) from error

        self._text = text
        self._bindparam = bindparam
        self._engine = create_engine(
            database_url,
            pool_pre_ping=True,
            future=True,
        )
        try:
            self._ensure_schema()
        except Exception as error:
            raise RuntimeError(
                "MySQL 连接或初始化失败，请检查 MYSQL_URL、数据库和账号权限"
            ) from error

    def _ensure_schema(self) -> None:
        with self._engine.begin() as connection:
            connection.execute(self._text(SNAPSHOT_DDL))
            connection.execute(self._text(ARCHIVE_DDL))

            for table, column, definition in COLUMN_DEFINITIONS:
                existing = connection.execute(
                    self._text(
                        """
                        SELECT COUNT(*) FROM information_schema.columns
                        WHERE table_schema = DATABASE()
                          AND table_name = :table_name
                          AND column_name = :column_name
                        """
                    ),
                    {"table_name": table, "column_name": column},
                ).scalar()
                if existing:
                    continue

                connection.execute(
                    self._text(
                        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                    )
                )
                logger.info("mysql column added table=%s column=%s", table, column)

            # Older archives stored these values only inside the JSON payload.
            # Backfill once so status/script aggregates can use covering
            # indexes without decoding every archived room in Python.
            connection.execute(
                self._text(
                    """
                    UPDATE room_archives
                    SET script_id = COALESCE(
                            script_id,
                            JSON_UNQUOTE(JSON_EXTRACT(payload, '$.script_id'))
                        ),
                        room_status = COALESCE(
                            room_status,
                            JSON_UNQUOTE(JSON_EXTRACT(payload, '$.status')),
                            'ended'
                        )
                    WHERE script_id IS NULL OR room_status IS NULL
                    """
                )
            )

            for table, index, columns in INDEX_DEFINITIONS:
                existing = connection.execute(
                    self._text(
                        """
                        SELECT COUNT(*) FROM information_schema.statistics
                        WHERE table_schema = DATABASE()
                          AND table_name = :table_name
                          AND index_name = :index_name
                        """
                    ),
                    {"table_name": table, "index_name": index},
                ).scalar()
                if existing:
                    continue

                connection.execute(
                    self._text(f"CREATE INDEX {index} ON {table} ({columns})")
                )
                logger.info("mysql index created index=%s table=%s", index, table)

    def save(self, room: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        payload = json.dumps(room, ensure_ascii=False, default=str)

        # Redis serializes the read-modify-write, but the two write-throughs
        # that follow can still reach MySQL out of order. The revision guard
        # keeps a late-arriving older snapshot from overwriting a newer one;
        # equal revisions are plain saves and keep their last-writer-wins order.
        with self._engine.begin() as connection:
            connection.execute(
                self._text(
                    """
                    INSERT INTO room_snapshots
                        (room_id, script_id, script_version, room_status,
                         payload, updated_at, revision)
                    VALUES
                        (:room_id, :script_id, :script_version, :room_status,
                         :payload, :updated_at, :revision)
                    ON DUPLICATE KEY UPDATE
                        script_id = IF(revision <= VALUES(revision),
                                       VALUES(script_id), script_id),
                        script_version = IF(revision <= VALUES(revision),
                                            VALUES(script_version), script_version),
                        room_status = IF(revision <= VALUES(revision),
                                         VALUES(room_status), room_status),
                        payload = IF(revision <= VALUES(revision),
                                     VALUES(payload), payload),
                        updated_at = IF(revision <= VALUES(revision),
                                        VALUES(updated_at), updated_at),
                        revision = GREATEST(revision, VALUES(revision))
                    """
                ),
                {
                    "room_id": room["id"],
                    "script_id": room["script_id"],
                    "script_version": room["script_version"],
                    "room_status": room["status"],
                    "payload": payload,
                    "updated_at": now,
                    "revision": int(room.get("revision", 0)),
                },
            )

    def get(self, room_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                self._text(
                    "SELECT payload FROM room_snapshots WHERE room_id = :room_id"
                ),
                {"room_id": room_id},
            ).mappings().first()

        if row is None:
            return None

        payload = row["payload"]
        if isinstance(payload, str):
            return json.loads(payload)
        return payload

    def list_all(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text("SELECT payload FROM room_snapshots")
            ).mappings().all()

        return [self._decode(row["payload"]) for row in rows]

    def list_room_ids(self) -> list[str]:
        """Index-only scan used to diff MySQL against the Redis hot set.

        Recovery needs room ids, not the JSON blobs, so the diff can stay on
        the clustered index instead of reading every payload off disk.
        """
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text("SELECT room_id FROM room_snapshots")
            ).scalars().all()
        return list(rows)

    def get_many(self, room_ids: list[str]) -> list[dict[str, Any]]:
        if not room_ids:
            return []

        statement = self._text(
            "SELECT payload FROM room_snapshots WHERE room_id IN :room_ids"
        ).bindparams(self._bindparam("room_ids", expanding=True))

        with self._engine.connect() as connection:
            rows = connection.execute(
                statement,
                {"room_ids": list(room_ids)},
            ).mappings().all()
        return [self._decode(row["payload"]) for row in rows]

    def list_recent(
        self,
        *,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT payload, updated_at FROM room_snapshots"
        params: dict[str, Any] = {"limit": limit}
        if status:
            sql += " WHERE room_status = :status"
            params["status"] = status
        sql += " ORDER BY updated_at DESC LIMIT :limit"

        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text(sql),
                params,
            ).mappings().all()
        result = []
        for row in rows:
            room = self._decode(row["payload"])
            room["_storage_updated_at"] = row["updated_at"].isoformat()
            room["_archived"] = False
            result.append(room)
        return result

    def count_by_status(self) -> dict[str, int]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text(
                    "SELECT room_status, COUNT(*) AS total "
                    "FROM room_snapshots GROUP BY room_status"
                )
            ).mappings().all()
        return {row["room_status"]: row["total"] for row in rows}

    def count_by_script_status(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text(
                    "SELECT script_id, room_status, COUNT(*) AS total "
                    "FROM room_snapshots "
                    "GROUP BY script_id, room_status"
                )
            ).mappings().all()
        return [dict(row) for row in rows]

    @staticmethod
    def _decode(payload: Any) -> dict[str, Any]:
        return json.loads(payload) if isinstance(payload, str) else payload

    def delete(self, room_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                self._text(
                    "DELETE FROM room_snapshots WHERE room_id = :room_id"
                ),
                {"room_id": room_id},
            )

    def archive(self, room: dict[str, Any], reason: str) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        payload = json.dumps(room, ensure_ascii=False, default=str)
        with self._engine.begin() as connection:
            connection.execute(
                self._text(
                    """
                    INSERT INTO room_archives
                        (room_id, script_id, room_status, payload,
                         archive_reason, archived_at)
                    VALUES
                        (:room_id, :script_id, :room_status, :payload,
                         :archive_reason, :archived_at)
                    ON DUPLICATE KEY UPDATE
                        script_id = VALUES(script_id),
                        room_status = VALUES(room_status),
                        payload = VALUES(payload),
                        archive_reason = VALUES(archive_reason),
                        archived_at = VALUES(archived_at)
                    """
                ),
                {
                    "room_id": room["id"],
                    "script_id": room["script_id"],
                    "room_status": room.get("status", "ended"),
                    "payload": payload,
                    "archive_reason": reason,
                    "archived_at": now,
                },
            )

    def get_archive(self, room_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                self._text(
                    "SELECT payload FROM room_archives WHERE room_id = :room_id"
                ),
                {"room_id": room_id},
            ).mappings().first()
        if row is None:
            return None
        payload = row["payload"]
        return json.loads(payload) if isinstance(payload, str) else payload

    def list_archives(self, *, limit: int = 200) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text(
                    "SELECT payload, archived_at FROM room_archives "
                    "ORDER BY archived_at DESC LIMIT :limit"
                ),
                {"limit": limit},
            ).mappings().all()
        result = []
        for row in rows:
            room = self._decode(row["payload"])
            room["_storage_updated_at"] = row["archived_at"].isoformat()
            room["_archived"] = True
            result.append(room)
        return result

    def count_archives_by_status(self) -> dict[str, int]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text(
                    "SELECT room_status, COUNT(*) AS total "
                    "FROM room_archives GROUP BY room_status"
                )
            ).mappings().all()
        return {
            (row["room_status"] or "ended"): row["total"]
            for row in rows
        }

    def count_archives_by_script_status(self) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._text(
                    "SELECT script_id, room_status, COUNT(*) AS total "
                    "FROM room_archives "
                    "GROUP BY script_id, room_status"
                )
            ).mappings().all()
        return [dict(row) for row in rows if row.get("script_id")]

    def delete_archive(self, room_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                self._text(
                    "DELETE FROM room_archives WHERE room_id = :room_id"
                ),
                {"room_id": room_id},
            )
