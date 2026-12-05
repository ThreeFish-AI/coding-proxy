"""配置变更历史与一键回滚（#286）."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from coding.proxy.config.home import config_db_path, load_or_create_admin_token
from coding.proxy.config.importer import ensure_store_ready
from coding.proxy.config.service import ConfigService
from coding.proxy.config.store import MAX_HISTORY, ConfigStore
from coding.proxy.server.security import ADMIN_TOKEN_HEADER
from tests.test_generations_app import serving

BASE = "http://127.0.0.1:3392"


def _auth() -> dict:
    return {ADMIN_TOKEN_HEADER: load_or_create_admin_token()}


async def _put_tiers(client: AsyncClient, tiers: list[str]) -> dict:
    view = (await client.get("/api/config", headers=_auth())).json()
    resp = await client.put(
        "/api/config",
        headers=_auth(),
        json={
            "revisions": {"tiers": view["revisions"]["tiers"]},
            "sections": {"tiers": tiers},
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_history_records_changes_with_snapshot_and_rollback_restores():
    ensure_store_ready()
    async with serving() as (manager, client):
        await _put_tiers(client, ["anthropic", "zhipu", "copilot"])
        await _put_tiers(client, ["copilot", "anthropic", "zhipu"])
        resp = await client.get("/api/config/history", headers=_auth())
        assert resp.status_code == 200
        history = resp.json()["history"]
        assert [h["sections"] for h in history[:2]] == [["tiers"], ["tiers"]]
        assert history[0]["actor"] == "dashboard"
        assert "snapshot" not in history[0]  # 快照正文不进列表视图
        target = history[1]["id"]  # 回到「anthropic 在前」的那次
        entry = (
            await client.get(f"/api/config/history/{target}", headers=_auth())
        ).json()
        assert entry["diff"] == ["tiers"]
        assert entry["changes"][0]["current"] == ["copilot", "anthropic", "zhipu"]
        assert entry["changes"][0]["target"] == ["anthropic", "zhipu", "copilot"]
        assert entry["changes"][0]["editable"] is True

        resp = await client.post(
            f"/api/config/history/{target}/rollback", headers=_auth()
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["applied"] is True
        assert body["rolled_back"] == {"id": target, "mode": "after"}
        assert ConfigStore(config_db_path()).snapshot().sections["tiers"] == [
            "anthropic",
            "zhipu",
            "copilot",
        ]
        order = [t["name"] for t in (await client.get("/api/status")).json()["tiers"]]
        assert order == ["anthropic", "zhipu", "copilot"]  # 在线生效，无需重启
        # 回滚本身也是一条历史（actor 标注来源），再回到回滚前也能做到
        history = (await client.get("/api/config/history", headers=_auth())).json()[
            "history"
        ]
        assert history[0]["actor"] == f"rollback:after#{target}"
        again = await client.post(
            f"/api/config/history/{history[1]['id']}/rollback", headers=_auth()
        )
        assert again.status_code == 200
        assert ConfigStore(config_db_path()).snapshot().sections["tiers"] == [
            "copilot",
            "anthropic",
            "zhipu",
        ]
        # 与当前已无差异的条目：409
        same = await client.post(
            f"/api/config/history/{history[1]['id']}/rollback", headers=_auth()
        )
        assert same.status_code == 409


async def test_rollback_before_undoes_entry_and_resets_to_defaults():
    """mode=before 撤销该条目：回到上一条的快照；没有上一条时恢复默认（reset 覆盖）."""
    ensure_store_ready()
    async with serving() as (manager, client):
        await _put_tiers(client, ["anthropic", "zhipu", "copilot"])  # entry A
        await _put_tiers(client, ["copilot", "anthropic", "zhipu"])  # entry B（最新）
        history = (await client.get("/api/config/history", headers=_auth())).json()[
            "history"
        ]
        newest, older = history[0], history[1]
        assert newest["diff"] == [] and older["diff"] == ["tiers"]
        # 最新条目「回到此版」= 当前，409
        assert (
            await client.post(
                f"/api/config/history/{newest['id']}/rollback", headers=_auth()
            )
        ).status_code == 409
        # 撤销最新条目 → 回到 A
        resp = await client.post(
            f"/api/config/history/{newest['id']}/rollback?mode=before", headers=_auth()
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["rolled_back"] == {"id": newest["id"], "mode": "before"}
        assert ConfigStore(config_db_path()).snapshot().sections["tiers"] == [
            "anthropic",
            "zhipu",
            "copilot",
        ]
        # 撤销最早一条 → 之前没有历史 = 默认：tiers 覆盖被 reset
        resp = await client.post(
            f"/api/config/history/{older['id']}/rollback?mode=before", headers=_auth()
        )
        assert resp.status_code == 200, resp.text
        assert "tiers" not in ConfigStore(config_db_path()).snapshot().sections
        order = [t["name"] for t in (await client.get("/api/status")).json()["tiers"]]
        assert order == ["zhipu", "anthropic", "copilot"]  # 回到 vendors 默认顺序
        # 未知模式 / 不存在的条目
        assert (
            await client.post(
                f"/api/config/history/{older['id']}/rollback?mode=x", headers=_auth()
            )
        ).status_code == 409
        assert (
            await client.post("/api/config/history/999999/rollback", headers=_auth())
        ).status_code == 409


async def test_history_records_secret_changes_without_ciphertext():
    """密钥变更只记路径不记密文；只改了密钥的条目没有可回滚的 section（密钥不随回滚变化）."""
    ensure_store_ready()
    service = ConfigService()
    service.set_secret(
        "vendors.zhipu.api_key",
        {"op": "set", "value": "sk-HISTORY-SECRET-000000000000"},
    )
    rows = service.history()
    assert rows and rows[0]["secret_paths"] == ["vendors.zhipu.api_key"]
    assert (
        ConfigStore(config_db_path()).path.read_bytes().find(b"sk-HISTORY-SECRET") < 0
    )
    with pytest.raises(ValueError, match="无差异"):
        service.rollback_payload(rows[0]["id"])
    assert (
        ConfigStore(config_db_path()).snapshot().secrets["vendors.zhipu.api_key"].kind
        == "stored"
    )


async def test_history_requires_admin_token():
    ensure_store_ready()
    async with serving() as (manager, client):
        assert (await client.get("/api/config/history")).status_code == 401
        assert (
            await client.post(
                "/api/config/history/1/rollback", headers={ADMIN_TOKEN_HEADER: "x" * 43}
            )
        ).status_code == 401
        assert (
            await client.get("/api/config/history/999999", headers=_auth())
        ).status_code == 404


async def test_history_is_bounded():
    ensure_store_ready()
    service = ConfigService()
    for i in range(MAX_HISTORY + 5):
        service.set_path(
            "tiers",
            ["zhipu", "anthropic", "copilot"]
            if i % 2
            else ["anthropic", "zhipu", "copilot"],
        )
    rows = service.history()
    assert len(rows) == MAX_HISTORY
    assert rows[0]["id"] > rows[-1]["id"]  # 新 → 旧


async def test_history_entry_preview_follows_mode():
    """单条预览的 diff / changes 随 mode：after 对该条目快照，before 对更旧一条的快照（或默认）."""
    ensure_store_ready()
    async with serving() as (manager, client):
        await _put_tiers(client, ["anthropic", "zhipu", "copilot"])  # A
        await _put_tiers(client, ["copilot", "anthropic", "zhipu"])  # B（最新）
        newest = (await client.get("/api/config/history", headers=_auth())).json()[
            "history"
        ][0]
        after = (
            await client.get(f"/api/config/history/{newest['id']}", headers=_auth())
        ).json()
        assert after["diff"] == [] and after["changes"] == []
        before = (
            await client.get(
                f"/api/config/history/{newest['id']}?mode=before", headers=_auth()
            )
        ).json()
        assert before["diff"] == ["tiers"]
        assert before["changes"][0]["target"] == ["anthropic", "zhipu", "copilot"]
        assert (
            await client.get(
                f"/api/config/history/{newest['id']}?mode=x", headers=_auth()
            )
        ).status_code == 422
