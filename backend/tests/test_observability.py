import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.observability import (
    Histogram,
    MetricsRegistry,
    RequestContextMiddleware,
    configure_logging,
    metrics,
    timed,
)


def test_histogram_reports_exact_quantiles_of_retained_window():
    histogram = Histogram()
    for value in range(1, 101):
        histogram.observe(float(value), is_error=value % 10 == 0)

    assert histogram.count == 100
    assert histogram.errors == 10
    assert histogram.quantile(0.50) == 50
    assert histogram.quantile(0.95) == 95
    assert histogram.quantile(0.99) == 99


def test_histogram_caps_samples_so_memory_stays_bounded():
    histogram = Histogram()
    for value in range(5000):
        histogram.observe(float(value % 7), is_error=False)

    assert histogram.count == 5000
    assert len(histogram._samples) == 4096


def test_timed_records_duration_and_failure(monkeypatch):
    import app.infrastructure.observability as observability

    registry = MetricsRegistry()
    monkeypatch.setattr(observability, "metrics", registry)

    with timed("storage", "redis.save"):
        pass

    with pytest.raises(RuntimeError):
        with timed("storage", "mysql.save"):
            raise RuntimeError("boom")

    snapshot = registry.snapshot()["families"]["storage"]
    assert snapshot["redis.save"]["count"] == 1
    assert snapshot["redis.save"]["errors"] == 0
    assert snapshot["mysql.save"]["count"] == 1
    assert snapshot["mysql.save"]["errors"] == 1


def _client():
    # FastAPI, not bare Starlette: the metrics label comes from the route
    # template FastAPI writes into the ASGI scope.
    app = FastAPI()

    @app.get("/api/rooms/{room_id}")
    async def room(room_id: str):
        return {"ok": True}

    @app.get("/api/boom")
    async def broken():
        raise RuntimeError("handler failed")

    app.add_middleware(RequestContextMiddleware)
    metrics.reset()
    return TestClient(app, raise_server_exceptions=False)


def test_middleware_issues_a_request_id_and_labels_the_matched_route():
    client = _client()

    response = client.get("/api/rooms/AB16ABC5")

    assert response.status_code == 200
    issued = response.headers["x-request-id"]
    assert len(issued) == 12
    label = next(iter(metrics.snapshot()["families"]["http"]))
    assert label == "GET /api/rooms/{room_id}"


def test_middleware_reuses_the_callers_request_id():
    client = _client()

    response = client.get("/api/rooms/AB16ABC5", headers={"X-Request-Id": "trace-42"})

    assert response.headers["x-request-id"] == "trace-42"


def test_unmatched_paths_collapse_into_one_label():
    client = _client()

    for path in ("/api/nope", "/api/also-not-here", "/api/rooms/1/2/3"):
        assert client.get(path).status_code == 404

    assert set(metrics.snapshot()["families"]["http"]) == {"GET unmatched"}


def test_log_line_of_a_finished_request_carries_the_request_id(caplog):
    configure_logging()
    client = _client()

    with caplog.at_level(logging.INFO, logger="app.http"):
        client.get("/api/rooms/AB16ABC5", headers={"X-Request-Id": "trace-77"})

    assert [record.request_id for record in caplog.records][-1] == "trace-77"


def test_middleware_counts_a_server_error_once():
    client = _client()

    response = client.get("/api/boom")

    assert response.status_code == 500
    family = metrics.snapshot()["families"]["http"]
    entry = family["GET /api/boom"]
    assert entry["count"] == 1
    assert entry["errors"] == 1
