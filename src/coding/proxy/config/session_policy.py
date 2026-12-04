"""Session Policy 配置模型 — 为特定 Session 定制路由行为."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class SessionPolicyMatch(BaseModel):
    """策略匹配条件 — 满足任一条件即匹配（OR 语义）."""

    session_keys: list[str] = Field(
        default_factory=list,
        description="精确匹配的 session key 列表",
    )
    client_category: str | None = Field(
        default=None,
        description=(
            "按客户端类别匹配（'cc' = Claude Code，'pi' = PI，'api' = 原生透传...）。"
            "由 User-Agent 自动识别；命中后该策略的 tiers/model 对该类客户端的全部会话生效。"
        ),
    )


class SessionQuotaConfig(BaseModel):
    """Per-session 资源配额（架构预留）."""

    token_budget: int = Field(
        default=0,
        description="时间窗口内的 token 预算上限",
    )
    window_hours: float = Field(
        default=24.0,
        description="滚动时间窗口（小时）",
    )


class SessionPolicy(BaseModel):
    """单条 Session 路由策略."""

    name: str = Field(description="策略名称（用于日志与排障）")
    match: SessionPolicyMatch = Field(description="匹配条件")
    tiers: list[str] = Field(
        default_factory=list,
        description="覆盖全局 tier 顺序的供应商优先级列表",
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "会话级模型覆盖：非空时该 Session 的后续请求体 model 字段"
            "统一改写为此值（shadow copy，逐请求生效，在途请求不受影响）。"
        ),
    )

    @field_validator("model", mode="before")
    @classmethod
    def _empty_model_to_none(cls, value: object) -> object:
        """空串/纯空白归一为未设置（Config 页 text 控件清空后保存 '' 的恢复路径）."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    quota: SessionQuotaConfig | None = Field(
        default=None,
        description="Per-session 资源配额（预留）",
    )


class BindableModel(BaseModel):
    """可绑定模型清单条目 — 用户对 Model Bind 下拉的显式定制层.

    下拉选项 = 内置 vendor 目录（按激活 vendor 过滤）∪ 本清单：同名条目
    本清单覆盖 label/tiers（tiers 留空继承内置归属值），exclude=True 剔除
    内置同名条目。完整合成规则见 vendors/model_catalog.py.
    """

    label: str = Field(
        min_length=1,
        description="UI 显示名（清单内唯一）",
    )
    model: str = Field(
        min_length=1,
        description="覆盖目标模型名（清单内唯一）",
    )
    tiers: list[str] = Field(
        default_factory=list,
        description=(
            "绑定后优先承接的 vendor 列表（空 = 继承内置目录的归属 tiers，"
            "纯自定义条目留空则沿用全局链路顺序）。"
        ),
    )
    exclude: bool = Field(
        default=False,
        description="从合成目录剔除同名内置条目（内置目录收缩开关）",
    )


class TitleVendorBinding(BaseModel):
    """标题前缀 → 供应商自动绑定规则."""

    prefix: str = Field(
        min_length=1,
        description=(
            "标题前缀匹配模式（大小写敏感的 startswith 匹配）。"
            "禁止空字符串——空前缀会匹配所有标题,导致全量误绑定。"
        ),
    )
    vendor: str = Field(
        min_length=1,
        description="匹配后绑定的目标供应商名称",
    )


class SessionPoliciesConfig(BaseModel):
    """顶层 Session 策略配置容器."""

    policies: list[SessionPolicy] = Field(
        default_factory=list,
        description="Session 路由策略列表，按定义顺序求值，首次匹配生效",
    )
    bindable_models: list[BindableModel] = Field(
        default_factory=list,
        description=(
            "可绑定模型的显式定制层：下拉选项 = 内置 vendor 目录（按激活 vendor "
            "过滤）∪ pricing 配价模型 ∪ 本清单；同名条目覆盖 label/tiers，"
            "exclude=True 剔除。空清单 = 不做定制（内置目录与 pricing 照常生效）。"
            "label 与 model 在清单内必须唯一。"
        ),
    )

    @field_validator("bindable_models", mode="after")
    @classmethod
    def _validate_bindable_models(
        cls, value: list[BindableModel]
    ) -> list[BindableModel]:
        """校验 label / model 清单内唯一，防 UI 选项与 API 校验歧义."""
        seen_labels: set[str] = set()
        seen_models: set[str] = set()
        for item in value:
            if item.label in seen_labels:
                raise ValueError(f"duplicate bindable_models label: {item.label}")
            if item.model in seen_models:
                raise ValueError(f"duplicate bindable_models model: {item.model}")
            seen_labels.add(item.label)
            seen_models.add(item.model)
        return value

    title_vendor_bindings: list[TitleVendorBinding] = Field(
        default_factory=list,
        description=(
            "标题前缀 → 供应商自动绑定规则。"
            "当 Session 标题以指定前缀开头时，自动绑定到对应供应商。"
            "匹配规则按列表顺序求值，首次匹配生效。"
        ),
    )
    title_exempt_prefixes: list[str] = Field(
        default_factory=list,
        description=(
            "Session 标题豁免前缀名单。标题提取的每一层（user TEXT 噪声剥离、"
            "TOOL_RESULT 摘要、IMAGE 计数、元数据兜底）产出的候选，若以任一前缀"
            "开头，则视为豁免、继续向下一层回退；全部层级均被豁免时返回空串，"
            "调用方据此跳过写库，session 标题保持空待后续真实输入回填。"
            "既用于过滤注入式 Prompt（如示例语言指令），也可豁免无信息量的合成"
            "兜底标题（如 [Session]、[Tool call]、[Tool output]）。"
            "大小写敏感的 startswith 匹配，与 title_vendor_bindings 语义一致。"
            "同时作用于 antigravity_gateway 透传通道的会话标题（首个 user 回合"
            " <USER_REQUEST> 内文）。"
            "加载时会自动 strip + 去空 + 去重；空字符串前缀会被丢弃"
            "（防空串 startswith 恒真导致全量误豁免）。"
        ),
    )

    @field_validator("title_exempt_prefixes", mode="after")
    @classmethod
    def _normalize_exempt_prefixes(cls, value: list[str]) -> list[str]:
        """归一化豁免前缀：strip + 去空 + 去重保序.

        空字符串前缀必须丢弃——``"".startswith`` 恒真会豁免一切用户输入，
        导致 Level 1 标题提取永久失效。
        """
        seen: set[str] = set()
        result: list[str] = []
        for item in value:
            if not isinstance(item, str):
                continue
            cleaned = item.strip()
            if not cleaned or cleaned in seen:
                continue
            seen.add(cleaned)
            result.append(cleaned)
        return result
