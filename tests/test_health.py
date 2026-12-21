"""Health endpoints (skipped when no database URL is configured)."""
import os

import pytest


@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL")
def test_health_reports_database_ok():
    import app as app_module

    resp = app_module.app.test_client().get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["database"] == "ok"


def test_health_storage_classified_without_credentials():
    import app as app_module

    resp = app_module.app.test_client().get("/health/storage")
    assert resp.status_code in (200, 503)
    body = resp.get_json()
    assert body["status"] in ("ok", "error", "unconfigured")
