"""启动自动登录 _auto_login_if_needed 单元测试."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from coding.proxy.auth.store import ProviderTokens, TokenStoreManager


def _make_store(data: dict | None = None) -> TokenStoreManager:
    """构造不读写磁盘的 TokenStoreManager."""
    store = TokenStoreManager()
    store._data = data or {}
    store.load = MagicMock()  # 阻止从磁盘读取覆盖 _data
    # set/remove 写前重读磁盘（#284）：这里让「磁盘」就是内存快照本身
    store._read_disk = MagicMock(side_effect=lambda: dict(store._data))
    store.save = MagicMock()  # 阻止写磁盘
    return store


# ── loader.py 环境变量展开测试 ──────────────────────────────


def test_unexpanded_env_var_becomes_empty(tmp_path: Path):
    """未设置的环境变量 ${VAR} 展开为空字符串."""
    from coding.proxy.config.loader import load_config

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        'copilot:\n  enabled: true\n  github_token: "${NONEXISTENT_VAR_12345}"\n'
    )
    cfg = load_config(cfg_file)
    assert cfg.copilot.github_token == ""


def test_partial_env_expansion(tmp_path: Path, monkeypatch):
    """部分环境变量展开: 已设置的替换，未设置的清零."""
    monkeypatch.setenv("SET_VAR_AUTO_LOGIN_TEST", "hello")

    from coding.proxy.config.loader import load_config

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n"
        "  enabled: true\n"
        '  github_token: "${SET_VAR_AUTO_LOGIN_TEST}"\n'
        "antigravity:\n"
        '  refresh_token: "${UNSET_VAR_67890}"\n'
    )
    cfg = load_config(cfg_file)
    assert cfg.copilot.github_token == "hello"
    assert cfg.antigravity.refresh_token == ""


# ── _auto_login_if_needed 测试 ──────────────────────────────


@pytest.mark.asyncio
async def test_skip_login_when_tier_disabled(tmp_path: Path):
    """Copilot 禁用时不触发预登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: false\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login.return_value = True
    mock_prov.login.return_value = ProviderTokens(access_token="ghp_new")

    empty_store = _make_store()

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=empty_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.login.assert_not_awaited()
    mock_prov.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_skip_login_when_store_has_credentials(tmp_path: Path):
    """Store 已有有效凭证时不触发登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: true\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login = MagicMock(return_value=False)
    mock_prov.validate.return_value = True

    valid_store = _make_store({"github": {"access_token": "ghp_valid"}})

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=valid_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.login.assert_not_awaited()


@pytest.mark.asyncio
async def test_skip_when_config_has_token(tmp_path: Path, monkeypatch):
    """config.yaml 已有 github_token 时不触发登录."""
    from coding.proxy.cli import _auto_login_if_needed

    monkeypatch.setenv("GH_TOKEN_TEST_AUTO", "ghp_from_env")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n"
        "  enabled: true\n"
        '  github_token: "${GH_TOKEN_TEST_AUTO}"\n'
        "antigravity:\n"
        "  refresh_token: skip\n"
    )

    with patch(
        "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider"
    ) as mock_cls:
        await _auto_login_if_needed(cfg_file)
        mock_cls.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_login_when_no_token(tmp_path: Path):
    """Copilot 启用且无 token 时触发登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: true\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login.return_value = True
    mock_prov.login.return_value = ProviderTokens(access_token="ghp_new")

    empty_store = _make_store()

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=empty_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.login.assert_awaited_once()
    mock_prov.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_validate_stale_token_triggers_login(tmp_path: Path):
    """Store 中有 token 但验证失败时触发重新登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: true\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login = MagicMock(return_value=False)  # 同步方法需用 MagicMock
    mock_prov.validate.return_value = False
    mock_prov.login.return_value = ProviderTokens(access_token="ghp_fresh")

    stale_store = _make_store({"github": {"access_token": "ghp_stale"}})

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=stale_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.validate.assert_awaited_once()
    mock_prov.login.assert_awaited_once()


@pytest.mark.asyncio
async def test_skip_login_when_token_valid(tmp_path: Path):
    """Store 中有 token 且验证通过时不触发登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: true\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login = MagicMock(return_value=False)  # 同步方法需用 MagicMock
    mock_prov.validate.return_value = True

    valid_store = _make_store({"github": {"access_token": "ghp_valid"}})

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=valid_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.login.assert_not_awaited()
    mock_prov.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_network_failure_does_not_block_startup(tmp_path: Path):
    """validate() 网络异常时不阻塞启动，跳过登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: true\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login = MagicMock(return_value=False)  # 同步方法需用 MagicMock
    mock_prov.validate.side_effect = ConnectionError("no network")

    store = _make_store({"github": {"access_token": "ghp_maybe_valid"}})

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.login.assert_not_awaited()


@pytest.mark.asyncio
async def test_login_failure_closes_provider(tmp_path: Path):
    """登录失败时仍正确关闭 provider."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  enabled: true\nantigravity:\n  refresh_token: skip\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login.return_value = True
    mock_prov.login.side_effect = RuntimeError("device flow timeout")

    store = _make_store()

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_antigravity_trigger_login_when_no_refresh_token(tmp_path: Path):
    """Antigravity 无 refresh_token 时触发登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  github_token: skip\nantigravity:\n  enabled: true\n"
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login.return_value = True
    mock_prov.login.return_value = ProviderTokens(
        access_token="goog_access",
        refresh_token="goog_refresh",
    )

    empty_store = _make_store()

    with (
        patch(
            "coding.proxy.auth.providers.google.GoogleOAuthProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=empty_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.login.assert_awaited_once()
    mock_prov.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_antigravity_refresh_expired_access_token_before_login(tmp_path: Path):
    """Antigravity access_token 过期但有 refresh_token 时优先静默刷新."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  github_token: skip\nantigravity:\n  enabled: true\n"
    )

    expired_store = _make_store(
        {
            "google": {
                "access_token": "goog_old",
                "refresh_token": "goog_refresh",
                "expires_at": 1,
            },
        }
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login = MagicMock(return_value=False)
    mock_prov.refresh.return_value = ProviderTokens(
        access_token="goog_new",
        refresh_token="goog_refresh",
        expires_at=9999999999,
    )

    with (
        patch(
            "coding.proxy.auth.providers.google.GoogleOAuthProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=expired_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.refresh.assert_awaited_once()
    mock_prov.login.assert_not_awaited()
    assert expired_store._data["google"]["access_token"] == "goog_new"


@pytest.mark.asyncio
async def test_antigravity_refresh_failure_falls_back_to_login(tmp_path: Path):
    """Antigravity 静默刷新失败时回退到交互登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "copilot:\n  github_token: skip\nantigravity:\n  enabled: true\n"
    )

    expired_store = _make_store(
        {
            "google": {
                "access_token": "goog_old",
                "refresh_token": "goog_refresh",
                "expires_at": 1,
            },
        }
    )

    mock_prov = AsyncMock()
    mock_prov.needs_login = MagicMock(return_value=False)
    mock_prov.refresh.side_effect = RuntimeError("invalid_grant")
    mock_prov.login.return_value = ProviderTokens(
        access_token="goog_login",
        refresh_token="goog_new_refresh",
    )

    with (
        patch(
            "coding.proxy.auth.providers.google.GoogleOAuthProvider",
            return_value=mock_prov,
        ),
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=expired_store),
    ):
        await _auto_login_if_needed(cfg_file)

    mock_prov.refresh.assert_awaited_once()
    mock_prov.login.assert_awaited_once()
    assert expired_store._data["google"]["access_token"] == "goog_login"


def test_build_token_store_uses_configured_path(tmp_path: Path):
    """CLI token store 路径与配置保持一致."""
    from coding.proxy.cli import _build_token_store

    cfg_file = tmp_path / "config.yaml"
    store_path = tmp_path / "nested" / "tokens.json"
    cfg_file.write_text(f'auth:\n  token_store_path: "{store_path}"\n')

    _, store = _build_token_store(cfg_file)

    assert store._path == store_path


# ── GitHub 浏览器自动打开测试 ─────────────────────────────────


@pytest.mark.asyncio
async def test_github_login_opens_browser():
    """GitHub Device Flow 登录时自动打开浏览器."""
    from coding.proxy.auth.providers.github import GitHubDeviceFlowProvider

    prov = GitHubDeviceFlowProvider()

    mock_resp_device = MagicMock()
    mock_resp_device.json.return_value = {
        "user_code": "ABCD-1234",
        "verification_uri": "https://github.com/login/device",
        "verification_uri_complete": "https://github.com/login/device?user_code=ABCD-1234",
        "device_code": "dc_test",
        "interval": 0,
    }
    mock_resp_device.raise_for_status = MagicMock()

    mock_resp_token = MagicMock()
    mock_resp_token.json.return_value = {
        "access_token": "ghp_test_tok",
        "token_type": "bearer",
    }

    call_count = 0
    device_call_data = {}

    async def _mock_post(url, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            device_call_data.update(kwargs.get("data", {}))
            return mock_resp_device
        return mock_resp_token

    prov._http.post = _mock_post  # type: ignore[method-assign]

    with patch("coding.proxy.auth.providers.github.webbrowser") as mock_wb:
        tokens = await prov.login()

    mock_wb.open.assert_called_once_with(
        "https://github.com/login/device?user_code=ABCD-1234"
    )
    assert device_call_data["scope"] == "read:user user:email repo workflow"
    assert tokens.access_token == "ghp_test_tok"
    await prov.close()


@pytest.mark.asyncio
async def test_github_login_fallback_without_complete_uri():
    """无 verification_uri_complete 时回退到 verification_uri."""
    from coding.proxy.auth.providers.github import GitHubDeviceFlowProvider

    prov = GitHubDeviceFlowProvider()

    mock_resp_device = MagicMock()
    mock_resp_device.json.return_value = {
        "user_code": "ABCD-1234",
        "verification_uri": "https://github.com/login/device",
        # 注意: 无 verification_uri_complete
        "device_code": "dc_test",
        "interval": 0,
    }
    mock_resp_device.raise_for_status = MagicMock()

    mock_resp_token = MagicMock()
    mock_resp_token.json.return_value = {
        "access_token": "ghp_fallback",
        "token_type": "bearer",
    }

    call_count = 0

    async def _mock_post(url, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return mock_resp_device
        return mock_resp_token

    prov._http.post = _mock_post  # type: ignore[method-assign]

    with patch("coding.proxy.auth.providers.github.webbrowser") as mock_wb:
        tokens = await prov.login()

    mock_wb.open.assert_called_once_with("https://github.com/login/device")
    assert tokens.access_token == "ghp_fallback"
    await prov.close()


# ── vendors 列表格式 / 托管启动（#282） ─────────────────────────────


@pytest.mark.asyncio
async def test_vendors_list_format_triggers_login(tmp_path: Path):
    """vendors 列表格式（非 legacy flat）下，启用的 copilot / antigravity 无凭证时同样触发登录."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "vendors:\n"
        "  - vendor: copilot\n"
        "    enabled: true\n"
        "  - vendor: antigravity\n"
        "    enabled: true\n"
    )

    gh = AsyncMock()
    gh.needs_login.return_value = True
    gh.login.return_value = ProviderTokens(access_token="ghp_new")
    google = AsyncMock()
    google.needs_login.return_value = True
    google.login.return_value = ProviderTokens(
        access_token="goog_access", refresh_token="goog_refresh"
    )
    store = _make_store()

    with (
        patch(
            "coding.proxy.auth.providers.github.GitHubDeviceFlowProvider",
            return_value=gh,
        ),
        patch(
            "coding.proxy.auth.providers.google.GoogleOAuthProvider",
            return_value=google,
        ) as google_cls,
        patch("coding.proxy.auth.store.TokenStoreManager", return_value=store),
    ):
        await _auto_login_if_needed(cfg_file)

    gh.login.assert_awaited_once()
    google.login.assert_awaited_once()
    assert store._data["github"]["access_token"] == "ghp_new"
    assert store._data["google"]["refresh_token"] == "goog_refresh"
    # antigravity 条目未配 client_id/secret → 回退 auth 段的公开凭据
    kwargs = google_cls.call_args.kwargs
    assert kwargs["client_id"] and kwargs["client_secret"]


@pytest.mark.asyncio
async def test_vendors_list_skips_when_secret_configured(tmp_path: Path):
    """vendors 条目自带凭证时不触发 OAuth（与 legacy 字段口径一致）."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "vendors:\n"
        "  - vendor: copilot\n"
        "    enabled: true\n"
        "    github_token: ghp_from_config\n"
        "  - vendor: antigravity\n"
        "    enabled: true\n"
        "    refresh_token: rt_from_config\n"
    )
    with (
        patch("coding.proxy.auth.providers.github.GitHubDeviceFlowProvider") as gh_cls,
        patch("coding.proxy.auth.providers.google.GoogleOAuthProvider") as google_cls,
    ):
        await _auto_login_if_needed(cfg_file)
    gh_cls.assert_not_called()
    google_cls.assert_not_called()


@pytest.mark.asyncio
async def test_non_interactive_startup_skips_login(tmp_path: Path):
    """stdin 非 TTY（托管启动）：整体跳过自动登录，不构造 provider、不写 store."""
    from coding.proxy.cli import _auto_login_if_needed

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("vendors:\n  - vendor: copilot\n    enabled: true\n")
    with (
        patch("coding.proxy.auth.providers.github.GitHubDeviceFlowProvider") as gh_cls,
        patch("coding.proxy.cli.auth_commands._build_token_store") as build,
    ):
        await _auto_login_if_needed(cfg_file, interactive=False)
    gh_cls.assert_not_called()
    build.assert_not_called()


# ── tokens.json 原子写与多进程合并（#284） ─────────────────────────


def test_token_store_set_merges_disk_updates(tmp_path: Path):
    """server 持有过期快照时 set() 不得把 CLI 写入的其他 provider 覆盖回旧值."""
    from coding.proxy.auth.store import TokenStoreManager

    path = tmp_path / "tokens.json"
    server = TokenStoreManager(store_path=path)
    server.load()  # 空文件

    cli = TokenStoreManager(store_path=path)
    cli.set("github", ProviderTokens(access_token="ghp_cli_new"))

    # server 对 google 做 reauth：github 必须保留 CLI 写入的新值
    server.set("google", ProviderTokens(access_token="a", refresh_token="r"))
    disk = json.loads(path.read_text())
    assert disk["github"]["access_token"] == "ghp_cli_new"
    assert disk["google"]["refresh_token"] == "r"
    assert server.get("github").access_token == "ghp_cli_new"


def test_token_store_remove_respects_disk_deletion(tmp_path: Path):
    """磁盘上已被其他进程登出的 provider，remove() 不再凭内存快照写回。"""
    from coding.proxy.auth.store import TokenStoreManager

    path = tmp_path / "tokens.json"
    store = TokenStoreManager(store_path=path)
    store.set("github", ProviderTokens(access_token="ghp"))
    store.set("google", ProviderTokens(access_token="g"))
    # 另一进程登出 github
    other = json.loads(path.read_text())
    other.pop("github")
    path.write_text(json.dumps(other))
    store.remove("github")
    assert set(json.loads(path.read_text())) == {"google"}


def test_token_store_file_mode_0600_and_atomic(tmp_path: Path, monkeypatch):
    """落盘文件 0600，且经 os.replace 原子替换（不残留临时文件）。"""
    import os
    import stat

    from coding.proxy.auth.store import TokenStoreManager

    path = tmp_path / "nested" / "tokens.json"
    store = TokenStoreManager(store_path=path)
    replaced: list[tuple[str, str]] = []
    real_replace = os.replace
    monkeypatch.setattr(
        os,
        "replace",
        lambda a, b: (replaced.append((str(a), str(b))), real_replace(a, b)),
    )
    store.set("github", ProviderTokens(access_token="ghp"))
    assert replaced and replaced[0][1] == str(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["tokens.json"]
