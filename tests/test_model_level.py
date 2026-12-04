"""会话模型绑定的档位推断与回退模型计划测试.

覆盖 :mod:`coding.proxy.routing.model_level`：
- ``claude_level``：claude-* 名字取档（opus / sonnet / haiku），其余为 None；
- ``infer_bound_level``：按各 tier 的 ``map_model_with_reason`` 反查绑定模型所属档位；
- ``plan_tier_model``：逐 tier 决定实际请求模型（绑定原名 / 客户端原名 / 规范名）。
"""

from __future__ import annotations

from functools import partial

import pytest

from coding.proxy.config.routing import ModelMappingRule
from coding.proxy.routing.model_level import (
    LEVEL_CANONICAL,
    LEVELS,
    claude_level,
    infer_bound_level,
    plan_tier_model,
)
from coding.proxy.routing.model_mapper import ModelMapper
from coding.proxy.vendors.model_catalog import BUILTIN_CATALOG


def _rule(pattern: str, target: str, vendor: str, *, regex: bool = True):
    return ModelMappingRule(
        pattern=pattern, target=target, is_regex=regex, vendors=[vendor]
    )


def _resolver(mapper: ModelMapper, vendor: str):
    """等价于 ``vendor.map_model_with_reason``：(model) -> (target, reason)."""
    return partial(mapper.map_with_reason, vendor=vendor)


# 用户示例口径：zhipu 把 opus 档落到 glm-5.4、sonnet 档落到 glm-5.3-flash
def _zhipu_resolver():
    return _resolver(
        ModelMapper(
            [
                _rule("claude-opus-.*", "glm-5.4", "zhipu"),
                _rule("claude-sonnet-.*", "glm-5.3-flash", "zhipu"),
                _rule("claude-haiku-.*", "glm-4.5-air", "zhipu"),
            ]
        ),
        "zhipu",
    )


class TestClaudeLevel:
    @pytest.mark.parametrize(
        ("model", "level"),
        [
            ("claude-opus-4-8", "opus"),
            ("claude-opus-4.6", "opus"),
            ("claude-opus-5-5", "opus"),
            ("claude-opus-4-6[1m]", "opus"),
            ("claude-opus", "opus"),
            ("claude-sonnet-4-6", "sonnet"),
            ("claude-sonnet-5", "sonnet"),
            ("claude-haiku-4-5", "haiku"),
            ("Claude-Opus-4-8", "opus"),
            # 旧式命名：版本号在档位词之前
            ("claude-3-5-sonnet-20241022", "sonnet"),
            ("claude-3-opus-20240229", "opus"),
            ("claude-3-haiku-20240307", "haiku"),
        ],
    )
    def test_known_levels(self, model, level):
        assert claude_level(model) == level

    @pytest.mark.parametrize(
        "model",
        [
            "claude-fable-5-1",  # 未识别档位名
            "claude-instant-1.2",
            "glm-5.4",  # 非 claude 家族
            "",
            "my-private-ft",
            "xclaude-opus-4-8",  # 前缀必须从头匹配
        ],
    )
    def test_unknown_returns_none(self, model):
        assert claude_level(model) is None


class TestCanonicalNames:
    def test_levels_are_ordered_high_to_low(self):
        assert LEVELS == ("opus", "sonnet", "haiku")

    def test_canonical_names_cover_every_level(self):
        assert set(LEVEL_CANONICAL) == set(LEVELS)

    def test_canonical_names_are_in_builtin_anthropic_catalog(self):
        """规范名必须在内置目录内，防止发版换型号后规范名悄悄过期."""
        catalog_models = {e.model for e in BUILTIN_CATALOG["anthropic"]}
        for level, name in LEVEL_CANONICAL.items():
            assert name in catalog_models, (level, name)
            assert claude_level(name) == level


class TestInferBoundLevel:
    def test_claude_bound_model_uses_name_without_probing(self):
        def boom(_model):
            raise AssertionError("claude-* 绑定不应调用 resolver")

        assert infer_bound_level("claude-opus-4-6", [boom]) == "opus"

    def test_glm_bound_model_reverse_maps_via_vendor_mapping(self):
        resolvers = [_zhipu_resolver()]
        assert infer_bound_level("glm-5.4", resolvers) == "opus"
        assert infer_bound_level("glm-5.3-flash", resolvers) == "sonnet"
        assert infer_bound_level("glm-4.5-air", resolvers) == "haiku"

    def test_unmapped_model_returns_none(self):
        assert infer_bound_level("glm-5.2", [_zhipu_resolver()]) is None

    def test_no_resolvers_returns_none(self):
        assert infer_bound_level("glm-5.4", []) is None

    def test_default_fallback_is_not_evidence(self):
        """未命中显式规则（走 default 回退）不能被当作档位证据."""
        mapper = ModelMapper([_rule("claude-opus-.*", "glm-5.4", "zhipu")])
        # sonnet/haiku 探针均 default → glm-5.1，不得据此认定 glm-5.1 属某一档
        assert infer_bound_level("glm-5.1", [_resolver(mapper, "zhipu")]) is None

    def test_client_exact_name_rule_is_probed(self):
        """只配了客户端精确名规则（规范名探针全不命中）时，用客户端模型名探针."""
        mapper = ModelMapper(
            [_rule("claude-opus-4-6", "glm-5.4", "zhipu", regex=False)]
        )
        resolvers = [_resolver(mapper, "zhipu")]
        assert infer_bound_level("glm-5.4", resolvers) is None
        assert (
            infer_bound_level("glm-5.4", resolvers, client_model="claude-opus-4-6")
            == "opus"
        )

    def test_same_target_for_many_levels_prefers_client_level(self):
        mapper = ModelMapper(
            [
                _rule("claude-opus-.*", "glm-5.1", "zhipu"),
                _rule("claude-sonnet-.*", "glm-5.1", "zhipu"),
                _rule("claude-haiku-.*", "glm-5.1", "zhipu"),
            ]
        )
        resolvers = [_resolver(mapper, "zhipu")]
        assert (
            infer_bound_level("glm-5.1", resolvers, client_model="claude-sonnet-4-6")
            == "sonnet"
        )
        assert (
            infer_bound_level("glm-5.1", resolvers, client_model="claude-haiku-4-5")
            == "haiku"
        )

    def test_same_target_for_many_levels_without_hint_takes_highest(self):
        mapper = ModelMapper(
            [
                _rule("claude-opus-.*", "glm-5.1", "zhipu"),
                _rule("claude-sonnet-.*", "glm-5.1", "zhipu"),
            ]
        )
        assert infer_bound_level("glm-5.1", [_resolver(mapper, "zhipu")]) == "opus"

    def test_hits_are_pooled_across_vendors(self):
        mm = ModelMapper([_rule("claude-opus-.*", "minimax-m2.7", "minimax")])
        resolvers = [_zhipu_resolver(), _resolver(mm, "minimax")]
        assert infer_bound_level("minimax-m2.7", resolvers) == "opus"
        assert infer_bound_level("glm-5.3-flash", resolvers) == "sonnet"


