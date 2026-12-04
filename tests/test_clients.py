"""客户端接入注册表（clients.py）单测：UA 识别、接入产物、PI models.json 写入."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coding.proxy.clients import (
    DEFAULT_CATEGORY,
    PiSetupError,
    build_client_artifacts,
    get_client_descriptor,
    identify_client_category,
    list_client_descriptors,
    pi_models_json_path,
    pi_setup_state,
    write_pi_models_json,
)


class TestIdentifyClientCategory:
    def test_claude_code_ua(self):
        headers = {"user-agent": "claude-cli/2.1.325 (external, cli)"}
        assert identify_client_category(headers) == "cc"

    def test_pi_ua(self):
        headers = {"User-Agent": "pi/0.0.87 (darwin; node/24.1.0; arm64)"}
        assert identify_client_category(headers) == "pi"

    def test_ua_prefix_case_insensitive(self):
        headers = {"User-Agent": "PI/1.0 x"}
        assert identify_client_category(headers) == "pi"

    def test_unknown_ua_falls_back_to_cc(self):
        assert identify_client_category({"user-agent": "curl/8.0"}) == DEFAULT_CATEGORY

    def test_missing_ua_falls_back_to_cc(self):
        assert identify_client_category({}) == DEFAULT_CATEGORY

    def test_partial_prefix_does_not_match(self):
        headers = {"user-agent": "apline/1.0"}  # 含 "pi/" 子串但非前缀
        assert identify_client_category(headers) == DEFAULT_CATEGORY


class TestDescriptorsAndArtifacts:
    def test_builtin_categories(self):
        assert {d.category for d in list_client_descriptors()} >= {"cc", "pi"}

    def test_unknown_category_has_no_artifacts(self):
        assert build_client_artifacts("nope", "http://127.0.0.1:3392") == {}
        assert get_client_descriptor("nope") is None

    def test_claude_code_artifacts_point_to_base_url(self):
        arts = build_client_artifacts("cc", "http://127.0.0.1:3392")
        assert (
            'export ANTHROPIC_BASE_URL="http://127.0.0.1:3392"' in arts["env"]["code"]
        )

    def test_pi_artifacts_contain_session_affinity_compat(self):
        arts = build_client_artifacts("pi", "http://127.0.0.1:3392")
        payload = json.loads(arts["models_json"]["code"])
        provider = payload["providers"]["anthropic"]
        assert provider["baseUrl"] == "http://127.0.0.1:3392"
        assert provider["apiKey"] == "$CODING_PROXY_TOKEN"
        assert provider["compat"]["sendSessionAffinityHeaders"] is True
        assert provider["compat"]["sessionAffinityFormat"] == "openrouter"
        # baseUrl 不带 /v1：Anthropic SDK 自行拼接 /v1/messages
        assert not provider["baseUrl"].rstrip("/").endswith("/v1")


class TestCanonicalIntegration:
    def test_canonical_request_carries_client_category(self):
        from coding.proxy.compat.canonical import build_canonical_request

        pi = build_canonical_request(
            {"model": "claude-sonnet-5"}, {"user-agent": "pi/0.0.87 (darwin)"}
        )
        cc = build_canonical_request(
            {"model": "claude-sonnet-5"},
            {"user-agent": "claude-cli/2.1.325 (external, cli)"},
        )
        fallback = build_canonical_request(
            {"model": "claude-sonnet-5"}, {"user-agent": "curl/8.0"}
        )
        assert pi.client_category == "pi"
        assert cc.client_category == "cc"
        assert fallback.client_category == "cc"


@pytest.fixture()
def pi_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    return tmp_path / "agent"


class TestPiModelsJsonWrite:
    def test_creates_full_file_when_missing(self, pi_home: Path):
        result = write_pi_models_json("http://127.0.0.1:3392")
        assert result["changed"] is True
        data = json.loads(pi_models_json_path().read_text(encoding="utf-8"))
        assert data["providers"]["anthropic"]["baseUrl"] == "http://127.0.0.1:3392"

    def test_idempotent_second_write(self, pi_home: Path):
        write_pi_models_json("http://127.0.0.1:3392")
        result = write_pi_models_json("http://127.0.0.1:3392")
        assert result["changed"] is False
        assert "backup" not in result

    def test_merge_preserves_existing_content(self, pi_home: Path):
        path = pi_models_json_path()
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "providers": {
                        "anthropic": {
                            "models": [{"id": "claude-sonnet-5"}],
                            "baseUrl": "https://api.anthropic.com",
                        },
                        "openai": {"baseUrl": "https://api.openai.com/v1"},
                    }
                }
            ),
            encoding="utf-8",
        )
        write_pi_models_json("http://127.0.0.1:3392")
        data = json.loads(path.read_text(encoding="utf-8"))
        anthropic = data["providers"]["anthropic"]
        assert anthropic["baseUrl"] == "http://127.0.0.1:3392"
        assert anthropic["models"] == [{"id": "claude-sonnet-5"}]
        assert data["providers"]["openai"]["baseUrl"] == "https://api.openai.com/v1"

    def test_backup_created_on_change(self, pi_home: Path):
        path = pi_models_json_path()
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
        result = write_pi_models_json("http://127.0.0.1:3392")
        assert result["changed"] is True
        backup = Path(result["backup"])
        assert backup.is_file()
        assert json.loads(backup.read_text(encoding="utf-8")) == {}

    def test_corrupt_file_refused(self, pi_home: Path):
        path = pi_models_json_path()
        path.parent.mkdir(parents=True)
        path.write_text("{broken", encoding="utf-8")
        with pytest.raises(PiSetupError):
            write_pi_models_json("http://127.0.0.1:3392")
        assert path.read_text(encoding="utf-8") == "{broken"

    def test_non_object_root_refused(self, pi_home: Path):
        path = pi_models_json_path()
        path.parent.mkdir(parents=True)
        path.write_text("[]", encoding="utf-8")
        with pytest.raises(PiSetupError):
            write_pi_models_json("http://127.0.0.1:3392")

    def test_state_reports_configuration(self, pi_home: Path):
        base = "http://127.0.0.1:3392"
        state = pi_setup_state(base)
        assert state["exists"] is False and state["configured"] is False
        write_pi_models_json(base)
        state = pi_setup_state(base)
        assert state["configured"] is True
        assert state["current_base_url"] == base

    def test_state_reports_other_base_url_as_unconfigured(self, pi_home: Path):
        path = pi_models_json_path()
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {"providers": {"anthropic": {"baseUrl": "https://api.anthropic.com"}}}
            ),
            encoding="utf-8",
        )
        state = pi_setup_state("http://127.0.0.1:3392")
        assert state["configured"] is False
        assert state["current_base_url"] == "https://api.anthropic.com"
