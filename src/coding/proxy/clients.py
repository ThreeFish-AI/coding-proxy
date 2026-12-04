"""客户端接入注册表（SSOT）.

``/v1/messages`` 链路的客户端身份识别与接入配置产物的唯一权威定义源：
User-Agent 前缀 → ``client_category`` 的映射、Dashboard Clients 分区的展示
元数据与接入产物（env 块 / 客户端配置文件片段）均由本模块承载。

新增 Coding Agent 客户端时：
1. 追加一条 :class:`ClientDescriptor`（UA 前缀 + 展示信息 + 产物生成器）；
2. Dashboard ``categoryLabel`` 与文档中的 ``client_category`` 取值同步补值；
3. 若客户端使用非 Anthropic Messages 协议，另行新增入口路由（复用透传内核）。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ClientDescriptor",
    "PiSetupError",
    "identify_client_category",
    "get_client_descriptor",
    "list_client_descriptors",
    "build_client_artifacts",
    "pi_models_json_path",
    "pi_setup_state",
    "write_pi_models_json",
]


@dataclass(frozen=True)
class ClientDescriptor:
    """单个 Coding Agent 客户端的接入元数据与产物定义."""

    category: str
    """``usage_log.client_category`` 取值（``cc`` / ``pi`` ...）。"""

    label: str
    """Dashboard 展示名。"""

    ua_prefixes: tuple[str, ...]
    """User-Agent 前缀识别规则（大小写不敏感）。"""

    docs_url: str
    """客户端官方文档链接。"""

    session_attribution: str
    """会话归因能力说明（Dashboard Clients 分区展示用）。"""

    artifacts: Callable[[str], dict[str, Any]] = field(
        repr=False, default=lambda _base: {}
    )
    """接入产物生成器：``(base_url) -> {name: {language, code, hint?}}``。"""


def _claude_code_artifacts(base_url: str) -> dict[str, Any]:
    """Claude Code 接入产物：env 指向本代理即可，凭证走原有 OAuth/API key 透传."""
    return {
        "env": {
            "language": "bash",
            "code": f'export ANTHROPIC_BASE_URL="{base_url}"',
            "hint": (
                "写入 ~/.zshrc 或启动 Claude Code 前的 shell 中生效；"
                "认证凭证由代理原样透传（OAuth 登录态或 ANTHROPIC_API_KEY 均可），无需额外配置。"
            ),
        },
    }


def _pi_artifacts(base_url: str) -> dict[str, Any]:
    """PI 接入产物：models.json 覆盖内置 anthropic provider + env 提供 apiKey 插值.

    PI 无 ANTHROPIC_BASE_URL 之类的 env 重定向通道，必须改写
    ``~/.pi/agent/models.json``（目录可被 ``PI_CODING_AGENT_DIR`` 覆盖）；
    ``compat`` 两键让 PI 发送 ``x-session-id``，代理侧会话归因（Sessions 页、
    Model Bind）依赖该头。
    """
    models_json = {
        "$schema": _PI_SCHEMA,
        "providers": {"anthropic": _pi_provider_target(base_url)},
    }
    return {
        "env": {
            "language": "bash",
            "code": 'export CODING_PROXY_TOKEN="coding-proxy"',
            "hint": (
                "PI 要求 apiKey 非空才会列出模型；本代理当前不校验该值，"
                "任意非空字符串即可（models.json 中以 $CODING_PROXY_TOKEN 插值引用）。"
            ),
        },
        "models_json": {
            "language": "json",
            "code": json.dumps(models_json, indent=2, ensure_ascii=False),
            "hint": (
                "写入 ~/.pi/agent/models.json（仅覆盖内置 anthropic provider 的三键，"
                "其余配置保留；可用下方按钮一键合并写入，写入前自动备份）。"
                "注意：若此前在 PI 内 /login 过 Anthropic，auth.json 优先级更高，"
                "请先在 PI 中 /logout anthropic。"
            ),
        },
    }


_BUILTIN: tuple[ClientDescriptor, ...] = (
    ClientDescriptor(
        category="cc",
        label="Claude Code",
        ua_prefixes=("claude-cli/",),
        docs_url="https://docs.anthropic.com/en/docs/claude-code",
        session_attribution="metadata.user_id 内含 session 标识，会话归因完整",
        artifacts=_claude_code_artifacts,
    ),
    ClientDescriptor(
        category="pi",
        label="PI",
        ua_prefixes=("pi/",),
        docs_url="https://docs.pi.dev/latest/",
        session_attribution="依赖 models.json compat 开启 x-session-affinity（产物已内置）；"
        "未开启时会话退化为内容指纹",
        artifacts=_pi_artifacts,
    ),
)

# /v1/messages 链路的历史默认类别：UA 未命中时保持既有行为（记为 Claude Code）。
DEFAULT_CATEGORY = "cc"


def identify_client_category(headers: dict[str, str]) -> str:
    """按 User-Agent 前缀识别客户端类别，未命中回退 :data:`DEFAULT_CATEGORY`."""
    ua = ""
    for key, value in headers.items():
        if key.lower() == "user-agent":
            ua = value.strip()
            break
    if not ua:
        return DEFAULT_CATEGORY
    lowered = ua.lower()
    for descriptor in _BUILTIN:
        for prefix in descriptor.ua_prefixes:
            if lowered.startswith(prefix.lower()):
                return descriptor.category
    return DEFAULT_CATEGORY


def get_client_descriptor(category: str) -> ClientDescriptor | None:
    """按类别取描述符，未知类别返回 ``None``."""
    for descriptor in _BUILTIN:
        if descriptor.category == category:
            return descriptor
    return None


def list_client_descriptors() -> tuple[ClientDescriptor, ...]:
    """返回全部内置客户端描述符."""
    return _BUILTIN


def build_client_artifacts(category: str, base_url: str) -> dict[str, Any]:
    """生成指定客户端的接入产物；未知类别返回空字典."""
    descriptor = get_client_descriptor(category)
    if descriptor is None:
        return {}
    return descriptor.artifacts(base_url)


# ── PI models.json 一键写入 ────────────────────────────────────────────────

_PI_SCHEMA = "https://pi.dev/schemas/models.schema.json"


class PiSetupError(Exception):
    """PI models.json 读写失败（文件损坏或结构不符合预期）."""


def pi_models_json_path() -> Path:
    """PI models.json 路径：``PI_CODING_AGENT_DIR`` 覆盖，默认 ``~/.pi/agent``."""
    agent_dir = os.environ.get("PI_CODING_AGENT_DIR")
    base = Path(agent_dir).expanduser() if agent_dir else Path.home() / ".pi" / "agent"
    return base / "models.json"


def _pi_provider_target(base_url: str) -> dict[str, Any]:
    """待写入 ``providers.anthropic`` 的三键目标（其余既有键保留）."""
    return {
        "baseUrl": base_url,
        "apiKey": "$CODING_PROXY_TOKEN",
        "compat": {
            "sendSessionAffinityHeaders": True,
            "sessionAffinityFormat": "openrouter",
        },
    }


def pi_setup_state(base_url: str) -> dict[str, Any]:
    """PI models.json 当前接入状态（Dashboard Clients 分区展示用）."""
    path = pi_models_json_path()
    state: dict[str, Any] = {
        "path": str(path),
        "exists": path.is_file(),
        "configured": False,
        "current_base_url": None,
    }
    if not state["exists"]:
        return state
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        anthropic = data.get("providers", {}).get("anthropic", {})
    except (OSError, ValueError, AttributeError):
        return state
    if isinstance(anthropic, dict):
        state["current_base_url"] = anthropic.get("baseUrl")
        state["configured"] = anthropic.get("baseUrl") == base_url
    return state


def write_pi_models_json(base_url: str) -> dict[str, Any]:
    """把接入三键合并进 ``providers.anthropic``，其余内容原样保留.

    幂等：目标状态已满足时不动文件、不产生备份。写入前备份
    ``models.json.bak-<时间戳>``，落盘走临时文件 + 原子替换。
    """
    path = pi_models_json_path()
    data: dict[str, Any]
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PiSetupError(
                f"models.json 不是合法 JSON，已放弃覆盖（{exc}）；请手工修复或备份后重试"
            ) from exc
        if not isinstance(parsed, dict):
            raise PiSetupError("models.json 根节点必须是 JSON 对象，已放弃覆盖")
        data = parsed
    else:
        data = {"$schema": _PI_SCHEMA}
        path.parent.mkdir(parents=True, exist_ok=True)

    providers = data.setdefault("providers", {})
    if not isinstance(providers, dict):
        raise PiSetupError("providers 字段必须是 JSON 对象，已放弃覆盖")
    anthropic = providers.setdefault("anthropic", {})
    if not isinstance(anthropic, dict):
        raise PiSetupError("providers.anthropic 字段必须是 JSON 对象，已放弃覆盖")

    target = _pi_provider_target(base_url)
    before = json.dumps(anthropic, sort_keys=True, ensure_ascii=False)
    anthropic.update({k: v for k, v in target.items() if k != "compat"})
    compat = anthropic.setdefault("compat", {})
    if not isinstance(compat, dict):
        compat = anthropic["compat"] = {}
    compat.update(target["compat"])
    after = json.dumps(anthropic, sort_keys=True, ensure_ascii=False)

    if before == after:
        return {"changed": False, "path": str(path)}

    result: dict[str, Any] = {"changed": True, "path": str(path)}
    if path.is_file():
        backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(path, backup)
        result["backup"] = backup

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)
    return result
