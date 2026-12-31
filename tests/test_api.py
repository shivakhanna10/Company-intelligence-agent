"""API endpoint and authentication tests."""

import os

# Ensure unit tests never connect to a real DATABASE_URL from a local .env file.
os.environ["DATABASE_URL"] = ""

from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.database import Database  # noqa: E402
from app.main import create_app  # noqa: E402


def _make_client(tmp_path, api_key: str = ""):
    settings = Settings(
        database_url="",
        sqlite_path=str(tmp_path / "api.db"),
        enable_scheduler=False,
        pipeline_api_key=api_key,
    )
    db = Database(sqlite_path=settings.sqlite_path)
    app = create_app(settings=settings, db=db)
    return TestClient(app), db


def test_health_and_config(tmp_path):
    client, _ = _make_client(tmp_path, api_key="secret123")
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    cfg = client.get("/api/config")
    assert cfg.status_code == 200
    body = cfg.json()
    assert body["requires_api_key"] is True
    assert "secret123" not in str(body)


def test_companies_and_detail_endpoints(tmp_path):
    client, db = _make_client(tmp_path)
    c = db.upsert_company("TestCo", "https://testco.ai")
    db.upsert_verdict(
        c["id"],
        {
            "fit_call": "Possible Fit",
            "confidence": 52,
            "confidence_label": "medium",
            "reasoning": "Only one signal succeeded.",
            "evidence": [],
            "follow_up_question": "Who are your customers?",
            "signals_used": 1,
            "llm_model": "test",
        },
    )

    resp = client.get("/api/companies")
    assert resp.status_code == 200
    assert resp.json()["count"] == 1

    filtered = client.get("/api/companies?fit=Strong+Fit")
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 0

    detail = client.get(f"/api/companies/{c['id']}")
    assert detail.status_code == 200
    assert detail.json()["name"] == "TestCo"

    missing = client.get("/api/companies/99999")
    assert missing.status_code == 404


def test_run_endpoint_enforces_api_key(tmp_path, monkeypatch):
    client, _ = _make_client(tmp_path, api_key="my-secret-key")
    monkeypatch.setattr(
        "app.main.run_pipeline",
        lambda **_kwargs: {"run_id": 1, "status": "completed", "companies_processed": 0},
    )

    unauthorized = client.post("/api/run", json={"force": False})
    assert unauthorized.status_code == 401

    wrong_key = client.post("/api/run", headers={"X-API-Key": "wrong"}, json={"force": False})
    assert wrong_key.status_code == 401

    authorized = client.post(
        "/api/run",
        headers={"X-API-Key": "my-secret-key"},
        json={"force": False, "trigger_source": "github_action"},
    )
    assert authorized.status_code == 200
    assert authorized.json()["status"] == "completed"

