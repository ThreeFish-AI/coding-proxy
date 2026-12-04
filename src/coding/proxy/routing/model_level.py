"""模型档位推断 — Model Bind 失败回退「同档模型」的判定依据.

绑定模型的 vendor 故障时，请求会回退到链路中的其他 vendor。回退 vendor 不一定
认识绑定模型（如 anthropic 不认识 ``glm-5.4``），此时按「档位」换算：绑定模型
属于 opus / sonnet / haiku 哪一档，就向回退 vendor 发该档位的 Claude 名，由其
``model_mapping`` 落到同档模型。

档位由现有 ``model_mapping`` 反查得出（opus / sonnet / haiku 的规范名或客户端
模型名作探针，命中显式规则且 target 等于绑定模型即得），不引入新配置面。

本模块只含纯函数，不依赖 executor 与 vendor 实现。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

# 档位由高到低（多档同指同一目标时取最高档）
LEVELS: tuple[str, ...] = ("opus", "sonnet", "haiku")

# 各档位的规范 Claude 名：客户端模型无法直接代表目标档位时的探针与回退请求名。
# 取内置目录各档位当前主推型号，测试钉住「必须在 BUILTIN_CATALOG 内」。
LEVEL_CANONICAL: dict[str, str] = {
    "opus": "claude-opus-4-8",
    "sonnet": "claude-sonnet-4-6",
    "haiku": "claude-haiku-4-5",
}

# claude-opus-4-8 / claude-3-5-sonnet-20241022 两种命名：档位词前后均可带版本片段
_LEVEL_PATTERN = re.compile(
    r"^claude-(?:[0-9][0-9.\-]*-)?(?P<level>opus|sonnet|haiku)(?![a-z])",
    re.IGNORECASE,
)

# (model) -> (target, reason)，即 ``BaseVendor.map_model_with_reason``
Resolver = Callable[[str], tuple[str, str]]

# 命中显式规则才算档位证据；default 回退是兜底改写，不能当证据
_EXPLICIT_REASONS = frozenset({"exact", "pattern"})


def claude_level(model: str) -> str | None:
    """claude-* 模型名取档位；非 claude 家族或档位词未识别返回 None."""
    match = _LEVEL_PATTERN.match(model or "")
    return match.group("level").lower() if match else None


def infer_bound_level(
    bound_model: str,
    resolvers: Iterable[Resolver],
    *,
    client_model: str = "",
) -> str | None:
    """推断绑定模型所属档位.

    claude-* 绑定直接按名字取档；否则用各 vendor 的映射解析器反查：以每档的
    规范名（及客户端模型名）为探针，命中显式规则且 target 等于绑定模型的档位
    即为候选。多档同指同一目标时优先取客户端请求所在档，否则取最高档；
    查不到返回 None（调用方按「无档位信息」处理，回退等同 Default）。
    """
    by_name = claude_level(bound_model)
    if by_name is not None:
        return by_name

    probes: dict[str, str] = {}  # 探针模型名 → 其代表的档位（保序）
    for level in LEVELS:
        probes.setdefault(LEVEL_CANONICAL[level], level)
    client_level = claude_level(client_model)
    if client_level is not None and client_model not in probes:
        probes[client_model] = client_level

    hits: set[str] = set()
    for resolve in resolvers:
        for probe, level in probes.items():
            target, reason = resolve(probe)
            if reason in _EXPLICIT_REASONS and target == bound_model:
                hits.add(level)
    if not hits:
        return None
    if client_level in hits:
        return client_level
    return next(level for level in LEVELS if level in hits)


def plan_tier_model(
    *,
    bound_model: str,
    level: str | None,
    client_model: str,
    supports_bound: bool,
    is_head: bool = False,
    has_capable_head: bool = True,
) -> str | None:
    """决定某个 tier 实际收到的请求模型；返回 None 表示该 tier 应被跳过.

    ``is_head`` 指该 tier 在绑定的链头名单里（用户点名或目录归属），
    ``has_capable_head`` 指链头里是否有认识绑定模型的 tier（真正的承接者）。

    - 链头 tier，或没有能承接的链头（无归属自定义条目、点名的 vendor 都不认识）：
      认识该模型才发原名，不认识跳过。沿用改前的模型门控：native 系 vendor 对
      未知名的 default 回退是静默改写，宁可跳过也不换成别的模型作答；
    - 有能承接的链头时，链头之后的回退 tier：档位未知，发客户端原模型（等同
      Default，不把无法识别的绑定名漏给回退 vendor）；档位已知且认识绑定模型，
      发原名；档位已知而不认识，按档位换算为 Claude 名（客户端同档则保留其
      具体版本）。
    """
    if is_head or not has_capable_head:
        return bound_model if supports_bound else None
    if level is None:
        return client_model
    if supports_bound:
        return bound_model
    if claude_level(client_model) == level:
        return client_model
    return LEVEL_CANONICAL[level]
