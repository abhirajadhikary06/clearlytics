"""JSON API authentication, upload, and remote-source response tests."""
import base64
import io

import polars as pl
import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config.update(TESTING=True, API_KEY="test-key")
    return app_module.app.test_client()


def auth_headers():
    return {"Authorization": "Bearer test-key"}


def test_api_requires_authentication(client):
    response = client.post("/api/v1/upload")
    assert response.status_code == 401
    assert response.get_json()["code"] == "authentication_required"


def test_multipart_upload_returns_json_analysis(client):
    response = client.post(
        "/api/v1/upload",
        data={"data_file": (io.BytesIO(b"id,value\n1,10\n2,20\n"), "data.csv")},
        headers=auth_headers(),
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["dataset"] == {"rows": 2, "columns": 2, "filename": "data.csv"}
    assert body["preview"] == [{"id": 1, "value": 10}, {"id": 2, "value": 20}]
    assert body["columns"][0]["name"] == "id"
    assert isinstance(body["charts"], list)


def test_base64_analysis_and_preview_limit(client):
    raw = b"id,value\n1,10\n2,20\n3,30\n"
    response = client.post(
        "/api/v1/analyze",
        json={
            "file_content": base64.b64encode(raw).decode("ascii"),
            "filename": "data.csv",
            "preview_rows": 1,
            "include_charts": False,
        },
        headers={"X-API-Key": "test-key"},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["preview"] == [{"id": 1, "value": 10}]
    assert body["charts"] == []


def test_remote_source_response_does_not_echo_credentials(client, monkeypatch):
    def fake_load_source(config):
        assert config["dsn"] == "postgresql://secret"
        return pl.DataFrame({"id": [1], "value": [10]})

    monkeypatch.setattr(app_module, "load_source", fake_load_source)
    response = client.post(
        "/api/v1/analyze",
        json={
            "source": {
                "type": "postgresql",
                "dsn": "postgresql://secret",
                "query": "SELECT * FROM items",
            },
            "include_charts": False,
        },
        headers=auth_headers(),
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["source"] == {"type": "postgresql"}
    assert "secret" not in response.get_data(as_text=True)


def test_invalid_preview_limit_is_a_json_error(client):
    response = client.post(
        "/api/v1/analyze",
        json={
            "file_content": base64.b64encode(b"id,value\n1,10\n").decode("ascii"),
            "filename": "data.csv",
            "preview_rows": 101,
        },
        headers=auth_headers(),
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "invalid_analysis_options"


def test_source_discovery_contains_all_connectors(client):
    response = client.get("/api/v1/sources", headers=auth_headers())
    assert response.status_code == 200
    assert {item["type"] for item in response.get_json()["sources"]} == {
        "google_sheets",
        "postgresql",
        "s3",
    }
