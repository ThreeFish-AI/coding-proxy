"""运行时调整写穿到 config.db（#285）— 不做 generation 热切换.

Overview 拖拽排序（``PUT /api/tier-order`` / ``POST /api/reset`` 带 vendors）与 Model
Calling 并行度内联编辑（``PUT /api/concurrency``）此前只改内存，重启即丢；Config 页只能
靠「使用运行中顺序」按钮手工对齐。现在同一入口把值写进 ``tiers`` / ``vendors`` section，
两个入口共享 config.db 这一事实源。

写穿刻意不走 ``PUT /api/config`` 的「preflight → activate」路径：热切换会重置熔断器 /
限流冷却 / 配额守卫运行态，而拖拽排序的契约正是保留当日用量统计。运行时已经按新值
工作，所以只需：① 持久化；② 把本次提交的 revision 记为 ``running_revisions``（Config 页
不再提示「已保存但尚未生效」）；③ 让运行中的 ``ProxyConfig`` 对象与新值一致（后续无实质
变化的保存能被 ``_up_to_date`` 识别为已生效，不触发无谓换代）。

不可写的部署（legacy 只读、config.db 未初始化、存储暂时不可用）退回「只改内存」的
原行为，调用方据返回值告知 UI。
"""

from __future__ import annotations

import logging
from typing import Any

from ..config.defaults import packaged_defaults_raw
from ..config.normalize import vendor_map
from ..config.resolver import MODE_LEGACY
from ..config.secrets import MasterKeyError
from ..config.service import (
    ConfigService,
    ConfigStoreMissing,
    ConfigValidationError,
)
from ..config.store import ConfigStoreError, RevisionConflict

logger = logging.getLogger(__name__)


class RuntimeConfigNotPersisted(Exception):
    """写穿未发生（部署不可写 / 校验失败 / 冲突）；消息可直接回显给 UI."""

    def __init__(self, reason: str, *, retryable: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


def _service_for(app: Any) -> ConfigService | None:
    """按当前 generation 的启动结果构造 ConfigService；legacy 只读时返回 None."""
    boot = getattr(app.state, "boot", None)
    resolved = getattr(boot, "resolved", None)
    if resolved is None or resolved.mode == MODE_LEGACY:
        return None
    service = ConfigService(boot=resolved)
    if not service.store.exists():
        return None
    return service


def _mark_running(app: Any, section: str, revision: int) -> None:
    from .config_routes import get_manager

    manager = get_manager(app)
    if manager is not None:
        manager.running_revisions[section] = revision


def persist_tier_order(app: Any, vendor_names: list[str]) -> int:
    """把链路顺序写入 ``tiers`` section，同步运行中配置对象与 running_revisions.

    返回新 revision；不可写时抛 :class:`RuntimeConfigNotPersisted`（调用方决定是否
    仍只改内存）。``vendor_names`` 须已通过 ``router.reorder_tiers`` 同款校验。
    """
    service = _service_for(app)
    if service is None:
        raise RuntimeConfigNotPersisted("legacy_readonly")
    try:
        resolved = service.resolve(decrypt=False)
        payload = {
            "revisions": {"tiers": resolved.revisions.get("tiers", 0)},
            "sections": {"tiers": list(vendor_names)},
        }
        result = service.apply_changes(
            payload,
            actor="dashboard-runtime",
            allow_bootstrap=False,
            allow_env_any=False,
        )
    except (ConfigStoreMissing, ConfigStoreError, MasterKeyError) as exc:
        raise RuntimeConfigNotPersisted(str(exc), retryable=True) from None
    except RevisionConflict as exc:
        raise RuntimeConfigNotPersisted(
            f"revision conflict: {', '.join(exc.sections)}", retryable=True
        ) from None
    except ConfigValidationError as exc:
        raise RuntimeConfigNotPersisted(_first_error(exc)) from None
    config = getattr(app.state, "config", None)
    if config is not None and result.config is not None:
        # 与存储物化值对齐（minimize_override 可能把与默认相同的顺序落成 null）
        config.tiers = result.config.tiers
    _mark_running(app, "tiers", result.revisions.get("tiers", 0))
    return result.revisions.get("tiers", 0)


def persist_concurrency(app: Any, vendor_type: str, model: str, limit: int) -> int:
    """把某 vendor 的 ``concurrency.models[model] = limit`` 写入 ``vendors`` section."""
    service = _service_for(app)
    if service is None:
        raise RuntimeConfigNotPersisted("legacy_readonly")
    try:
        resolved = service.resolve(decrypt=False)
        vendors = list(resolved.effective_raw.get("vendors") or [])
        target = vendor_map(vendors).get(vendor_type)
        if target is None:
            raise RuntimeConfigNotPersisted(f"vendor {vendor_type} 未配置")
        concurrency = dict(target.get("concurrency") or {})
        default_concurrency = (
            vendor_map(packaged_defaults_raw().get("vendors") or [])
            .get(vendor_type, {})
            .get("concurrency")
        ) or {}
        concurrency.setdefault("default", default_concurrency.get("default", 3))
        models = dict(concurrency.get("models") or {})
        models[model] = limit
        concurrency["models"] = models
        target["concurrency"] = concurrency
        payload = {
            "revisions": {"vendors": resolved.revisions.get("vendors", 0)},
            "sections": {"vendors": vendors},
        }
        result = service.apply_changes(
            payload,
            actor="dashboard-runtime",
            allow_bootstrap=False,
            allow_env_any=False,
        )
    except RuntimeConfigNotPersisted:
        raise
    except (ConfigStoreMissing, ConfigStoreError, MasterKeyError) as exc:
        raise RuntimeConfigNotPersisted(str(exc), retryable=True) from None
    except RevisionConflict as exc:
        raise RuntimeConfigNotPersisted(
            f"revision conflict: {', '.join(exc.sections)}", retryable=True
        ) from None
    except ConfigValidationError as exc:
        raise RuntimeConfigNotPersisted(_first_error(exc)) from None
    _mark_running(app, "vendors", result.revisions.get("vendors", 0))
    return result.revisions.get("vendors", 0)


def _first_error(exc: ConfigValidationError) -> str:
    errors = exc.errors
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.get("loc", []))
        return f"{loc}: {first.get('msg', '')}".strip(": ")
    return "配置校验失败"


__all__ = [
    "RuntimeConfigNotPersisted",
    "persist_tier_order",
    "persist_concurrency",
]
