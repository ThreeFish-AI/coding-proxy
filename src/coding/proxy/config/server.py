"""基础设施配置模型."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .home import default_compat_db_str, default_usage_db_str

RemoteAdminPolicy = Literal["deny", "token"]

# logging 认得的级别名；TRACE 由 uvicorn 在装日志前注册
_LOG_LEVELS = frozenset(
    "TRACE DEBUG INFO WARN WARNING ERROR CRITICAL FATAL NOTSET".split()
)


def normalize_log_level(value: object) -> str | None:
    """日志级别名归一为大写；认不出的返回 None."""
    name = value.upper() if isinstance(value, str) else None
    return name if name in _LOG_LEVELS else None


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 3392
    # 管理面（Dashboard / 非透传 /api/*）额外允许的 Host 主机名；loopback 恒允许
    allowed_hosts: list[str] = Field(default_factory=list)
    # 远程（非 loopback）访问管理面的策略（#287）：
    #   deny  — Dashboard / 静态资源 / 非透传 /api/* 一律 403（默认；0.0.0.0 + 反代部署只暴露代理接口）
    #   token — 管理 API 须带有效 X-Coding-Proxy-Admin（Dashboard 以 #admin= 片段带入后附在请求头）
    remote_admin: RemoteAdminPolicy = Field(
        default="deny",
        description="远程管理面策略：deny 禁用 / token 需 admin token；修改需重启",
    )


class DatabaseConfig(BaseModel):
    # 默认由 $CODING_PROXY_HOME 推导（未设置时等价于旧字面量 ~/.coding-proxy/*.db）
    path: str = Field(default_factory=default_usage_db_str)
    compat_state_path: str = Field(default_factory=default_compat_db_str)
    compat_state_ttl_seconds: int = 86400


class LoggingConfig(BaseModel):
    """日志配置.

    Attributes:
        level: 控制台日志级别（INFO / WARNING / DEBUG 等）。
        file: 文件日志路径。为 ``None`` 时使用默认值 ``.logs/coding-proxy.log``；
             设为空字符串可禁用文件日志。
        max_bytes: 单个日志文件最大字节数（触发轮转）。默认 5 MB。
        backup_count: 保留的已压缩备份文件数。默认 5。
    """

    level: str = "INFO"
    file: str | None = None
    max_bytes: int = 5 * 1024 * 1024
    backup_count: int = 5

    @field_validator("level", mode="before")
    @classmethod
    def _normalize_level(cls, value: object) -> str:
        # 写入时另有校验；这里兜住以前存进去的坏值和没设的 ${VAR}，不挡启动
        return normalize_log_level(value) or "INFO"


__all__ = ["RemoteAdminPolicy", "ServerConfig", "DatabaseConfig", "LoggingConfig"]
