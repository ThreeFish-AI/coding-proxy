"""Token 持久化存储 — $CODING_PROXY_HOME/tokens.json.

``ProviderTokens`` 数据模型已迁移至 :mod:`coding.proxy.model.auth`。
本文件保留 ``TokenStoreManager`` 持久化管理器，类型通过 re-export 提供。

.. deprecated::
    未来版本将移除类型 re-export，请直接从 :mod:`coding.proxy.model.auth` 导入。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..config.home import default_token_store_path, write_private_atomic

# noqa: F401
from ..model.auth import ProviderTokens

logger = logging.getLogger(__name__)


class TokenStoreManager:
    """管理所有 Provider 的 Token 持久化.

    ``tokens.json`` 由 CLI（``auth login`` / 启动自动登录）与 server（运行时
    reauth）两个进程共同写入：内存里的 ``_data`` 只是最后一次读盘的快照，
    所以 ``set`` / ``remove`` 先重读磁盘再只改本 provider，其他 provider 以磁盘
    最新值为准（否则 server 持有的过期快照会把 CLI 刚写入的 token 覆盖回旧值，
    #284）。落盘走 :func:`write_private_atomic`（同目录 0600 临时文件 +
    ``os.replace``），不再有「先按 umask 建出宽权限文件、再 chmod」的窗口。
    """

    def __init__(self, store_path: Path | None = None) -> None:
        self._path = (store_path or default_token_store_path()).expanduser()
        self._data: dict[str, dict[str, Any]] = {}

    def _read_disk(self) -> dict[str, dict[str, Any]]:
        """读取磁盘上的全部 provider 记录；缺失或损坏按空处理（与 ``load`` 同口径）."""
        if not self._path.exists():
            return {}
        try:
            with open(self._path) as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Failed to load token store: %s", exc)
            return {}
        return data if isinstance(data, dict) else {}

    def load(self) -> None:
        """从磁盘加载 Token 存储."""
        self._data = self._read_disk()
        if self._data:
            logger.debug("Token store loaded from %s", self._path)

    def save(self) -> None:
        """把内存快照原子落盘（0600 临时文件 + ``os.replace``）."""
        payload = json.dumps(self._data, indent=2, ensure_ascii=False).encode("utf-8")
        write_private_atomic(self._path, payload)
        logger.debug("Token store saved to %s", self._path)

    def get(self, provider: str) -> ProviderTokens:
        """获取指定 Provider 的 Token."""
        raw = self._data.get(provider, {})
        return ProviderTokens(**raw) if raw else ProviderTokens()

    def set(self, provider: str, tokens: ProviderTokens) -> None:
        """设置指定 Provider 的 Token 并持久化（其他 provider 以磁盘最新值为准）."""
        self._data = self._read_disk()
        self._data[provider] = tokens.model_dump()
        self.save()
        logger.info("Token updated for provider: %s", provider)

    def remove(self, provider: str) -> None:
        """移除指定 Provider 的 Token（磁盘上已不存在时不再写盘）."""
        self._data = self._read_disk()
        if provider not in self._data:
            return
        del self._data[provider]
        self.save()

    def list_providers(self) -> list[str]:
        """列出所有已存储 Token 的 Provider."""
        return list(self._data.keys())
