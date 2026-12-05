"""运行时调整写穿到 config.db（#285）：Overview 拖拽排序 / 并行度内联编辑重启不丢."""

from __future__ import annotations

from httpx import AsyncClient

from coding.proxy.config.home import config_db_path, load_or_create_admin_token
from coding.proxy.config.importer import ensure_store_ready
from coding.proxy.config.store import ConfigStore
from coding.proxy.server.security import ADMIN_TOKEN_HEADER
from tests.test_generations_app import (
    DEFAULT_ORDER,
    _status_order,
    serving,
)


async def _config_view(client: AsyncClient) -> dict:
    resp = await client.get(
        "/api/config", headers={ADMIN_TOKEN_HEADER: load_or_create_admin_token()}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_tier_order_write_through_persists_without_generation_swap():
    ensure_store_ready()
    async with serving() as (manager, client):
        assert await _status_order(client) == DEFAULT_ORDER
        old_app = manager.current_app
        order = ["anthropic", "zhipu", "copilot"]

        resp = await client.put("/api/tier-order", json={"vendors": order})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True and body["tier_order"] == order
        assert body["persisted"] is True, body

        # 运行时已重排且未换代（熔断器 / 配额守卫运行态保留）
        assert manager.current_app is old_app
        assert await _status_order(client) == order
        # 存储里的 tiers 与运行中一致
        snap = ConfigStore(config_db_path()).snapshot()
        assert snap.sections.get("tiers") == order
        assert manager.running_revisions["tiers"] == snap.revision("tiers")
        # Config 页不再提示「已保存但尚未生效」
        view = await _config_view(client)
        assert view["values"]["tiers"] == order or view["running"]["tiers"] == order
        assert view["running"]["boot_revisions"]["tiers"] == view["revisions"]["tiers"]
        # 运行中的配置对象与存储物化值对齐：之后空保存不会被误判需换代
        cfg = manager.current_app.state.config
        assert list(cfg.tiers or []) == order
        resp = await client.put(
            "/api/config",
            headers={ADMIN_TOKEN_HEADER: load_or_create_admin_token()},
            json={},
        )
        assert resp.json()["applied"] is True
        assert manager.current_app is old_app, "无实质变化的保存不应换代"


async def test_tier_order_invalid_names_do_not_touch_store():
    ensure_store_ready()
    async with serving() as (manager, client):
        before = ConfigStore(config_db_path()).snapshot()
        resp = await client.put(
            "/api/tier-order", json={"vendors": ["zhipu", "anthropic"]}
        )
        assert resp.status_code == 400
        resp = await client.put(
            "/api/tier-order", json={"vendors": ["nope", *DEFAULT_ORDER]}
        )
        assert resp.status_code == 400
        after = ConfigStore(config_db_path()).snapshot()
        assert after.sections == before.sections and after.revisions == before.revisions
        assert await _status_order(client) == DEFAULT_ORDER


async def test_reset_reorder_also_write_through():
    ensure_store_ready()
    async with serving() as (manager, client):
        resp = await client.post(
            "/api/reset", json={"vendors": ["copilot", "zhipu", "anthropic"]}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["persisted"] is True
        assert ConfigStore(config_db_path()).snapshot().sections.get("tiers") == [
            "copilot",
            "zhipu",
            "anthropic",
        ]
        # 单个 vendor 提升同样落库（promote 语义展开为完整顺序）
        resp = await client.post("/api/reset", json={"vendors": ["anthropic"]})
        assert resp.json()["persisted"] is True
        assert ConfigStore(config_db_path()).snapshot().sections.get("tiers") == [
            "anthropic",
            "copilot",
            "zhipu",
        ]
        # 无 body 的纯复位不写库
        rev = ConfigStore(config_db_path()).snapshot().revision("tiers")
        resp = await client.post("/api/reset")
        assert resp.status_code == 200 and "persisted" not in resp.json()
        assert ConfigStore(config_db_path()).snapshot().revision("tiers") == rev


async def test_concurrency_write_through_persists_to_vendors_section():
    ensure_store_ready()
    async with serving() as (manager, client):
        resp = await client.put(
            "/api/concurrency", json={"tier": "zhipu", "model": "glm-5.4", "limit": 7}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True and body["persisted"] is True, body
        snap = ConfigStore(config_db_path()).snapshot()
        # 存储形态：vendors 按 vendor 类型整 dict（minimize_override 只留与默认的 diff）
        assert (
            snap.sections["vendors"]["zhipu"]["concurrency"]["models"]["glm-5.4"] == 7
        )
        assert manager.running_revisions["vendors"] == snap.revision("vendors")
        # 再改一次：合并而非覆盖
        resp = await client.put(
            "/api/concurrency", json={"tier": "zhipu", "model": "glm-5.3", "limit": 2}
        )
        assert resp.status_code == 200
        vendors = ConfigStore(config_db_path()).snapshot().sections["vendors"]
        assert vendors["zhipu"]["concurrency"]["models"] == {"glm-5.4": 7, "glm-5.3": 2}
        # zhipu 其它字段的覆盖原样保留
        assert vendors["zhipu"]["enabled"] is True
        # Config 页无「尚未生效」提示
        view = await _config_view(client)
        assert (
            view["running"]["boot_revisions"]["vendors"] == view["revisions"]["vendors"]
        )
        # 已存密钥不受写穿影响（secret 表不变）
        resp = await client.put(
            "/api/concurrency", json={"tier": "zhipu", "model": "glm-5.4", "limit": 9}
        )
        assert resp.status_code == 200
        assert "sk-" not in str(ConfigStore(config_db_path()).snapshot().sections)


async def test_write_through_falls_back_when_store_missing(monkeypatch):
    """config.db 未初始化（defaults 模式）时退回只改内存，并说明原因."""
    from coding.proxy.server import runtime_config

    monkeypatch.setattr(runtime_config, "_service_for", lambda app: None)
    ensure_store_ready()
    async with serving() as (manager, client):
        resp = await client.put(
            "/api/tier-order", json={"vendors": ["anthropic", "zhipu", "copilot"]}
        )
        assert resp.status_code == 200
        assert resp.json()["persisted"] is False
        assert await _status_order(client) == ["anthropic", "zhipu", "copilot"]
        resp = await client.put(
            "/api/concurrency", json={"tier": "zhipu", "model": "glm-5.4", "limit": 5}
        )
        assert resp.status_code == 200 and resp.json()["persisted"] is False
