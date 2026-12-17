from app.infrastructure.repositories.room import RoomRepository


class FakeMysqlStore:
    def __init__(self):
        self.calls = []

    def list_recent(self, *, status=None, limit=50):
        self.calls.append(("recent", status, limit))
        return [
            {
                "id": "ACTIVE",
                "status": status or "playing",
                "_storage_updated_at": "2026-01-03T00:00:00",
            }
        ]

    def list_archives(self, *, limit=50):
        self.calls.append(("archives", limit))
        return [
            {
                "id": "ARCHIVED",
                "status": "ended",
                "_storage_updated_at": "2026-01-02T00:00:00",
            }
        ]

    def count_by_status(self):
        return {"waiting": 2, "playing": 3}

    def count_archives_by_status(self):
        return {"ended": 7}

    def count_by_script_status(self):
        return [
            {"script_id": "macbeth", "room_status": "playing", "total": 3},
            {"script_id": "macbeth", "room_status": "waiting", "total": 2},
        ]

    def count_archives_by_script_status(self):
        return [
            {"script_id": "macbeth", "room_status": "ended", "total": 4},
            {"script_id": "nian-beast", "room_status": "ended", "total": 3},
        ]


def make_repository():
    repository = RoomRepository.__new__(RoomRepository)
    repository._mysql_store = FakeMysqlStore()
    return repository


def test_admin_room_page_uses_status_limit_and_skips_archives_for_waiting():
    repository = make_repository()

    rooms = repository.list_admin_rooms(status="waiting", limit=50)

    assert [room["id"] for room in rooms] == ["ACTIVE"]
    assert repository._mysql_store.calls == [("recent", "waiting", 50)]


def test_admin_room_page_merges_indexed_active_and_archive_results():
    repository = make_repository()

    rooms = repository.list_admin_rooms(status=None, limit=50)

    assert [room["id"] for room in rooms] == ["ACTIVE", "ARCHIVED"]
    assert repository._mysql_store.calls == [
        ("recent", None, 50),
        ("archives", 50),
    ]


def test_admin_overview_merges_snapshot_and_archive_aggregates():
    repository = make_repository()

    overview = repository.admin_overview_counts()

    assert overview["total_rooms"] == 12
    assert overview["status_counts"] == {
        "waiting": 2,
        "playing": 3,
        "ended": 7,
    }
    assert overview["script_counts"] == [
        {
            "script_id": "macbeth",
            "total": 9,
            "waiting": 2,
            "playing": 3,
            "ended": 4,
        },
        {
            "script_id": "nian-beast",
            "total": 3,
            "waiting": 0,
            "playing": 0,
            "ended": 3,
        },
    ]
