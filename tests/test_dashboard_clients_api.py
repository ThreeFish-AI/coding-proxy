"""Dashboard Clients 接入 API：``GET /api/dashboard/clients`` 与 ``POST .../setup``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coding.proxy.config.home import load_or_create_admin_token
from coding.proxy.config.schema import ProxyConfig
from coding.proxy.server.app import create_app

BASE = "http://127.0.0.1:3392"


def _auth(token: str) -> dict[str, str]:
    return {"X-Coding-Proxy-Admin": token}


@pytest.fixture
def token() -> str:
    return load_or_create_admin_token()


@pytest.fixture
def client(token, strict_hosts):
    app = create_app(ProxyConfig(vendors=[{"vendor": "anthropic"}]))
    with TestClient(app, base_url=BASE) as c:
        yield c


@pytest.fixture
def pi_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    return tmp_path / "agent"


class TestClientsApi:
    def test_requires_admin_token(self, client):
        resp = client.get("/api/dashboard/clients")
        assert resp.status_code == 401
        resp = client.post("/api/dashboard/clients/pi/setup", json={})
        assert resp.status_code == 401

    def test_lists_builtin_clients_with_artifacts(self, client, token):
        resp = client.get("/api/dashboard/clients", headers=_auth(token))
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["base_url"] == BASE
        categories = {c["category"] for c in payload["clients"]}
        assert {"cc", "pi"} <= categories
        pi = next(c for c in payload["clients"] if c["category"] == "pi")
        assert pi["docs_url"].startswith("https://docs.pi.dev")
        assert "$CODING_PROXY_TOKEN" in pi["artifacts"]["models_json"]["code"]
        cc = next(c for c in payload["clients"] if c["category"] == "cc")
        assert "ANTHROPIC_BASE_URL" in cc["artifacts"]["env"]["code"]
        assert cc["file_state"] is None

    def test_unknown_category_404(self, client, token):
        resp = client.post(
            "/api/dashboard/clients/nope/setup", json={}, headers=_auth(token)
        )
        assert resp.status_code == 404

    def test_cc_has_no_file_action(self, client, token):
        resp = client.post(
            "/api/dashboard/clients/cc/setup", json={}, headers=_auth(token)
        )
        assert resp.status_code == 400

    def test_pi_setup_writes_and_reports_state(self, client, token, pi_home):
        resp = client.post(
            "/api/dashboard/clients/pi/setup", json={}, headers=_auth(token)
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["changed"] is True
        assert payload["state"]["configured"] is True
        data = json.loads((pi_home / "models.json").read_text(encoding="utf-8"))
        assert data["providers"]["anthropic"]["baseUrl"] == BASE

    def test_pi_setup_idempotent(self, client, token, pi_home):
        first = client.post(
            "/api/dashboard/clients/pi/setup", json={}, headers=_auth(token)
        )
        second = client.post(
            "/api/dashboard/clients/pi/setup", json={}, headers=_auth(token)
        )
        assert second.status_code == 200
        assert second.json()["changed"] is False
        assert first.json()["changed"] is True

    def test_pi_setup_refuses_corrupt_file(self, client, token, pi_home):
        target = pi_home / "models.json"
        target.parent.mkdir(parents=True)
        target.write_text("{broken", encoding="utf-8")
        resp = client.post(
            "/api/dashboard/clients/pi/setup", json={}, headers=_auth(token)
        )
        assert resp.status_code == 422
        assert "error" in resp.json()
        assert target.read_text(encoding="utf-8") == "{broken"
