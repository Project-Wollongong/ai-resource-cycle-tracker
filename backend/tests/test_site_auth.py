import base64

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import site_auth
from app.config import settings


def _app() -> TestClient:
    app = FastAPI()
    app.add_middleware(site_auth.SiteAuthMiddleware)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/stocks")
    def stocks():
        return []

    return TestClient(app)


def _basic(user: str, password: str) -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    site_auth._failures.clear()
    monkeypatch.setattr(settings, "site_username", "tracker")
    monkeypatch.setattr(settings, "site_password", "s3cret")
    yield
    site_auth._failures.clear()


def test_open_when_no_password_configured(monkeypatch):
    monkeypatch.setattr(settings, "site_password", "")
    assert _app().get("/api/stocks").status_code == 200


def test_api_requires_login_and_prompts_the_browser():
    response = _app().get("/api/stocks")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Basic")


def test_correct_credentials_pass():
    assert _app().get("/api/stocks", headers=_basic("tracker", "s3cret")).status_code == 200


def test_wrong_password_or_garbage_header_is_refused():
    client = _app()
    assert client.get("/api/stocks", headers=_basic("tracker", "nope")).status_code == 401
    assert client.get("/api/stocks", headers={"Authorization": "Basic !!!"}).status_code == 401
    assert client.get("/api/stocks", headers={"Authorization": "Bearer x"}).status_code == 401


def test_health_stays_open_for_monitors():
    assert _app().get("/api/health").status_code == 200


def test_repeated_failures_are_throttled():
    client = _app()
    for _ in range(site_auth.MAX_FAILURES):
        client.get("/api/stocks", headers=_basic("tracker", "wrong"))
    assert client.get("/api/stocks", headers=_basic("tracker", "s3cret")).status_code == 429