class TestPlanTierModel:
    """plan_tier_model(...) → 该 tier 的请求模型."""

    def test_supported_tier_gets_bound_model(self):
        assert (
            plan_tier_model(
                bound_model="glm-5.4",
                level="opus",
                client_model="claude-opus-4-8",
                supports_bound=True,
            )
            == "glm-5.4"
        )

    def test_unsupported_tier_same_level_as_client_gets_client_model(self):
        assert (
            plan_tier_model(
                bound_model="glm-5.4",
                level="opus",
                client_model="claude-opus-4-8",
                supports_bound=False,
            )
            == "claude-opus-4-8"
        )

    def test_unsupported_tier_other_level_gets_canonical_name(self):
        assert (
            plan_tier_model(
                bound_model="glm-5.4",
                level="opus",
                client_model="claude-sonnet-4-6",
                supports_bound=False,
            )
            == LEVEL_CANONICAL["opus"]
        )

    def test_unknown_level_falls_back_to_client_model(self):
        """档位未知：回退 tier 行为等同 Default（发客户端原模型）."""
        assert (
            plan_tier_model(
                bound_model="my-private-ft",
                level=None,
                client_model="claude-sonnet-4-6",
                supports_bound=False,
            )
            == "claude-sonnet-4-6"
        )

    def test_client_model_without_level_gets_canonical_name(self):
        """客户端模型自身档位未知（如 fable）而绑定档位已知：发规范名."""
        assert (
            plan_tier_model(
                bound_model="glm-5.4",
                level="opus",
                client_model="claude-fable-5-1",
                supports_bound=False,
            )
            == LEVEL_CANONICAL["opus"]
        )


class TestPlanTierModelHeadRules:
    """链头与回退 tier 的计划规则（复审 #1 #2 的回归守护）."""

    def test_head_tier_supporting_bound_model_gets_bound_name(self):
        assert (
            plan_tier_model(
                bound_model="glm-5.4",
                level="opus",
                client_model="claude-opus-4-8",
                supports_bound=True,
                is_head=True,
            )
            == "glm-5.4"
        )

    def test_head_tier_not_supporting_bound_model_is_skipped(self):
        """链头不认识绑定模型：跳过（native 系 vendor 对未知名是静默改写，宁可跳过）."""
        assert (
            plan_tier_model(
                bound_model="my-private-ft",
                level=None,
                client_model="claude-opus-4-8",
                supports_bound=False,
                is_head=True,
            )
            is None
        )

    def test_ownerless_entry_only_supporting_tiers_serve(self):
        """无能承接的链头（无归属自定义条目）：认识的 tier 接单，其余跳过."""
        kwargs = dict(
            bound_model="glm-5.5",
            level=None,
            client_model="claude-opus-4-8",
            is_head=False,
            has_capable_head=False,
        )
        assert plan_tier_model(supports_bound=True, **kwargs) == "glm-5.5"
        assert plan_tier_model(supports_bound=False, **kwargs) is None

    def test_tail_with_unknown_level_never_leaks_bound_name(self):
        """有能承接的链头 + 档位未知：回退 tier 收客户端原模型，不漏绑定名（#2）."""
        assert (
            plan_tier_model(
                bound_model="gpt-5",
                level=None,
                client_model="claude-opus-4-8",
                supports_bound=True,  # anthropic 对未知名宽容放行
                is_head=False,
                has_capable_head=True,
            )
            == "claude-opus-4-8"
        )

    def test_tail_known_level_unsupported_converts_to_canonical(self):
        assert (
            plan_tier_model(
                bound_model="glm-5.4",
                level="opus",
                client_model="claude-sonnet-4-6",
                supports_bound=False,
                is_head=False,
                has_capable_head=True,
            )
            == LEVEL_CANONICAL["opus"]
        )

    def test_tail_known_level_supported_gets_bound_name(self):
        assert (
            plan_tier_model(
                bound_model="claude-opus-4-8",
                level="opus",
                client_model="claude-opus-4-8",
                supports_bound=True,
                is_head=False,
                has_capable_head=True,
            )
            == "claude-opus-4-8"
        )
